#!/usr/bin/env bash
# Pull-based auto-deploy, once a day: cron runs this every 5 minutes on the server, and it deploys only inside the
# window DEPLOY_WINDOW of .env (HH:MM-HH:MM, Moscow time; DEFAULT_WINDOW without it); outside it exits before the fetch.
#   */5 * * * * <repo>/deploy/autoupdate.sh >> /var/log/dayilik-update.log 2>&1
#   deploy/autoupdate.sh --now   a hotfix, by hand over ssh with the owner's yes: deploys the tip of main now, outside
#                                the window and past the retry pause; it carries the whole day's queue, not one commit
# Inside the window: the tip of main -> its GitHub CI run (.github/workflows/ci.yml) -> fast-forward, rebuild, restart.
# With GITHUB_CI_TOKEN and no answer from GitHub it waits for the next run; without a token (or with --now, or a run
# GitHub never started) ruff, the tests and pyright run here (Dockerfile stage «test», their output's tail goes to the
# log), the «Владельцу:» lines are checked, and a change to the Mini App waits for a CI that still runs. A
# night that ends with the commit still waiting sends the owner one line in the morning. Each deploy gets a version
# (YYYY.MM.DD-N, the N-th commit of main that day) and an image tag of it, unless the image is the same as the running
# one (a docs-only commit keeps the running version); deploy/rollback.sh runs an older one, that is the whole day's
# deploy.
# After a deploy the «Владельцу:» lines of the deployed commits go to data/.changes_pending; the bot sends them to
# the «бот» topic, silently, outside its quiet hours (planner/services/changes.py).
# .env and data/ (but those files) are never touched. A failing SHA leaves the running container as it is, sends the
# owner ONE message and is retried at most every 30 minutes. A new build that does not start («compose up» fails, a
# caddy on busy ports among them) or does not reach Telegram within 3 minutes of its start (no fresh data/heartbeat:
# a migration that stops the start, a crash loop) fails the same way, and the previous image runs again.
# Before a build: under 2 GB free the build cache is pruned, still under 2 GB the deploy is skipped (one message,
# retried like a failure). A failed build is pruned after too.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/lib.sh
NOW_RUN=0
case "${1:-}" in
    --now) NOW_RUN=1 ;;
    "") ;;
    *) echo "usage: $0 [--now]"; exit 2 ;;
esac
exec 9>/tmp/dayilik-autoupdate.lock
if ! flock -n 9; then  # a previous run is still building
    [ "$NOW_RUN" = 0 ] || { echo "another deploy is running: try again in a few minutes"; exit 1; }
    exit 0
fi

DEPLOYED=data/.deployed_sha  # written only after a successful build: a failed build is retried, not forgotten
FAILED=data/.failed_sha      # the SHA that failed last; its mtime throttles the retries
RETRY_AFTER=1800
PINNED=data/.pinned          # written by rollback.sh: auto-deploy pauses until «rollback.sh off»
VERSION_FILE=data/.version   # «version sha subject» of the running build, shown by /status
VERSIONS=data/.versions      # «version sha time subject» per deploy (time: Moscow, ISO; older lines have none), for
                             # rollback.sh; «failed|rollback sha time text» per failed deploy the owner is told of
IMAGE=dayilik-planner        # compose names the image <project>-<service>
CI_WAIT=1200                 # a CI run still going 20 min after this server first saw the commit: check here
SEEN=data/.seen_sha          # «sha epoch»: when the commit was first seen (a commit pushed hours after it was made
                             # still gets its 20 minutes of CI)
MIN_FREE_KB=2097152          # 2 GB: a code-only build needs little; under it the cache goes first
DEFAULT_WINDOW=03:00-04:00   # Moscow time; DEPLOY_WINDOW in .env overrides it
CHANGES=data/.changes_pending  # «version V», «- phrase»…, «tech N» per deploy; the bot reads and removes it
TRAILERS_REFUSED=data/.trailers_refused  # the tip check_trailers.sh refused last: later checks start after it
WAITING=data/.deploy_waiting   # «sha reason»: the window's last word when the commit is still waiting for CI
HEALTH_WAIT="${DEPLOY_HEALTH_WAIT:-180}"  # seconds for the new build's first heartbeat (the job writes it every
HEALTH_POLL="${DEPLOY_HEALTH_POLL:-5}"    # minute, after a successful getUpdates); the variables are for the tests
# success / failure / pending / unstarted / none (no token, no run, a cancelled run, GitHub unreachable).
# GITHUB_CI_TOKEN: a fine-grained token, read-only «Actions» of GITHUB_REPO («owner/name»), both in .env; without them
# every commit is checked here, with them «none» waits for the next run (a small server is slow for the whole suite).
# unstarted: a red run whose failed jobs never got a runner (no steps): GitHub never started it. That says
# nothing of the code, so the commit is checked here, as without a token. A red run GitHub's jobs list does not
# explain stays a failure.
CI_REPO="$(env_value GITHUB_REPO || true)"
CI_TOKEN="$(env_value GITHUB_CI_TOKEN || true)"
[ -n "$CI_REPO" ] || CI_TOKEN=""
gh_actions() {
    curl -sf -m 20 -H "Authorization: Bearer $CI_TOKEN" -H "Accept: application/vnd.github+json" \
        "https://api.github.com/repos/$CI_REPO/actions/$1" 2>/dev/null
}
ci_state() {
    local runs state id
    [ -n "$CI_TOKEN" ] || { echo none; return; }
    runs="$(gh_actions "runs?head_sha=$1&event=push")" || { echo none; return; }
    state="$(jq -r '[.workflow_runs[]? | select(.name == "ci")] as $r
                 | if ($r | length) == 0 then "none"
                   elif any($r[]; .status != "completed") then "pending"
                   elif all($r[]; .conclusion == "success") then "success"
                   elif any($r[]; .conclusion == "failure") then "failure" else "none" end' <<< "$runs" 2>/dev/null)" \
        || state=none
    if [ "$state" = failure ]; then
        for id in $(jq -r '.workflow_runs[]? | select(.name == "ci" and .conclusion == "failure") | .id' <<< "$runs"); do
            gh_actions "runs/$id/jobs" | jq -e '[.jobs[]? | select(.conclusion == "failure")] as $f
                | ($f | length) > 0 and all($f[]; (.steps // []) | length == 0)' >/dev/null 2>&1 \
                || { echo failure; return; }
        done
        state=unstarted
    fi
    echo "${state:-none}"
}
# Does PREV..TARGET touch the Mini App? An unknown PREV (the first deploy, a rewritten main) is a yes.
miniapp_changed() {
    [ -n "$1" ] && git cat-file -e "$1^{commit}" 2>/dev/null || return 0
    [ -n "$(git diff --name-only "$1" "$2" -- planner/webapp)" ]
}
stamp() { TZ=Europe/Moscow date -Iseconds; }
# A failed deploy's line in .versions: «failed|rollback sha7 time text»; it never starts with a version, so
# rollback.sh's «^version » never reads it.
version_note() { echo "$1 ${TARGET:0:7} $(stamp) $2" >> "$VERSIONS" || true; }
# Is this the first failure of SHA? Then it becomes .failed_sha; a repeat only restarts the retry clock.
first_failure() {
    if [ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$1" ]; then touch "$FAILED"; return 1; fi
    echo "$1" > "$FAILED"
}
# One message and one .versions line per failing SHA; BACK (the third argument): the previous image runs again.
notify_failure() {
    local sha="$1" step="$2" back="${3:-}"
    first_failure "$sha" || return 0
    if [ -n "$back" ]; then
        version_note rollback "откат на $back: $step"
        step="$step, вернул $back"
    else
        version_note failed "не прошёл ($step)"
    fi
    # At night the old version runs on: no sound. By hand (--now) someone waits for it.
    tg_send "⚠️ Автодеплой ${sha:0:7} не прошёл (${step}). Работает прежняя версия." "$([ "$NOW_RUN" = 1 ] || echo silent)"
}
# Dangling images and old build cache: after a deploy, and after a failed build, which leaves its layers behind.
prune() {
    tmo 300 docker image prune -f >/dev/null || true
    tmo 300 docker builder prune -f --filter until=72h >/dev/null || true
}
on_error() {
    echo "$(date -Is) failed at $STEP"
    if [ "$TARGET" != unknown ]; then notify_failure "$TARGET" "$STEP"; fi
    case "$STEP" in tests|build) prune ;; esac
}

STEP=fetch
TARGET=unknown
# A fetch that times out is the network, not the commit: only the log hears about it, the next run retries.
trap on_error ERR

say() { echo "$(date -Is) $*"; }
# The commit waits for the next run; the first run after the window tells the owner if it is still waiting.
wait_for_next() {
    say "${TARGET:0:7}: waiting, $1"
    if [ "$NOW_RUN" = 0 ]; then
        echo "$TARGET $1" > "$WAITING"
    else
        echo "nothing deployed: $1. Run --now again in a few minutes."
    fi
    exit 0
}

if [ -f "$PINNED" ]; then
    [ "$NOW_RUN" = 0 ] || echo "auto-deploy is paused on $(cat "$PINNED"): deploy/rollback.sh off first"
    exit 0  # rolled back by hand: nothing is deployed until «rollback.sh off»
fi
WINDOW="$(env_value DEPLOY_WINDOW || true)"
WINDOW="${WINDOW:-$DEFAULT_WINDOW}"
CLOCK="$(TZ=Europe/Moscow date +%H:%M)"
INSIDE=0
in_window "$CLOCK" "$WINDOW" || INSIDE=$?
if [ "$INSIDE" = 2 ]; then
    say "DEPLOY_WINDOW=$WINDOW is not HH:MM-HH:MM, using $DEFAULT_WINDOW"
    INSIDE=0
    in_window "$CLOCK" "$DEFAULT_WINDOW" || INSIDE=$?
fi
if [ "$INSIDE" != 0 ] && [ "$NOW_RUN" = 0 ]; then
    if [ -f "$WAITING" ]; then  # the night is over and the commit never left the queue
        tg_send "🌙 Ночной выкат не случился: $(cut -d' ' -f2- "$WAITING"). Бот работает на прежней версии, новое приедет следующей ночью (или раньше — deploy/autoupdate.sh --now)." silent
        say "window $WINDOW over, ${WAITING#data/}: $(cat "$WAITING")"
        rm -f "$WAITING"
    fi
    exit 0
fi
timeout 120 git fetch -q origin main
TARGET="$(git rev-parse origin/main)"
if [ -f "$DEPLOYED" ] && [ "$(cat "$DEPLOYED")" = "$TARGET" ]; then
    rm -f "$WAITING"
    [ "$NOW_RUN" = 0 ] || echo "main ${TARGET:0:7} is already running"
    exit 0
fi
if [ "$NOW_RUN" = 0 ] && [ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$TARGET" ] \
        && [ $(( $(date +%s) - $(stat -c %Y "$FAILED") )) -lt "$RETRY_AFTER" ]; then
    exit 0  # this SHA failed recently: do not rebuild it every 5 minutes
fi
# What runs now, for the list of changes: the last deploy, or the build a rollback left running.
PREV="$(cat "$DEPLOYED" 2>/dev/null || cut -d' ' -f2 "$VERSION_FILE" 2>/dev/null || true)"
STEP=ci
CI="$(ci_state "$TARGET")"
if [ "$CI" = failure ]; then
    rm -f "$WAITING"
    notify_failure "$TARGET" "ci на GitHub"
    say "${TARGET:0:7}: CI failed on GitHub"
    [ "$NOW_RUN" = 0 ] || echo "nothing deployed: CI failed on GitHub"
    exit 0
fi
if [ "$CI" = unstarted ]; then say "${TARGET:0:7}: GitHub did not start CI, the checks run here"; fi
if [ "$(cut -d' ' -f1 "$SEEN" 2>/dev/null)" != "$TARGET" ]; then echo "$TARGET $(date +%s)" > "$SEEN"; fi
if [ "$CI" = pending ] && [ $(( $(date +%s) - $(cut -d' ' -f2 "$SEEN") )) -lt "$CI_WAIT" ]; then
    wait_for_next "CI на GitHub ещё шёл"
fi
if [ "$CI" = none ] && [ -n "$CI_TOKEN" ] && [ "$NOW_RUN" = 0 ]; then
    wait_for_next "GitHub не ответил, прошёл ли CI"
fi
if [ "$CI" != success ]; then
    # The checks of CI the image's «test» stage cannot run. Every commit that changes planner/ needs its
    # «Владельцу:» line, or the owner's morning line misses it: the same rule as CI, a failure like a red CI. A commit
    # is judged once: after a refused tip only the commits on top of it are checked (a lost line is not added later,
    # and the owner was told), and --now, the owner's word, skips the check and says so.
    STEP=trailers
    FROM="$PREV"
    REFUSED="$(cat "$TRAILERS_REFUSED" 2>/dev/null || true)"
    if [ -n "$REFUSED" ] && [ "$REFUSED" != "$TARGET" ] \
            && git merge-base --is-ancestor "$REFUSED" "$TARGET" 2>/dev/null; then
        FROM="$REFUSED"
    fi
    if [ "$NOW_RUN" = 1 ]; then
        say "${TARGET:0:7}: --now, the «Владельцу:» lines not checked"
    elif ! deploy/check_trailers.sh "$FROM" "$TARGET"; then
        echo "$TARGET" > "$TRAILERS_REFUSED"
        notify_failure "$TARGET" "коммит без строки «Владельцу:»"
        say "${TARGET:0:7}: a commit without its «Владельцу:» line (CI: $CI)"
        exit 0
    fi
    # The Mini App in a browser is for a CI runner that has one, not for the server: a change to
    # it waits while CI still runs (past CI_WAIT). A finished CI that never started will not run
    # again, there is no CI without a token, and --now is the owner's word: those go on without e2e, and say so.
    if miniapp_changed "$PREV" "$TARGET"; then
        if [ "$CI" = pending ] && [ "$NOW_RUN" = 0 ]; then
            wait_for_next "Mini App не проверен в браузере, CI ещё идёт"
        fi
        say "${TARGET:0:7}: the Mini App changed, deployed without its browser tests (CI: $CI)"
    fi
fi
STEP=disk
if [ "$(free_kb)" -lt "$MIN_FREE_KB" ]; then
    tmo 300 docker builder prune -af >/dev/null || true
    if [ "$(free_kb)" -lt "$MIN_FREE_KB" ]; then
        notify_failure "$TARGET" "на диске меньше 2 ГБ, сборка пропущена"
        echo "$(date -Is) ${TARGET:0:7}: skipped, $(( $(free_kb) / 1024 )) MB free"
        exit 0
    fi
fi
STEP=merge
git merge -q --ff-only origin/main
# Before every build: yesterday's cache leaves room for the new image on a small disk. A day-old layer
# is not what the next build reuses; the low-disk prune above and below stays.
tmo 300 docker builder prune -f --filter until=24h >/dev/null || true
if [ "$CI" != success ]; then
    STEP=tests
    say "${TARGET:0:7}: ruff and the tests here (CI: $CI)"
    # The same VOICE as compose: the test stage reuses the runtime's deps layer instead of a second copy of it.
    # cacheonly: run the tests, export no image (a ~2 GB test image in the containerd store filled the disk).
    # timeout: a hung test or a stuck pull must not hold the lock, and with it every later deploy, forever.
    # plain progress, the tail to the log: a failure names the test (-q loses it).
    timeout 1800 docker build --progress=plain --target test --build-arg "VOICE=$(env_value VOICE || true)" \
        --output type=cacheonly . 2>&1 | tail -n 150
fi
# caddy (the Mini App's own HTTPS name) only with WEBAPP_DOMAIN in .env; the line removed later leaves a running caddy
# as it is: «docker compose --profile caddy stop caddy».
compose_profiles
STEP=build
# The timeout covers the build only: killed in the middle of recreating the container, compose could leave it
# stopped or half-made. The start has its own, longer one (tmo).
timeout 900 docker compose build
# A failed deploy after the start: the version that ran before comes back the way rollback.sh brings one (run_image:
# the bot alone, «--force-recreate planner», without its pause), the commit is a failed one (retried in 30 minutes),
# the owner gets one line with the reason and .versions a «rollback» one. The previous image does not start either:
# a «failed» line and a loud message, the owner's hands are needed.
back_to_previous() {
    local reason="$1" back
    back="$(cut -d' ' -f1 "$VERSION_FILE" 2>/dev/null || true)"
    if [ -n "$back" ] && docker image inspect "$IMAGE:$back" >/dev/null 2>&1 && run_image "$back"; then
        say "back on $back"
        notify_failure "$TARGET" "$reason" "$back"
    else
        say "the previous image ${back:-?} did not start: the new build may be left running"
        if first_failure "$TARGET"; then
            version_note failed "$reason; прежнюю версию поднять не вышло"
            tg_send "🛑 Автодеплой ${TARGET:0:7}: $reason; прежнюю версию поднять не вышло. Нужна ручная помощь: deploy/rollback.sh."
        fi
    fi
    exit 1
}
STEP=start
# «up» that fails (caddy on busy ports 80/443, a timeout, a container compose could not make) may have recreated the
# bot with the new image, or not, or stopped it. The bot's container on the new image: the health check
# below decides, and a healthy bot stays, with one line to the owner and one in data/.incidents about the rest (a
# rollback would only restart a good bot every 30 minutes until the port is free). Not on the new image: the old
# bot's heartbeat would pass for the new one's, so it is a failed deploy at once.
UP_FAIL=""
if ! UP_OUT="$(tmo 300 docker compose up -d --no-build 2>&1)"; then
    UP_FAIL="docker compose up: $(printf '%s\n' "$UP_OUT" | sed '/^[[:space:]]*$/d' | tail -n 1 | cut -c1-150)"
fi
printf '%s\n' "$UP_OUT"
if [ -n "$UP_FAIL" ]; then
    NEW_ID="$(docker image inspect -f '{{.Id}}' "$IMAGE:latest" 2>/dev/null || true)"
    BOT_ID="$(docker inspect -f '{{.Image}}' planner-bot 2>/dev/null || true)"
    if [ -z "$NEW_ID" ] || [ "$BOT_ID" != "$NEW_ID" ]; then back_to_previous "$UP_FAIL"; fi
fi
STEP=health
# Up is not alive: the bot writes data/heartbeat only after Telegram answered it (planner/liveness.py), so a fresh one
# is the new build at work. None in time: its log tail goes to this log, and it is a failed deploy (back_to_previous).
UP_AT="$(date +%s)"
# Strictly newer: mtime is whole seconds, and the old container may write its last one in the second compose returns.
alive() { [ -f data/heartbeat ] && [ "$(stat -c %Y data/heartbeat)" -gt "$UP_AT" ]; }
until alive; do
    if [ $(( $(date +%s) - UP_AT )) -lt "$HEALTH_WAIT" ]; then sleep "$HEALTH_POLL"; continue; fi
    say "${TARGET:0:7}: no heartbeat ${HEALTH_WAIT}s after the start, the last lines of its log:"
    docker compose logs --no-color --tail 40 planner 2>&1 | tail -n 40 || true
    back_to_previous "${UP_FAIL:+$UP_FAIL; }бот не ответил Telegram за $(( HEALTH_WAIT / 60 )) мин после старта"
done
if [ -n "$UP_FAIL" ]; then  # the bot is healthy on the new build; the deploy goes on, the rest is told once per SHA
    say "${TARGET:0:7}: the bot is up, but $UP_FAIL"
    echo "$(stamp) once compose ${TARGET:0:7} $UP_FAIL" >> data/.incidents && chmod 644 data/.incidents || true
    tg_send "⚠️ Выкат ${TARGET:0:7} прошёл, бот на новой версии, но не всё поднялось — $UP_FAIL. Смотри docker compose ps." silent
fi
STEP=version  # the new build already runs: what fails from here is the bookkeeping
DAY="$(TZ=Europe/Moscow git log -1 --format=%cd --date=format-local:%Y.%m.%d "$TARGET")"
N="$(TZ=Europe/Moscow git log --first-parent --format=%cd --date=format-local:%Y.%m.%d "$TARGET" | grep -c "^$DAY$")"
VERSION="$DAY-$N"
# A commit that leaves the image as it was (docs, CI: .dockerignore keeps them out) keeps the running version: no
# new tag, so it doesn't push real older code out of the rollback slots. Its line still goes to .versions; rollback.sh
# reads the first line of a version, the commit that built it. The layers, not the image id: the id changes on every
# build (created time, provenance) even when no file in the image did.
image_id() { docker image inspect -f '{{json .RootFS.Layers}}' "$1" 2>/dev/null || true; }
RUNNING="$(cut -d' ' -f1 "$VERSION_FILE" 2>/dev/null || true)"
if [ -n "$RUNNING" ] && [ -n "$(image_id "$IMAGE:$RUNNING")" ] \
        && [ "$(image_id "$IMAGE:$RUNNING")" = "$(image_id "$IMAGE:latest")" ]; then
    VERSION="$RUNNING"
else
    tmo 60 docker tag "$IMAGE:latest" "$IMAGE:$VERSION"
fi
SUBJECT="$(git log -1 --format=%s "$TARGET" | cut -c1-100)"
echo "$VERSION ${TARGET:0:7} $SUBJECT" > "$VERSION_FILE"
echo "$VERSION ${TARGET:0:7} $(stamp) $SUBJECT" >> "$VERSIONS"
echo "$TARGET" > "$DEPLOYED"
rm -f "$FAILED" "$WAITING"
# The owner's line: the deployed commits' «Владельцу:» phrases. Not for a commit that left the image as it was and
# says nothing (docs); not when the running build is not behind main (none to compare with). Bookkeeping: a failure
# here is only logged, the deploy itself went through.
# «Тикет: N» in a commit message: the fix of a person's ticket (/bug). Each number is a line «ticket N» after the version:
# the bot tells that ticket's author, the owner's line does not show it (planner/services/changes.py).
ticket_lines() {
    local sha
    for sha in $(git rev-list --reverse --no-merges "$1..$2"); do
        git log -1 --format=%B "$sha" | tr -d '\r' | sed -n 's/^Тикет:[[:space:]]*//p' | tr -cs '0-9' '\n' \
            | sed '/^$/d; s/^/ticket /'
    done
}
write_changes() {
    [ -n "$PREV" ] && git merge-base --is-ancestor "$PREV" "$TARGET" 2>/dev/null || return 0
    local found
    found="$(owner_changes "$PREV" "$TARGET")"
    [ "$VERSION" != "$RUNNING" ] || grep -q '^- ' <<< "$found" || return 0
    { echo "version $VERSION"; echo "$found"; ticket_lines "$PREV" "$TARGET"; } >> "$CHANGES"
    chmod 644 "$CHANGES"
}
write_changes || say "the list of changes was not written"
# Older versions for rollback: the last 2 distinct images (their code layers are small; a deps change makes one ~2 GB, so only
# 1 when the disk is low). 2.5 GB is the margin over the 2 GB (MIN_FREE_KB) below which the next build is skipped: one
# fat image kept less is what keeps the disk above that line.
KEEP=2
[ "$(free_kb)" -lt 2621440 ] && KEEP=1
docker images "$IMAGE" --format '{{.Tag}}' | grep -E '^[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9]+$' | sort -V -r \
    | tail -n +$((KEEP + 2)) | xargs -r -I{} bash -c '. deploy/lib.sh; tmo 120 docker rmi -f "$1"' _ "$IMAGE:{}" >/dev/null || true
prune
# A dependency update leaves the old deps cache (~3 GB) unshared: when the disk is low keep only this build's.
if [ "$(free_kb)" -lt 2097152 ]; then tmo 300 docker builder prune -af --filter until=1h >/dev/null || true; fi
say "updated to $VERSION (${CI} on GitHub)"

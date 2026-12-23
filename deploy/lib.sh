# shellcheck shell=bash
# Shared by the deploy scripts: each one cds to the repo root, then «. deploy/lib.sh». Only definitions here, nothing
# runs on source.

# The value of KEY in .env (no quotes, no CR); empty and non-zero when it is not there.
env_value() { grep -E "^$1=" .env | head -1 | cut -d= -f2- | tr -d '\r"'"'"; }

# The optional compose services .env turns on: caddy (the Mini App on its own HTTPS name) only with WEBAPP_DOMAIN.
# Without it COMPOSE_PROFILES stays as it was, «docker compose up» skips caddy: no port 80/443, no certificate asked.
compose_profiles() {
    if [ -n "$(env_value WEBAPP_DOMAIN || true)" ]; then export COMPOSE_PROFILES=caddy; fi
}

# One message to the owner's private chat with the bot; «tg_send TEXT silent» comes without a sound. DEPLOY_DRY=1 (or
# WATCHDOG_DRY=1) only prints it.
tg_send() {
    local quiet=false
    [ "${2:-}" = silent ] && quiet=true
    if [ "${DEPLOY_DRY:-${WATCHDOG_DRY:-0}}" = "1" ]; then echo "would send${2:+ ($2)}: $1"; return 0; fi
    curl -s -m 20 "https://api.telegram.org/bot$(env_value BOT_TOKEN)/sendMessage" \
        --data-urlencode "chat_id=$(env_value OWNER_ID)" --data-urlencode "text=$1" \
        --data-urlencode "disable_notification=$quiet" >/dev/null || true
}

# «tmo SECONDS CMD…»: CMD under timeout; when it is killed, one line in the log says which command hung. The exit code
# stays timeout's (124), so «set -e» and «|| true» act as they did without it.
tmo() {
    local secs="$1" rc=0
    shift
    timeout "$secs" "$@" || rc=$?
    [ "$rc" -ne 124 ] || echo "$(date -Is) timeout after ${secs}s: $*" >&2
    return "$rc"
}

# Run the kept image dayilik-planner:VERSION as the bot (rollback.sh; autoupdate.sh when a new build never came up).
run_image() {
    tmo 60 docker tag "dayilik-planner:$1" dayilik-planner:latest \
        && tmo 300 docker compose up -d --no-build --force-recreate planner
}

# Free space on / in KiB (POSIX df: the same on Linux and macOS).
free_kb() { df -Pk / | awk 'NR == 2 { print $4 }'; }

# Is NOW («HH:MM») inside SPEC («HH:MM-HH:MM», may wrap midnight; the end is not inside)? 2 when SPEC is not that shape.
in_window() {
    local now="$1" spec="$2" start end
    start="${spec%-*}" end="${spec#*-}"
    [[ "$spec" == *-* && "$start" =~ ^[0-2][0-9]:[0-5][0-9]$ && "$end" =~ ^[0-2][0-9]:[0-5][0-9]$ ]] || return 2
    if [[ ! "$start" > "$end" ]]; then
        [[ ! "$now" < "$start" && "$now" < "$end" ]]
    else
        [[ ! "$now" < "$start" || "$now" < "$end" ]]
    fi
}

# What the owner will notice in the commits FROM..TO, oldest first: one «- phrase» per «Владельцу: phrase» line in a
# commit message, then «tech N» for the commits without one (or with «Владельцу: -», a change he will not see).
# Merges are skipped: their commits are listed themselves.
owner_changes() {
    local sha line tech=0
    for sha in $(git rev-list --reverse --no-merges "$1..$2"); do
        line="$(git log -1 --format=%B "$sha" | tr -d '\r' | sed -n 's/^Владельцу:[[:space:]]*//p' | head -1)"
        line="${line%"${line##*[![:space:]]}"}"
        if [ -z "$line" ] || [ "$line" = "-" ]; then tech=$((tech + 1)); else echo "- $line"; fi
    done
    echo "tech $tech"
}

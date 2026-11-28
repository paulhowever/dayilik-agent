#!/usr/bin/env bash
# Run an older build and pause auto-deploy; on the server, as root:
#   deploy/rollback.sh                 list the kept versions (* = running)
#   deploy/rollback.sh 2026.10.31-7    run that image now; autoupdate.sh deploys nothing while data/.pinned exists
#   deploy/rollback.sh off             resume: main is rebuilt and deployed in the next window (or autoupdate.sh --now)
# A version is a whole night's deploy: rolling one back takes back every commit of that day.
# Only the image changes: .env and data/ (the database) stay as they are.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/lib.sh
exec 9>/tmp/dayilik-autoupdate.lock
# wait for a running auto-deploy instead of racing it, but not forever: its build may take 30 minutes, a hung one never ends
flock -w 2400 9 || { echo "auto-deploy still holds the lock after 40 min: look at it first (ps, data/.failed_sha)"; exit 1; }

IMAGE=dayilik-planner
PINNED=data/.pinned
VERSION_FILE=data/.version
VERSIONS=data/.versions

running="$(cut -d' ' -f1 "$VERSION_FILE" 2>/dev/null || true)"
case "${1:-}" in
    "")
        [ -f "$PINNED" ] && echo "auto-deploy paused on $(cat "$PINNED") (rollback.sh off to resume)"
        for tag in $(docker images "$IMAGE" --format '{{.Tag}}' | grep -E '^[0-9]{4}\.' | sort -V -r); do
            mark=" "; [ "$tag" = "$running" ] && mark="*"
            echo "$mark $(grep -m1 "^$tag " "$VERSIONS" 2>/dev/null || echo "$tag")"
        done
        ;;
    off)
        rm -f "$PINNED" data/.deployed_sha data/.failed_sha
        echo "auto-deploy resumed: main is rebuilt and deployed in the next DEPLOY_WINDOW (now: deploy/autoupdate.sh --now)"
        ;;
    *)
        docker image inspect "$IMAGE:$1" >/dev/null 2>&1 || { echo "no image $IMAGE:$1 (rollback.sh lists them)"; exit 1; }
        # A build without planner/storage.py keeps the base in data/planner.db: after the move to data/users/ it would
        # start on a fresh empty base. It runs only once the owner's files are back in data/.
        if [ -d data/users ] && [ ! -f data/planner.db ] && [ -z "${FORCE:-}" ] \
                && ! docker run --rm --entrypoint test "$IMAGE:$1" -f /app/planner/storage.py; then
            echo "$1 predates data/users/: it would open an empty data/planner.db. Move the owner's files back first:"
            echo "  docker compose stop planner"
            echo "  mv data/users/<OWNER_ID>/planner.db data/users/<OWNER_ID>/about.md data/users/<OWNER_ID>/*.json data/"
            echo "then: FORCE=1 $0 $1"
            exit 1
        fi
        run_image "$1"
        echo "$1" > "$PINNED"
        # .versions: «version sha time subject» (autoupdate.sh; older lines have no time), .version: without the time
        grep -m1 "^$1 " "$VERSIONS" 2>/dev/null \
            | sed -E 's/^([^ ]+ [^ ]+) [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]+[+-][0-9:]+( |$)/\1\2/' > "$VERSION_FILE.tmp" \
            && [ -s "$VERSION_FILE.tmp" ] || echo "$1" > "$VERSION_FILE.tmp"
        mv "$VERSION_FILE.tmp" "$VERSION_FILE"
        echo "running $1; auto-deploy paused (rollback.sh off to resume)"
        ;;
esac

#!/usr/bin/env bash
# Cron every 5 minutes on the server:
#   */5 * * * * <repo>/deploy/watchdog.sh >> /var/log/dayilik-watchdog.log 2>&1
# The bot touches data/heartbeat every minute, and only after a recent successful Telegram call (planner/liveness.py).
# When it goes stale (crash loop, hang, dead network, revoked token, a dead polling loop) the owner gets ONE message in
# the bot's private chat; when the heartbeat is back, one «снова работает». A 409 Conflict on getUpdates (a second
# instance polling with the same token) leaves data/conflict: then the one message says so instead. A heartbeat
# older than 15 minutes without a conflict, without a deploy running, without a rollback pin and with the container
# running gets ONE «docker compose restart planner» until it comes back. Also one message each: under 1 GB free on /, a local backup older than 36 hours, an offsite
# backup older than 8 days.
# Each start and end of those (and a restart) is also a line in data/.incidents, for the bot's weekly line:
#   «<time, Moscow, ISO> start|end|once <kind> [text]», kinds down, conflict, restart, disk, backup, offsite;
# an end of «down» carries its minutes. Past 1000 lines only the last 500 are kept.
# WATCHDOG_MAX_AGE (seconds, default 600) covers a rebuild after an auto-update; WATCHDOG_DRY=1 only prints.
set -uo pipefail
cd "$(dirname "$0")/.."
. deploy/lib.sh

STATE_DIR="${WATCHDOG_STATE:-/var/lib/dayilik-watchdog}"
MAX_AGE="${WATCHDOG_MAX_AGE:-600}"
RESTART_AGE="${WATCHDOG_RESTART_AGE:-900}"
mkdir -p "$STATE_DIR"

send() { tg_send "$1"; }
INCIDENTS=data/.incidents
incident() {
    echo "$(TZ=Europe/Moscow date -Iseconds) $*" >> "$INCIDENTS" || return 0
    if [ "$(wc -l < "$INCIDENTS")" -gt 1000 ]; then
        tail -n 500 "$INCIDENTS" > "$INCIDENTS.tmp" && mv "$INCIDENTS.tmp" "$INCIDENTS"
    fi
    chmod 644 "$INCIDENTS"  # the bot's user reads it
}

now="$(date +%s)"
if [ -f data/heartbeat ]; then
    age=$(( now - $(stat -c %Y data/heartbeat) ))
else
    age=999999
fi

# The bot rewrites data/conflict on every 409 and removes it on the first good getUpdates; an old one is ignored.
conflict=0
if [ -f data/conflict ] && [ $(( now - $(stat -c %Y data/conflict) )) -le "$MAX_AGE" ]; then
    conflict=1
fi
if [ "$conflict" = "1" ]; then
    if [ ! -f "$STATE_DIR/conflict" ]; then
        touch "$STATE_DIR/conflict"
        incident start conflict
        send "⚠️ Второй экземпляр бота опрашивает Telegram с тем же токеном (409 Conflict): этот сообщений не получает. Останови лишний (локальный python -m planner?)."
        echo "$(date -Is) conflict (409, second instance)"
    fi
elif [ -f "$STATE_DIR/conflict" ]; then
    rm -f "$STATE_DIR/conflict"
    incident end conflict
    echo "$(date -Is) conflict over"
fi

if [ "$age" -gt "$MAX_AGE" ]; then
    if [ ! -f "$STATE_DIR/down" ]; then
        echo "$now" > "$STATE_DIR/down"
        incident start down
        # During a conflict the message above already said why; the recovery message below still comes.
        [ "$conflict" = "1" ] || send "⚠️ Бот молчит уже $(( age / 60 )) мин. Смотри логи: docker compose logs planner"
        echo "$(date -Is) down (heartbeat ${age}s old)"
    fi
elif [ -f "$STATE_DIR/down" ]; then
    since="$(cat "$STATE_DIR/down")"
    rm -f "$STATE_DIR/down" "$STATE_DIR/restarted"
    incident end down "$(( (now - since) / 60 )) мин"
    send "✅ Бот снова работает (молчал около $(( (now - since) / 60 )) мин)."
    echo "$(date -Is) recovered"
fi

# A hang the process does not notice itself: one restart, then only the owner (the marker goes on recovery). Not
# during a 409 (a restart would not help), not while autoupdate.sh holds its lock (it is rebuilding), not while a
# rollback pins the version (data/.pinned) and only a running container: «restart» would also start one stopped by
# hand (rollback.sh has the owner «docker compose stop planner» to move the base).
running() { [ "$(docker inspect -f '{{.State.Running}}' planner-bot 2>/dev/null)" = "true" ]; }
if [ "$age" -gt "$RESTART_AGE" ] && [ "$conflict" = "0" ] && [ ! -f "$STATE_DIR/restarted" ] \
        && [ ! -f data/.pinned ] && ! deploying && running; then
    touch "$STATE_DIR/restarted"
    if [ "${WATCHDOG_DRY:-0}" = "1" ]; then
        echo "would run: docker compose restart planner"
        result="перезапустил"
    elif timeout 300 docker compose restart planner >/dev/null 2>&1; then
        result="перезапустил"
    else
        result="перезапуск не удался"
    fi
    send "🔁 Бот молчит $(( age / 60 )) мин, без конфликта 409: ${result} контейнер (docker compose restart planner). Больше сам не перезапускаю, пока не оживёт."
    echo "$(date -Is) restart (heartbeat ${age}s old): $result"
    incident once restart "$result"
fi

# autoupdate.sh holds this lock for the whole deploy (AUTOUPDATE_LOCK is for the tests).
LOCK="${AUTOUPDATE_LOCK:-/tmp/dayilik-autoupdate.lock}"
# Only exit code 1 (the lock is taken) means a deploy; a missing flock or an unopenable file must not silence the alert.
deploying() { local rc=0; flock -n "$LOCK" true 2>/dev/null || rc=$?; [ "$rc" -eq 1 ]; }

# The disk: a full one stops the deploys, the backups and SQLite itself. While a deploy builds, the new image and the
# old ones crowd the disk for a while and the room comes back by itself at its end: no message then, and the
# state stays as it was, so a really low disk is told by the first run after the deploy.
if deploying; then
    :
elif [ "$(free_kb)" -lt 1048576 ]; then
    if [ ! -f "$STATE_DIR/disk_low" ]; then
        touch "$STATE_DIR/disk_low"
        incident start disk
        send "⚠️ На сервере меньше 1 ГБ свободно ($(( $(free_kb) / 1024 )) МБ). Смотри docker system df."
        echo "$(date -Is) disk low"
    fi
elif [ -f "$STATE_DIR/disk_low" ]; then
    rm -f "$STATE_DIR/disk_low"
    incident end disk
fi

# The nightly backup (localbackup.sh): one message when the owner's newest good copy is older than 36 hours (one
# that failed its integrity check, planner-<date>.bad.db.gz, does not count).
BACKUP_DIR="${BACKUP_DIR:-/var/backups/planner}"
latest="$(ls -t "$BACKUP_DIR"/planner-????-??-??.db.gz 2>/dev/null | head -1)"
bage=999999
[ -n "$latest" ] && bage=$(( now - $(stat -c %Y "$latest") ))
if [ "$bage" -gt 129600 ]; then
    if [ ! -f "$STATE_DIR/backup_old" ]; then
        touch "$STATE_DIR/backup_old"
        incident start backup
        send "⚠️ Бэкап базы бота не обновлялся больше 36 ч. Смотри /var/log/dayilik-backup.log"
        echo "$(date -Is) backup is stale"
    fi
elif [ -f "$STATE_DIR/backup_old" ]; then
    rm -f "$STATE_DIR/backup_old"
    incident end backup
fi

# The offsite copy (offsite_backup.sh, cron daily): it touches $BACKUP_DIR/offsite.ok only after a good restic backup.
# One message when that is older than 8 days; nothing without RESTIC_REPOSITORY (offsite is off). Before the first
# success the clock starts when the watchdog first sees it missing.
if [ -n "$(env_value RESTIC_REPOSITORY 2>/dev/null)" ]; then
    stamp_file="$BACKUP_DIR/offsite.ok"
    if [ -f "$stamp_file" ]; then
        rm -f "$STATE_DIR/offsite_since"
        oage=$(( now - $(stat -c %Y "$stamp_file") ))
    else
        [ -f "$STATE_DIR/offsite_since" ] || echo "$now" > "$STATE_DIR/offsite_since"
        oage=$(( now - $(cat "$STATE_DIR/offsite_since") ))
    fi
    if [ "$oage" -gt 691200 ]; then
        if [ ! -f "$STATE_DIR/offsite_old" ]; then
            touch "$STATE_DIR/offsite_old"
            incident start offsite
            send "⚠️ Офсайт-бэкап не уходил больше 8 дней. Смотри /var/log/dayilik-backup.log"
            echo "$(date -Is) offsite backup is stale"
        fi
    elif [ -f "$STATE_DIR/offsite_old" ]; then
        rm -f "$STATE_DIR/offsite_old"
        incident end offsite
    fi
fi

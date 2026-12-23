#!/usr/bin/env bash
# The only sanctioned way to look into another person's base by hand:
#
#   deploy/peek.sh <uid> "<причина>" [тикет] -- "<SQL>"
#
# First a row in that person's own access_log (who, when, «база», the reason, the ticket): they see it in /memory and the Mini
# App's «Память», and the bot tells them one line outside their quiet hours (services/access_log.tell). Then the query
# runs on that base read-only (sqlite3 -readonly -safe: no write, no ATTACH, no .shell). No reason, no query — refused;
# the attempt is logged even when the query then fails. Only the owner (PEEK_WHO=owner) or
# a maintainer the owner has asked (the default) may look, and the person sees a line about it in their journal.
# DEPLOY_DRY=1 only prints what it would log and run.
# The backups of other people are not opened at all: ask the owner first.
set -euo pipefail
cd "$(dirname "$0")/.."

refuse() { echo "peek: $1" >&2; exit 2; }

[ $# -ge 2 ] || refuse 'usage: deploy/peek.sh <uid> "<причина>" [тикет] -- "<SQL>"'
uid="$1" why="$2"
shift 2
ticket=""
if [ $# -gt 0 ] && [ "$1" != "--" ]; then ticket="$1"; shift; fi
[ "${1:-}" = "--" ] && shift
sql="${1:-}"

[[ "$uid" =~ ^[0-9]+$ ]] || refuse "uid — это число"
case "$why" in *[[:cntrl:]]*) refuse "причина — одной строкой, без переводов строки" ;; esac
why="$(printf '%s' "$why" | tr -s ' ')"
why="${why# }" why="${why% }"
[ "${#why}" -ge 3 ] || refuse "без причины не открываю"
[ "${#why}" -le 200 ] || refuse "причина — одной строкой до 200 знаков"
[[ -z "$ticket" || "$ticket" =~ ^[0-9]+$ ]] || refuse "тикет — это номер"
who="${PEEK_WHO:-maintainer}"
[[ "$who" == owner || "$who" == maintainer ]] || refuse "PEEK_WHO — owner или maintainer"
[ -n "$sql" ] || refuse "нужен запрос после --: каждый взгляд — явный запрос"
case "$(printf '%s' "$sql" | sed 's/^[[:space:]]*//')" in .*) refuse "точечные команды sqlite3 нельзя" ;; esac

db="data/users/$uid/planner.db"
[ -f "$db" ] || refuse "нет базы $db"

at="$(TZ=Europe/Moscow date +%Y-%m-%dT%H:%M:%S%z | sed -E 's/([0-9]{2})$/:\1/')"  # +03:00, as the bot writes it
q="'"
row="INSERT INTO access_log (at, who, what, why, ticket) VALUES ('$at', '$who', 'base', '${why//$q/$q$q}', ${ticket:-NULL});"

if [ "${DEPLOY_DRY:-0}" = "1" ]; then
    echo "would log: $row"
    echo "would run read-only on $db: $sql"
    exit 0
fi

# Root opens the live WAL base: a -wal/-shm it creates goes back to the base's owner (the bot's uid), or the bot
# could not open its own base afterwards. GNU chown; elsewhere nothing to do.
own() { chown --reference="$db" "$db-wal" "$db-shm" 2>/dev/null || true; }
trap own EXIT
sqlite3 -cmd ".timeout 5000" "$db" "$row"
sqlite3 -readonly -safe -cmd ".timeout 5000" -header -column "$db" "$sql"

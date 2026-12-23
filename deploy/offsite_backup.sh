#!/usr/bin/env bash
# Daily from root's cron, on the host, not in the container, after localbackup.sh:
#   <repo>/deploy/offsite_backup.sh >> /var/log/dayilik-backup.log 2>&1
# The newest local backup set (localbackup.sh: the owner's base, every other person's, common.db, about.md) goes to
# a restic repository in S3-compatible object storage (RESTIC_REPOSITORY, RESTIC_PASSWORD, AWS_ACCESS_KEY_ID,
# AWS_SECRET_ACCESS_KEY from .env; restic encrypts it). One snapshot a run, tagged with the backup day; then
# «forget» keeps 7 daily, 4 weekly and 6 monthly of the set, then «prune»; on Sundays (OFFSITE_CHECK_DOW, 1–7, default 7) «restic check
# --read-data» reads the whole repository back. Only a good backup (and a good check on its day) of the newest backup
# day with the owner's good copy in it touches $BACKUP_DIR/offsite.ok, which watchdog.sh checks (8 days).
# A guest's copies are sealed with their own key (localbackup.sh): the set goes as --host dayilik, the
# keys of the day (keys-<date>.tar) as their own snapshot, --host dayilik-keys, kept 14 days and pruned to the byte
# (--max-unused 0), so the key of someone who left with /forget is gone from the repository within 14 days and their
# copies in the monthly snapshots are noise.
# Once before the first run: install restic, then «restic init» with the same variables.
# DEPLOY_DRY=1 prints what would go and calls nothing.
set -uo pipefail
cd "$(dirname "$0")/.."
. deploy/lib.sh

REPO="$(env_value RESTIC_REPOSITORY 2>/dev/null)"
DEST="${BACKUP_DIR:-/var/backups/planner}"

if [ -z "$REPO" ]; then
    echo "$(date -Is) offsite backup skipped: no RESTIC_REPOSITORY in .env"
    exit 0
fi
# The day of the owner's newest good copy (one that failed its integrity check is planner-<date>.bad.db.gz and stays
# out), with everyone's good copies of that day. Without the owner's copy the run fails and offsite.ok stays old: a
# set without the owner's base is not a backup, and watchdog.sh says so after 8 days.
owner="$(ls "$DEST"/planner-????-??-??.db.gz 2>/dev/null | sort | tail -1)"
[ -n "$owner" ] || { echo "$(date -Is) offsite backup: no good copy of the owner's base"; exit 1; }
stamp="$(basename "$owner" .db.gz | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}$')"
# The newest day of any copy, a failed one too: later than the owner's, his base failed since.
newest="$(ls "$DEST"/*-????-??-??.db.gz* "$DEST"/*-????-??-??.bad.db.gz* 2>/dev/null \
    | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}(\.bad)?\.db\.gz(\.enc)?$' | cut -c1-10 | sort | tail -1)"
files=()
sealed=0
for f in "$DEST"/*-"$stamp".db.gz "$DEST"/*-"$stamp".db.gz.enc "$DEST"/about-"$stamp".md; do
    [ -f "$f" ] || continue
    files+=("$(basename "$f")")
    case "$f" in *.enc) sealed=1 ;; esac
done
keys=""
[ -f "$DEST/keys-$stamp.tar" ] && keys="keys-$stamp.tar"
if [ "$sealed" = 1 ] && [ -z "$keys" ]; then
    # Without the day's keys a lost server takes the guests' bases with it: not a backup.
    echo "$(date -Is) offsite backup: sealed copies of $stamp but no keys-$stamp.tar"
    exit 1
fi

if [ "${DEPLOY_DRY:-0}" = "1" ]; then
    echo "would back up to restic (host dayilik, tag $stamp): ${files[*]} (newest backup day $newest)"
    [ -z "$keys" ] || echo "would back up to restic (host dayilik-keys, tag $stamp, kept 14 days): $keys"
    exit 0
fi
rpass="$(env_value RESTIC_PASSWORD 2>/dev/null)"
[ -n "$rpass" ] || { echo "$(date -Is) offsite backup: RESTIC_REPOSITORY without RESTIC_PASSWORD in .env"; exit 1; }
# Read before the cd below: env_value reads .env in the repo root.
key_id="$(env_value AWS_ACCESS_KEY_ID 2>/dev/null)"
key="$(env_value AWS_SECRET_ACCESS_KEY 2>/dev/null)"
# The repository, its password and the bucket key go through the environment, not argv: argv shows in ps.
rst() {
    RESTIC_REPOSITORY="$REPO" RESTIC_PASSWORD="$rpass" AWS_ACCESS_KEY_ID="$key_id" AWS_SECRET_ACCESS_KEY="$key" \
        restic "$@"
}
cd "$DEST" || exit 1
# A run killed halfway leaves a stale lock that would block every later one; unlock removes only stale ones.
rst unlock -q >/dev/null 2>&1
# A fixed --host: snapshots group by it in forget (the file names change every day, so the default grouping by
# paths would keep every snapshot forever).
if ! rst backup -q --host dayilik --tag "$stamp" -- "${files[@]}"; then
    echo "$(date -Is) offsite backup NOT saved: restic backup failed"
    exit 1
fi
echo "$(date -Is) offsite backup saved: restic snapshot $stamp (${files[*]})"
if [ -n "$keys" ] && ! rst backup -q --host dayilik-keys --tag "$stamp" -- "$keys"; then
    echo "$(date -Is) offsite backup: the keys set NOT saved (restic backup of $keys failed)"
    exit 1
fi
status=0
# Each host its own policy (forget would otherwise keep monthly keys), then one prune: --max-unused 0 repacks every
# pack with a byte nothing points to, a forgotten key's included (the repository is a few MB).
# Each step runs whatever the one before did: a failed forget of the set must not keep the keys past 14 days.
rst forget -q --host dayilik --group-by host --keep-daily 7 --keep-weekly 4 --keep-monthly 6 || status=1
rst forget -q --host dayilik-keys --group-by host --keep-within 14d || status=1
rst prune -q --max-unused 0 || status=1
# The snapshot is there; only old ones stay longer. Logged, offsite.ok still moves.
[ "$status" = 0 ] || echo "$(date -Is) offsite backup: restic forget or prune failed"
if [ "$(date +%u)" = "${OFFSITE_CHECK_DOW:-7}" ]; then
    # The whole repository read back (a few MB): a copy that cannot be restored is not a backup.
    if rst check -q --read-data; then
        echo "$(date -Is) offsite backup: restic check ok"
    else
        echo "$(date -Is) offsite backup: restic check FAILED, the repository may not restore"
        exit 1
    fi
fi
if [ "$stamp" != "$newest" ]; then
    # An old set went: better than none, but not a fresh backup.
    echo "$(date -Is) offsite backup: the owner's newest good copy is from $stamp, backups run till $newest"
    exit 1
fi
touch "$DEST/offsite.ok"
exit "$status"

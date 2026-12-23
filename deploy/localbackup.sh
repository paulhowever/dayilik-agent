#!/usr/bin/env bash
# Daily from root's cron, before the deploy window:  <repo>/deploy/localbackup.sh >> /var/log/dayilik-backup.log 2>&1
# Consistent copies of the SQLite bases (online backup, safe while the bot writes): the owner's, every other
# person's, common.db, plus the owner's profile; 14 days kept. Each copy passes PRAGMA integrity_check before it is
# kept; one that fails (or a base that cannot be copied) is logged as FAIL, the others still go, the owner gets one
# message for the run, and the last good copy of each base that failed is kept past the 14 days (everything else
# rotates as usual: one base broken for good does not stop the rotation of the others).
# This protects against a broken update or a bad edit, NOT against losing the server: offsite_backup.sh puts the
# newest set into an encrypted restic repository off the server.
# Everyone's but the owner's copy is sealed with that person's own key, data/users/<id>/backup.key (the
# bot makes it, this script too when it is missing): user-<id>-<date>.db.gz.enc, openssl AES-256-CBC. The keys of
# the day go into keys-<date>.tar with the same 14 days, so once /forget took a key, that person's copies here and off
# the server are unreadable within 14 days. The owner's copies, common.db and about.md stay as they were.
# DEPLOY_DRY=1 says what it would copy, seal, make and remove, and writes nothing.
set -uo pipefail
umask 077  # the copies (and the about-*.md) are root's only: 600
cd "$(dirname "$0")/.."
. deploy/lib.sh

DEST="${BACKUP_DIR:-/var/backups/planner}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
DRY="${DEPLOY_DRY:-0}"
if [ "$DRY" != 1 ]; then
    mkdir -p "$DEST" || exit 1
    chmod 700 "$DEST"
fi
stamp="$(date +%F)"

OWNER="$(env_value OWNER_ID)"
[ -n "$OWNER" ] || echo "$(date -Is) no OWNER_ID in .env: every base in data/users/ is saved as user-<id> (no planner-* copy for offsite)"

# One base per person (planner/storage.py): data/users/<id>/planner.db. The owner's copy keeps the old name
# planner-<date>.db.gz (watchdog.sh reads it); the others' are user-<id>-<date>.db.gz.enc. data/planner.db is the
# layout before the move (the first start of the new image moves it).
failed=()  # the names (planner, user-<id>, common, keys) whose copy failed today
keyed=()  # <id>/backup.key of every person whose copies are sealed: keys-<date>.tar
# <file> <key>: <file>.enc in its place. The plain file never stays, whatever happens (restoring decrypts with
# the same cipher: «openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000»).
seal() {
    if openssl enc -aes-256-cbc -pbkdf2 -iter 100000 -salt -pass "file:$2" -in "$1" -out "$1.enc"; then
        rm -f "$1"
        return 0
    fi
    rm -f "$1" "$1.enc"
    return 1
}
# <folder>: his backup.key, made here once when the bot has not made it yet (it is never replaced: a new key would
# lock his older copies away). Same owner as the folder, so the bot can read it like the ones it makes.
person_key() {
    local key="$1/backup.key"
    [ -s "$key" ] && return 0
    if [ "$DRY" = 1 ]; then
        echo "would create $key"
        return 0
    fi
    if (umask 077 && openssl rand -hex 32 > "$key.new") && mv -f "$key.new" "$key"; then
        chown --reference="$1" "$key" 2>/dev/null || true
        echo "$(date -Is) backup: made $key"
        return 0
    fi
    rm -f "$key.new"
    return 1
}
backup() {  # <base> <name> [<key>: seal the copy with it]
    local copy="$DEST/$2-$stamp.db" key="${3:-}" check
    if [ "$DRY" = 1 ]; then
        echo "would back up $1 to $2-$stamp.db.gz${key:+.enc (sealed with $key)}"
        return 0
    fi
    rm -f "$copy" "$copy.gz.enc"
    if ! sqlite3 "$1" ".backup '$copy'"; then
        echo "$(date -Is) backup FAIL: $2 (copy)"
        rm -f "$copy"
        failed+=("$2")
        return 0
    fi
    check="$(sqlite3 "$copy" 'PRAGMA integrity_check' 2>&1 | head -5)"
    if [ "$check" != "ok" ]; then
        # Kept under another name for a look, never taken for a good copy (offsite skips *.bad.*).
        mv -f "$copy" "$DEST/$2-$stamp.bad.db" && gzip -f "$DEST/$2-$stamp.bad.db"
        [ -z "$key" ] || seal "$DEST/$2-$stamp.bad.db.gz" "$key"  # a guest's bad copy is his data too
        echo "$(date -Is) backup FAIL: $2 integrity_check: $(printf '%s' "$check" | tr '\n' ' ' | cut -c1-200)"
        failed+=("$2")
        return 0
    fi
    if ! gzip -f "$copy"; then
        echo "$(date -Is) backup FAIL: $2 (gzip)"
        failed+=("$2")
        return 0
    fi
    if [ -n "$key" ] && ! seal "$copy.gz" "$key"; then
        echo "$(date -Is) backup FAIL: $2 (seal)"
        failed+=("$2")
        return 0
    fi
    local made="$copy.gz${key:+.enc}"
    echo "$(date -Is) backup ok: $(basename "$made") ($(du -h "$made" | cut -f1))"
}
if [ -f data/planner.db ]; then
    backup data/planner.db planner
    [ -f data/about.md ] && [ "$DRY" != 1 ] && cp data/about.md "$DEST/about-$stamp.md"
fi
for dir in data/users/*/; do
    dir="${dir%/}"
    [ -f "$dir/planner.db" ] || continue
    uid="$(basename "$dir")"
    if [ "$uid" = "$OWNER" ]; then
        [ -f data/planner.db ] && continue  # both: the old one was just saved, the owner is told by the bot
        backup "$dir/planner.db" planner
        [ -f "$dir/about.md" ] && [ "$DRY" != 1 ] && cp "$dir/about.md" "$DEST/about-$stamp.md"
    elif person_key "$dir"; then
        backup "$dir/planner.db" "user-$uid" "$dir/backup.key"
        keyed+=("$uid/backup.key")
    else
        echo "$(date -Is) backup FAIL: user-$uid (no backup.key, none could be made)"
        failed+=("user-$uid")
    fi
done
[ -f data/common.db ] && backup data/common.db common
# The keys of the day, one set: offsite_backup.sh sends it apart, kept 14 days (no weekly or monthly copies). Written
# every night, empty without guests: restic keeps by the newest snapshot, so the last guest's key would otherwise
# stay in the last keys snapshot for good.
keys="$DEST/keys-$stamp.tar"
pack_keys() {  # <tar>; a key gone since its copy was sealed (/forget meanwhile) is left out, not a failure
    local k here=()
    for k in ${keyed[@]+"${keyed[@]}"}; do [ -s "data/users/$k" ] && here+=("$k"); done
    keyed=(${here[@]+"${here[@]}"})
    if [ "${#keyed[@]}" -gt 0 ]; then tar -cf "$1" -C data/users "${keyed[@]}"; else tar -cf "$1" -T /dev/null; fi
}
if [ "$DRY" = 1 ]; then
    echo "would pack keys-$stamp.tar: ${keyed[*]:-(no guests: empty)}"
elif pack_keys "$keys.new" && mv -f "$keys.new" "$keys"; then
    echo "$(date -Is) backup ok: keys-$stamp.tar (${#keyed[@]} keys)"
else
    rm -f "$keys.new"
    echo "$(date -Is) backup FAIL: keys (tar)"
    failed+=("keys")
fi
# Rotation. Kept past KEEP_DAYS: offsite.ok (watchdog's clock) and, for a base that failed today, its newest good
# copy (with the owner's, the profile of that day), so a base broken for weeks still has one copy to go back to.
keep=()
for name in ${failed[@]+"${failed[@]}"}; do
    # A guest's newest good copy is sealed (.db.gz.enc), or plain when it is older than the sealing; the keys set is a .tar.
    last="$(ls "$DEST/$name"-????-??-??.db.gz "$DEST/$name"-????-??-??.db.gz.enc "$DEST/$name"-????-??-??.tar \
        2>/dev/null | sort | tail -1)"
    [ -n "$last" ] || continue
    keep+=("$last")
    [ "$name" = planner ] && keep+=("$DEST/about-$(basename "$last" .db.gz | cut -c9-).md")
done
find "$DEST" -type f ! -name offsite.ok -mtime +"$KEEP_DAYS" -print 2>/dev/null | while IFS= read -r f; do
    for k in ${keep[@]+"${keep[@]}"}; do [ "$f" = "$k" ] && continue 2; done
    if [ "$DRY" = 1 ]; then echo "would remove $f"; else rm -f "$f"; fi
done
if [ "${#failed[@]}" -gt 0 ]; then
    echo "$(date -Is) backup: FAILED ${failed[*]}, their last good copies kept"
    tg_send "⚠️ Ночной бэкап: не сохранились ${failed[*]} (копия или integrity_check). Смотри /var/log/dayilik-backup.log"
    exit 1
fi

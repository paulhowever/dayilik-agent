#!/usr/bin/env bash
# Every commit in FROM..TO that changes planner/ has a line «Владельцу: <phrase>», what
# the owner will notice after the night's deploy (or «Владельцу: -», a change he will not see). Without it the line
# he gets says nothing. The commits up to the one that added this script are not checked: the rule starts there. FROM not in the history (a new branch, a force-push): TO alone.
#   deploy/check_trailers.sh FROM TO
set -euo pipefail
cd "$(dirname "$0")/.."
from="${1:-}" to="${2:-HEAD}"
range=("$to")
if [ -n "$from" ] && git cat-file -e "$from^{commit}" 2>/dev/null; then
    range+=("^$from")
else
    range=("$to^!")
fi
intro="$(git log --diff-filter=A --format=%H -1 "$to" -- deploy/check_trailers.sh 2>/dev/null || true)"
[ -z "$intro" ] || range+=("^$intro")
bad=0
for sha in $(git rev-list --no-merges "${range[@]}" -- planner/); do
    if ! git log -1 --format=%B "$sha" | tr -d '\r' | grep -q '^Владельцу:'; then
        echo "::error::${sha:0:7} changes planner/ without a line «Владельцу: <what he will notice>» (or «Владельцу: -»): $(git log -1 --format=%s "$sha" | cut -c1-80)"
        bad=1
    fi
done
[ "$bad" = 0 ] && echo "every commit that changes planner/ has its «Владельцу:» line"
exit "$bad"

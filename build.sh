#!/bin/bash
# Batch-convert a folder of UltraStar songs into a Let's Sing pack.
#
#   ./build.sh <songs-dir> <pack-dir> [extra letssing.py add options...]
#
# Each immediate subdirectory of <songs-dir> is expected to hold one .txt plus
# its media. When a folder carries a [MULTI] chart that one wins: it is the duet
# version, with the P1 / P2 split the game can use.
#
# Songs are added without background video. See docs/TOOLING.md for why bulk
# Bink encoding is not practical, and the README for the size trade-off.

set -u

if [ $# -lt 2 ]; then
    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
fi

SRC=$1
PACK=$2
shift 2
HERE=$(cd "$(dirname "$0")" && pwd)
LS="$HERE/letssing.py"

[ -d "$SRC" ] || { echo "no such directory: $SRC" >&2; exit 1; }
[ -f "$PACK/name.txt" ] || { echo "not an initialised pack: $PACK" >&2; exit 1; }

# Materialise the list first. Reading it on stdin would leave the loop's input
# exposed to child processes; letssing.py closes theirs, but a plain file keeps
# this readable and lets the counter be right.
list=$(mktemp)
trap 'rm -f "$list"' EXIT
find "$SRC" -mindepth 1 -maxdepth 1 -type d | sort > "$list"

total=$(wc -l < "$list" | tr -d ' ')
n=0
ok=0
failed=0

while IFS= read -r dir; do
    n=$((n + 1))
    multi=$(find "$dir" -maxdepth 1 -name '*\[MULTI\].txt' | head -1)
    if [ -n "$multi" ]; then
        txt=$multi
        extra=--coop
    else
        txt=$(find "$dir" -maxdepth 1 -name '*.txt' | head -1)
        extra=
    fi

    if [ -z "$txt" ]; then
        echo "[$n/$total] SKIP  no .txt in $(basename "$dir")"
        failed=$((failed + 1))
        continue
    fi

    if out=$(python3 "$LS" add "$txt" --pack "$PACK" --no-video $extra "$@" 2>&1 </dev/null); then
        ok=$((ok + 1))
        echo "[$n/$total] OK    $(echo "$out" | head -1)"
    else
        failed=$((failed + 1))
        echo "[$n/$total] FAIL  $(basename "$dir")"
        echo "$out" | sed 's/^/            /' | tail -3
    fi
done < "$list"

echo
echo "$ok converted, $failed not"
echo "next: python3 $LS check $PACK && python3 $LS gp4 $PACK"
[ "$failed" -eq 0 ]

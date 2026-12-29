#!/bin/bash
# Build a distributable source archive, and refuse to produce one that leaks.
#
#   ./release.sh [output.zip]
#
# `git archive` alone is not safe to hand out: it stamps the commit SHA into the
# zip comment, which ties an anonymously-posted archive back to the repository
# it came from, and it stamps every file with the moment you built it.
#
# This strips both and then checks the result. The patterns it looks for are
# read from your environment at run time -- your git identity, your home
# directory, the remote URL -- so this script never has to contain them.

set -eu

OUT=${1:-letssing-boilerplate-src.zip}
NAME=letssing-boilerplate
EPOCH=202601010000          # fixed mtime: the build time is nobody's business

# Left out of the archive. The banner is page decoration and would be 80% of the
# download; its alt text carries the same meaning to anyone reading the README
# as a file.
EXCLUDE='docs/banner.jpg'

cd "$(dirname "$0")"
OUT=$(cd "$(dirname "$OUT")" 2>/dev/null && pwd)/$(basename "$OUT") || OUT=$PWD/$OUT

if ! git diff --quiet || ! git diff --cached --quiet; then
    echo "working tree is dirty; commit or stash first" >&2
    exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

mkdir "$work/$NAME"
git archive HEAD | tar -x -C "$work/$NAME"
while read -r drop; do
    [ -z "$drop" ] && continue
    rm -f "$work/$NAME/$drop"
done <<< "$EXCLUDE"
find "$work/$NAME" -exec touch -t "$EPOCH" {} +

rm -f "$OUT"
( cd "$work" && zip -q -r -X -D "$OUT" "$NAME" )

# ---------------------------------------------------------------- checks

fail=0
note() { echo "  FAIL  $*"; fail=1; }

# The zip comment is where git archive hides the commit SHA.
if [ -n "$(unzip -z "$OUT" 2>/dev/null | tail -n +2)" ]; then
    note "archive carries a comment"
fi

want=$(git ls-files | grep -vxF "$EXCLUDE" | wc -l | tr -d ' ')
got=$(unzip -l "$OUT" | awk -v n="$NAME/" 'index($NF, n) == 1 && $NF !~ /\/$/' | wc -l | tr -d ' ')
[ "$want" = "$got" ] || note "$want tracked files, $got in the archive"

# Anything that points back at a person. Derived, never hardcoded.
patterns=$(
    git config user.name  2>/dev/null || true
    git config user.email 2>/dev/null || true
    git log -1 --format=%H 2>/dev/null || true
    git remote get-url origin 2>/dev/null | sed -E 's#.*[:/]([^/]+)/[^/]+$#\1#' || true
    basename "$HOME"
)
while read -r pattern; do
    [ -z "$pattern" ] && continue
    if grep -aiq -- "$pattern" "$OUT"; then
        note "archive contains '$pattern'"
    fi
done <<< "$patterns"

# Shapes that leak regardless of who built it.
scan=$(mktemp -d); trap 'rm -rf "$work" "$scan"' EXIT
unzip -q "$OUT" -d "$scan"
leak() {
    hits=$(grep -raoEh "$1" "$scan" 2>/dev/null | sort -u | grep -vE "${2:-\$^}" | head -3)
    [ -n "$hits" ] && note "$3: $(echo "$hits" | tr '\n' ' ')"
    return 0
}
leak '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' '' "email address"
leak '/(Users|home)/[A-Za-z0-9._-]+' '' "home directory path"
leak '(192\.168|10\.[0-9]+|172\.(1[6-9]|2[0-9]|3[01]))\.[0-9]+\.[0-9]+' '' "private IP"
leak 'github\.com/[A-Za-z0-9._-]+' 'maxton|UltraStar-Deluxe|/(anomalyco|gfx-rs|k2-fsa)$' "unexpected github link"

echo
if [ "$fail" -eq 0 ]; then
    echo "$OUT"
    echo "  $got files, $(wc -c < "$OUT" | tr -d ' ') bytes, nothing identifying found"
else
    echo "archive left in place for inspection, but do not publish it" >&2
    exit 1
fi

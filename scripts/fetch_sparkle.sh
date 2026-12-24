#!/usr/bin/env bash
# Download the pinned Sparkle 2 distribution into a directory and verify it.
# Prints the framework path. Usage: scripts/fetch_sparkle.sh <empty-directory>
set -euo pipefail

VERSION="2.10.0"
SHA256="c2bf58aa8387266ac179357b1415d6f2635f044da8be41042af32425dae6da0c"
OUT="${1:?usage: fetch_sparkle.sh <directory>}"

mkdir -p "$OUT"
curl --fail --silent --show-error --location --retry 3 \
  "https://github.com/sparkle-project/Sparkle/releases/download/$VERSION/Sparkle-$VERSION.tar.xz" \
  -o "$OUT/Sparkle.tar.xz"
printf '%s  %s\n' "$SHA256" "$OUT/Sparkle.tar.xz" | shasum -a 256 -c - >&2
tar -xf "$OUT/Sparkle.tar.xz" -C "$OUT"
[[ -d "$OUT/Sparkle.framework" ]] || { echo "Sparkle.framework is missing" >&2; exit 1; }
echo "$OUT/Sparkle.framework"

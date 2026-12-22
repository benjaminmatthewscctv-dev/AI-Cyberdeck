#!/bin/bash
# Build the lab images on the board (aarch64). Run it ON the deck, not the PC.
#   bash ~/deckdispatch/decklab/build.sh [lab-tag] [gw-tag]
# Needs internet for the one build (apt + pip + gef, and apk for the gateway); the lab itself runs with no
# network of its own, and the gateway (phase 2) only forwards to owner-approved hosts.
set -e
tag="${1:-decklab:v1}"; gwtag="${2:-deckgw:v1}"
here="$(cd "$(dirname "$0")" && pwd)"
echo "building $tag from $here/Dockerfile ..."
docker build -t "$tag" "$here"
echo
docker image ls "$tag" --format '  {{.Repository}}:{{.Tag}}  {{.Size}}'
echo "a quick air-gapped smoke test:"
docker run --rm --network none --user 1000:1000 "$tag" bash -lc \
  'echo -n "objdump "; objdump --version | head -1; echo -n "gdb "; gdb --version | head -1; echo -n "login python: "; command -v python3; python3 -c "import pwn,capstone,elftools; print(\"pwntools+capstone+pyelftools ok\")"; file /bin/sh'
echo "decklab ready."
echo
echo "building $gwtag from $here/deckgw.Dockerfile ..."
docker build -t "$gwtag" -f "$here/deckgw.Dockerfile" "$here"
docker image ls "$gwtag" --format '  {{.Repository}}:{{.Tag}}  {{.Size}}'
docker run --rm "$gwtag" tinyproxy -v 2>/dev/null | head -1 || true
echo "deckgw ready."

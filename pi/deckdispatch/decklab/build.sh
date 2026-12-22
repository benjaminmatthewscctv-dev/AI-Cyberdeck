#!/bin/bash
# Build the decklab image on the board (aarch64). Run it ON the deck, not the PC.
#   bash ~/deckdispatch/decklab/build.sh [tag]
# Needs internet for the one build (apt + pip + gef); the lab itself then runs with no network.
set -e
tag="${1:-decklab:v1}"
here="$(cd "$(dirname "$0")" && pwd)"
echo "building $tag from $here/Dockerfile ..."
docker build -t "$tag" "$here"
echo
docker image ls "$tag" --format '  {{.Repository}}:{{.Tag}}  {{.Size}}'
echo "a quick air-gapped smoke test:"
docker run --rm --network none --user 1000:1000 "$tag" bash -lc \
  'echo -n "objdump "; objdump --version | head -1; echo -n "gdb "; gdb --version | head -1; echo -n "login python: "; command -v python3; python3 -c "import pwn,capstone,elftools; print(\"pwntools+capstone+pyelftools ok\")"; file /bin/sh'
echo "decklab ready."

#!/usr/bin/env bash
# Renders the launch film with Bloodshot. Usage: video/render.sh BLOODSHOT_CHECKOUT [OUT.mp4]
# The checkout must be set up already: see its docs/setup.md. Made with Bloodshot 8613e1b.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=$(realpath -m "${2:-$here/../target/launch.mp4}")
cd "$1"
film=bloodtorrent_launch
jobs=4

mkdir -p assets/bloodtorrent "$(dirname "$out")"
cp "$here"/assets/* assets/bloodtorrent/
cp "$here/launch.blood" "src/examples/flagship/$film.blood"
./scripts/bloodshot build "$film"

# The chunks have no sound. The film writes its soundtrack to target/ when it starts.
runs=()
for k in $(seq $jobs); do
    # --no-verify: the checker measures type with its own font tables, so it misreads these fonts,
    # and it takes squares that appear and fly for mistakes.
    "./target/$film" -o "target/$film.$k.mp4" --chunk "$k/$jobs" --no-verify --no-audio --crf 14 &
    runs+=($!)
done
for run in "${runs[@]}"; do wait "$run"; done
for k in $(seq $jobs); do echo "file '$film.$k.mp4'"; done > "target/$film.txt"
ffmpeg -v error -y -f concat -safe 0 -i "target/$film.txt" -i "target/$film.wav" \
    -map 0:v -map 1:a -c:v copy -c:a aac -b:a 256k -movflags +faststart "$out"
echo "wrote $out"

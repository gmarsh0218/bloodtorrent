#!/usr/bin/env bash
# Measures how fast one bt sends a torrent to another over loopback, with both on a RAM disk.
# Usage: tools/bench.sh [-b path/to/bt] [MiB]
# Prints, for each transport, the rate and the CPU time each side took per GiB.
set -euo pipefail
cd "$(dirname "$0")/.."
bt=target/bt
if [ "${1:-}" = -b ]; then bt=$2; shift 2; fi
bt=$(realpath "$bt")
mib=${1:-1024}
work=$(mktemp -d /dev/shm/bt-bench.XXXXXX)
pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT
mkdir "$work/seed"
head -c "${mib}M" /dev/urandom > "$work/seed/data"
transmission-create -s 1024 -t http://127.0.0.1:9/none -o "$work/t.torrent" "$work/seed/data" > /dev/null
common=(--no-map --no-lan --no-dht --no-resume)
cpu() { awk '{ print ($14 + $15) / '"$(getconf CLK_TCCONF 2>/dev/null || getconf CLK_TCK)"' }' "/proc/$1/stat"; }
# Monotonic: the wall clock can jump, notably under WSL.
now() { cut -d" " -f1 /proc/uptime; }
port=$((20000 + RANDOM % 10000))
run() { # name flags...
    local name=$1; shift
    port=$((port + 1))
    "$bt" "${common[@]}" "$@" -p "$port" -o "$work/seed" "$work/t.torrent" 2> "$work/seed.log" &
    local seeder=$!
    pids+=("$seeder")
    until grep -q seeding "$work/seed.log"; do sleep 0.05; done
    local before began ended used
    before=$(cpu "$seeder")
    mkdir "$work/out"
    began=$(now)
    used=$( { TIMEFORMAT='%U %S'; time timeout 60 "$bt" "${common[@]}" "$@" --no-seed --peer "127.0.0.1:$port" -p 0 -o "$work/out" "$work/t.torrent" 2> "$work/leech.log"; } 2>&1 )
    ended=$(now)
    cmp "$work/seed/data" "$work/out/data"
    python3 - "$name" "$mib" "$began" "$ended" "$before" "$(cpu "$seeder")" $used <<'PY'
import sys
name, mib, began, ended, before, after, user, system = sys.argv[1:]
gib, seconds = int(mib) / 1024, float(ended) - float(began)
print(f"{name:10} {int(mib) / seconds:7.0f} MiB/s  {gib * 8.59 / seconds:6.1f} Gbit/s  seeder {(float(after) - float(before)) / gib:5.2f} s/GiB  leecher {(float(user) + float(system)) / gib:5.2f} s/GiB")
PY
    kill "$seeder"; wait "$seeder" 2>/dev/null || true
    rm -r "$work/out"
}
run tcp --no-utp --encryption off
run encrypted --no-utp --encryption require
run utp --encryption off

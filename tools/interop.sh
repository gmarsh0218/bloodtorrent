#!/usr/bin/env bash
# Transfers a multi-file torrent between bt and Transmission in both directions, over a local HTTP
# tracker, and compares every byte. Usage: tools/interop.sh [path/to/bt]
# Needs transmission-daemon, transmission-create, transmission-remote and python3 on PATH.
set -euo pipefail
cd "$(dirname "$0")/.."
bt=$(realpath "${1:-target/bt}")
work=$(mktemp -d)
pids=()
cleanup() {
    if [ $? -ne 0 ]; then
        tail -n 25 "$work"/*.log >&2 || true
    fi
    kill "${pids[@]}" 2>/dev/null || true
    wait 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT

# Transmission ignores loopback peers, so use this machine's own address.
ip=$(python3 -c 'import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("192.0.2.1", 9)); print(s.getsockname()[0])')
read -r tracker_port tm_port rpc_port bt_port < <(python3 -c '
import socket
socks = [socket.socket() for _ in range(4)]
for s in socks: s.bind(("", 0))
print(*(s.getsockname()[1] for s in socks))')

mkdir -p "$work"/{seed/data/sub,config,tm,mine}
head -c 50000000 /dev/urandom > "$work/seed/data/big.bin"
head -c 12345 /dev/urandom > "$work/seed/data/sub/small.bin"
: > "$work/seed/data/sub/empty"
printf x > "$work/seed/data/z"

python3 tools/tracker.py "$ip" "$tracker_port" > "$work/tracker.log" &
pids+=($!)
transmission-create -s 256 -t "http://$ip:$tracker_port/announce" -o "$work/t.torrent" "$work/seed/data" > /dev/null

cat > "$work/config/settings.json" <<JSON
{"rpc-port": $rpc_port, "rpc-bind-address": "127.0.0.1", "rpc-authentication-required": false, "peer-port": $tm_port,
 "dht-enabled": false, "lpd-enabled": false, "pex-enabled": false, "utp-enabled": false, "port-forwarding-enabled": false,
 "encryption": 0, "download-dir": "$work/tm", "incomplete-dir-enabled": false}
JSON
transmission-daemon -f -g "$work/config" > "$work/tm.log" 2>&1 &
pids+=($!)
remote() { transmission-remote "127.0.0.1:$rpc_port" "$@"; }
for _ in $(seq 50); do remote -l > /dev/null 2>&1 && break; sleep 0.1; done

echo "== bt downloads from Transmission"
remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
timeout 60 "$bt" --allow-private-trackers --no-seed -p "$bt_port" -o "$work/mine" "$work/t.torrent"
diff -r "$work/seed/data" "$work/mine/data"
echo "ok: identical"

echo "== bt repairs a damaged file"
printf damage | dd of="$work/mine/data/big.bin" bs=1 seek=20000000 conv=notrunc status=none
timeout 60 "$bt" --allow-private-trackers --no-seed -p "$bt_port" -o "$work/mine" "$work/t.torrent"
diff -r "$work/seed/data" "$work/mine/data"
echo "ok: identical"

echo "== Transmission downloads from bt"
remote -t all -r > /dev/null
"$bt" --allow-private-trackers -p "$bt_port" -o "$work/mine" "$work/t.torrent" 2> "$work/bt.log" &
seeder=$!
pids+=("$seeder")
for _ in $(seq 50); do grep -q seeding "$work/bt.log" && break; sleep 0.1; done
remote -a "$work/t.torrent" -w "$work/tm" > /dev/null
for _ in $(seq 300); do remote -t all -i | grep -q "Percent Done: 100%" && break; sleep 0.2; done
# Transmission doesn't create zero-length files.
diff -r -x empty "$work/seed/data" "$work/tm/data"
kill -INT "$seeder"
wait "$seeder"
tail -1 "$work/tracker.log" | grep -q "^$bt_port stopped"
echo "ok: identical, and bt stopped cleanly"

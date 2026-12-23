#!/usr/bin/env bash
# Transfers a multi-file torrent between bt and other clients in many ways, comparing every byte.
# Usage: tools/interop.sh [-b path/to/bt] [case...]   With no case named, all run at once.
# The cases "tui" and "tui_many" run bt-tui, which must be next to bt.
# Needs transmission-daemon, transmission-cli (for -create, -remote and -show), python3 and
# python3-libtorrent, openssl, and unprivileged user namespaces (or root).
set -euo pipefail
cd "$(dirname "$0")/.."
bt_bin=target/bt
if [ "${1:-}" = -b ]; then bt_bin=$2; shift 2; fi
bt_bin=$(realpath "$bt_bin")
cases=(torrent udp_magnet magnet_seed dht_seed dht_leech utp race encrypted limited lan v2 v2_magnet hybrid webseed https tui tui_many)

if [ $# -ne 1 ]; then
    [ $# -gt 0 ] && cases=("$@")
    out=$(mktemp -d)
    trap 'rm -rf "$out"' EXIT
    runs=()
    for c in "${cases[@]}"; do
        "$0" -b "$bt_bin" "$c" > "$out/$c" 2>&1 &
        runs+=($!)
    done
    failed=0
    for i in "${!cases[@]}"; do
        if wait "${runs[i]}"; then echo "ok    ${cases[i]}"; else echo "FAIL  ${cases[i]}"; sed 's/^/    /' "$out/${cases[i]}"; failed=1; fi
    done
    exit $failed
fi

# Each case gets a network of its own, or the DHT ones would join the real DHT and depend on it.
if [ -z "${BT_ISOLATED:-}" ]; then
    # Transmission ignores peers at loopback addresses, hence another one.
    network='ip addr add 10.77.0.1/24 dev lo && ip link set lo multicast on up && ip route add 224.0.0.0/4 dev lo src 10.77.0.1'
    if ! unshare --user --map-root-user --net sh -c "$network" 2> /dev/null; then
        echo "cannot create a network namespace: allow unprivileged ones, or run as root" >&2
        exit 1
    fi
    BT_ISOLATED=1 exec unshare --user --map-root-user --net sh -c "$network"' && exec "$@"' sh "$0" -b "$bt_bin" "$1"
fi

work=$(mktemp -d)
pids=()
cleanup() {
    if [ $? -ne 0 ]; then
        tail -n 15 "$work"/*.log || true
    fi
    kill "${pids[@]}" 2>/dev/null || true
    wait 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT

ip=10.77.0.1
# Below the range the system hands out by itself.
read -r tracker_port tm_port rpc_port bt_port hub_port < <(python3 -c '
import random, socket
socks = []
while len(socks) < 5:
    s = socket.socket()
    try: s.bind(("", random.randrange(10000, 32000)))
    except OSError: continue
    socks.append(s)
print(*(s.getsockname()[1] for s in socks))')

mkdir -p "$work"/{seed/data/sub,config,tm,bt,hub}
head -c 50000000 /dev/urandom > "$work/seed/data/big.bin"
head -c 12345 /dev/urandom > "$work/seed/data/sub/small.bin"
: > "$work/seed/data/sub/empty"
printf x > "$work/seed/data/z"

# A libtorrent peer: what to add, and optionally whom to call. One that calls nobody has the data already,
# and must be ready before bt dials it, since bt waits 30 seconds or more before trying a peer again.
start_peer() { # dir address source [peer]
    # Or the last peer's "done" could be taken for this one's.
    rm -f "$work/peer.log"
    python3 tools/peer.py run "$1" "$2" "$3" ${4:+"$4"} > "$work/peer.log" 2>&1 &
    pids+=($!)
    if [ $# -lt 4 ]; then wait_done; fi
}
wait_done() { for _ in $(seq 400); do grep -qs "^done" "$work/peer.log" && break; sleep 0.1; done; }
wait_for_peer() {
    wait_done
    diff -r "$work/seed/data" "$work/tm/data"
}
wait_seeding() { for _ in $(seq 100); do grep -q seeding "$work/bt.log" && break; sleep 0.1; done; }

make_torrent() { transmission-create -s 256 -t "$1" -o "$work/t.torrent" "$work/seed/data" > /dev/null; }
magnet() { echo "magnet:?xt=urn:btih:$(transmission-show "$work/t.torrent" | sed -n 's/^ *Hash[^:]*: //p' | head -1)"; }

start_tracker() { # [certificate version]
    python3 tools/tracker.py "$ip" "$tracker_port" "$@" > "$work/tracker.log" &
    tracker=$!
    pids+=("$tracker")
    for _ in $(seq 100); do (: < "/dev/tcp/$ip/$tracker_port") 2> /dev/null && break; sleep 0.1; done
}

start_transmission() { # dht utp tcp encryption lan
    cat > "$work/config/settings.json" <<JSON
{"rpc-port": $rpc_port, "rpc-bind-address": "127.0.0.1", "rpc-authentication-required": false, "peer-port": $tm_port,
 "dht-enabled": $1, "lpd-enabled": ${5:-false}, "pex-enabled": false, "utp-enabled": ${2:-false}, "tcp-enabled": ${3:-true}, "port-forwarding-enabled": false,
 "encryption": ${4:-0}, "download-dir": "$work/tm", "incomplete-dir-enabled": false}
JSON
    transmission-daemon -f -g "$work/config" > "$work/tm.log" 2>&1 &
    pids+=($!)
    for _ in $(seq 50); do remote -l > /dev/null 2>&1 && break; sleep 0.1; done
}
remote() { transmission-remote "127.0.0.1:$rpc_port" "$@"; }

# Only ever run in the background, where it replaces the subshell so that killing that kills bt.
bt() { exec "$bt_bin" --no-map ${lan:---no-lan} --allow-private-trackers --state "$work/state.db" -p "$bt_port" -o "$work/bt" "$@"; }
bt_leech() { timeout ${patience:-70} "$bt_bin" --no-map ${lan:---no-lan} --allow-private-trackers --state "$work/state.db" -p "$bt_port" -o "$work/bt" --no-seed "$@" 2> "$work/leech.log"; }
# Runs bt-tui, typing as told: see drive_tui.py.
tui() { # seconds [pattern keys]... -- argument...
    local steps=()
    while [ "$1" != -- ]; do steps+=("$1"); shift; done
    shift
    python3 tools/drive_tui.py "${steps[@]}" -- "$bt_bin-tui" --no-map --no-lan --no-dht --allow-private-trackers --state "$work/state.db" -p "$bt_port" -o "$work/bt" "$@" > "$work/tui.log"
}
# Leaves a finished copy where bt will look for it.
fill_bt() { cp -r "$work/seed/data" "$work/bt/"; }

# Whoever announces second hears of the other, and so is the one to dial.
wait_announced() { # port left
    for _ in $(seq 100); do grep -q "^$1 started left $2 " "$work/tracker.log" && break; sleep 0.1; done
}

wait_for_transmission() { # seconds
    for _ in $(seq $((${1:-50} * 5))); do remote -t all -i | grep -q "Percent Done: 100%" && break; sleep 0.2; done
    # Transmission doesn't create zero-length files.
    diff -r -x empty "$work/seed/data" "$work/tm/data"
}

# A small DHT: a bt that serves another torrent, the only node the others are told about, and ten more
# that start from it, since Transmission does not use a DHT of only a few nodes.
start_hub() {
    head -c 100000 /dev/urandom > "$work/hub/other"
    transmission-create -t "http://$ip:9/none" -o "$work/hub.torrent" "$work/hub/other" > /dev/null
    local port
    for port in "$hub_port" {7001..7010}; do
        "$bt_bin" --no-map --no-lan --no-resume --dht-node "$ip:$hub_port" -p "$port" -o "$work/hub" "$work/hub.torrent" 2> "$work/hub.log" &
        pids+=($!)
    done
    echo "$ip $hub_port" > "$work/config/dht.bootstrap"
}

case $1 in
torrent) # A .torrent file and an HTTP tracker, both ways, with a repair in between.
    start_tracker
    start_transmission false
    make_torrent "http://$ip:$tracker_port/announce"
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    bt_leech --no-dht "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    printf damage | dd of="$work/bt/data/big.bin" bs=1 seek=20000000 conv=notrunc status=none
    bt_leech --no-dht "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    remote -t all -r > /dev/null
    bt --no-dht "$work/t.torrent" 2> "$work/bt.log" &
    seeder=$!
    pids+=("$seeder")
    for _ in $(seq 50); do grep -q seeding "$work/bt.log" && break; sleep 0.1; done
    remote -a "$work/t.torrent" -w "$work/tm" > /dev/null
    wait_for_transmission
    kill -INT "$seeder"
    wait "$seeder"
    tail -1 "$work/tracker.log" | grep -q "^$bt_port stopped"
    ;;
udp_magnet) # A magnet link and a UDP tracker, then the same link with nothing else at all.
    start_tracker
    start_transmission false
    make_torrent "udp://$ip:$tracker_port"
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    bt_leech --no-dht "$(magnet)&dn=data&tr=udp%3A%2F%2F$ip%3A$tracker_port"
    diff -r "$work/seed/data" "$work/bt/data"
    [ "$(grep -c "^$bt_port completed left 0 udp" "$work/tracker.log")" = 1 ]
    remote -t all -r > /dev/null
    bt_leech --no-dht "$(magnet)"
    grep -q seeding "$work/leech.log"
    ;;
magnet_seed) # Transmission has only a magnet link and gets the metadata from bt.
    start_tracker
    start_transmission false
    make_torrent "http://$ip:$tracker_port/announce"
    fill_bt
    bt --no-dht "$work/t.torrent" 2> "$work/bt.log" &
    pids+=($!)
    for _ in $(seq 50); do grep -q seeding "$work/bt.log" && break; sleep 0.1; done
    remote -a "$(magnet)&tr=http%3A%2F%2F$ip%3A$tracker_port%2Fannounce" -w "$work/tm" > /dev/null
    wait_for_transmission
    ;;
dht_seed) # Transmission has only a magnet link and the DHT; bt has the data.
    make_torrent "http://$ip:9/none"
    fill_bt
    start_hub
    start_transmission true
    bt --dht-node "$ip:$hub_port" "$work/t.torrent" 2> "$work/bt.log" &
    pids+=($!)
    remote -a "$(magnet)" -w "$work/tm" > /dev/null
    # With so few nodes to ask, Transmission takes its time.
    wait_for_transmission 100
    ;;
dht_leech) # bt has only a magnet link and the DHT; Transmission has the data.
    make_torrent "http://$ip:9/none"
    start_hub
    start_transmission true
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    # Transmission first tells the DHT of a torrent after up to a minute or so.
    patience=130
    bt_leech --dht-node "$ip:$hub_port" "$(magnet)"
    diff -r "$work/seed/data" "$work/bt/data"
    ;;
utp) # Transmission speaks nothing but uTP, both ways. It never dials strangers that way, so bt must.
    start_tracker
    start_transmission false true false
    make_torrent "http://$ip:$tracker_port/announce"
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    wait_announced "$tm_port" 0
    bt_leech --no-dht "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    remote -t all -r > /dev/null
    remote -a "$work/t.torrent" -w "$work/tm" > /dev/null
    wait_announced "$tm_port" 50012346
    bt --no-dht "$work/t.torrent" 2> "$work/bt.log" &
    pids+=($!)
    wait_for_transmission
    ;;
race) # Transmission takes both TCP and uTP, but one handshake at a time from an address: with 40 ms between
    # them it hears our uTP first and hangs up on TCP. A peer lost to that is not tried again for 30 seconds.
    tc qdisc add dev lo root netem delay 20ms limit 50000
    head -c 5000000 /dev/urandom > "$work/seed/data/big.bin"
    start_tracker
    start_transmission false true true
    make_torrent "http://$ip:$tracker_port/announce"
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    wait_announced "$tm_port" 0
    # Transmission can take 10 seconds to unchoke, but a second attempt would come after 30.
    patience=25
    bt_leech --no-dht "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    ;;
encrypted) # Transmission insists on encryption, both ways, whoever calls.
    start_tracker
    start_transmission false false true 2
    make_torrent "http://$ip:$tracker_port/announce"
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    bt_leech --no-dht --encryption require "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    remote -t all -r > /dev/null
    bt --no-dht "$work/t.torrent" 2> "$work/bt.log" &
    pids+=($!)
    remote -a "$work/t.torrent" -w "$work/tm" > /dev/null
    wait_for_transmission
    ;;
limited) # 47 MiB at 4 MiB/s cannot take less than 11 seconds.
    start_tracker
    start_transmission false
    make_torrent "http://$ip:$tracker_port/announce"
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    began=$SECONDS
    bt_leech --no-dht --max-down 4096 "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    [ $((SECONDS - began)) -ge 11 ]
    ;;
lan) # Nothing but multicast on the local network, both ways.
    lan=--no-dht
    make_torrent "http://$ip:9/none"
    start_transmission false false true 0 true
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    bt_leech "$(magnet)"
    diff -r "$work/seed/data" "$work/bt/data"
    remote -t all -r > /dev/null
    # Transmission takes its time to announce itself, but listens at once, so bt comes second.
    remote -a "$work/t.torrent" -w "$work/tm" > /dev/null
    bt "$work/t.torrent" 2> "$work/bt.log" &
    pids+=($!)
    wait_for_transmission
    ;;
v2) # A torrent with only SHA-256 hashes, both ways, over IPv6.
    python3 tools/peer.py make v2 "$work/seed/data" "$work/t.torrent"
    start_peer "$work/seed" "[::1]:$tm_port" "$work/t.torrent"
    bt_leech --no-dht --peer "[::1]:$tm_port" "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    kill "${pids[@]}"
    bt --no-dht "$work/t.torrent" 2> "$work/bt.log" &
    pids+=($!)
    wait_seeding
    start_peer "$work/tm" "[::1]:$tm_port" "$work/t.torrent" "[::1]:$bt_port"
    wait_for_peer
    ;;
v2_magnet) # The same by magnet link, so the piece hashes must come from the peer; then without one.
    python3 tools/peer.py make v2 "$work/seed/data" "$work/t.torrent"
    link=$(python3 tools/peer.py magnet "$work/t.torrent")
    start_peer "$work/seed" "$ip:$tm_port" "$work/t.torrent"
    bt_leech --no-dht --peer "$ip:$tm_port" "$link"
    diff -r "$work/seed/data" "$work/bt/data"
    kill "${pids[@]}"
    bt --no-dht "$link" 2> "$work/bt.log" &
    pids+=($!)
    wait_seeding
    start_peer "$work/tm" "$ip:$tm_port" "$link" "$ip:$bt_port"
    wait_for_peer
    ;;
hybrid) # Both kinds of hash and padding between files, both ways.
    python3 tools/peer.py make hybrid "$work/seed/data" "$work/t.torrent"
    start_peer "$work/seed" "$ip:$tm_port" "$work/t.torrent"
    bt_leech --no-dht --peer "$ip:$tm_port" "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    kill "${pids[@]}"
    bt --no-dht "$work/t.torrent" 2> "$work/bt.log" &
    pids+=($!)
    wait_seeding
    start_peer "$work/tm" "$ip:$tm_port" "$work/t.torrent" "$ip:$bt_port"
    wait_for_peer
    ;;
webseed) # No peers at all: a web server has the files, of a v1 torrent and then of a v2 one.
    python3 tools/webserver.py "$ip" "$tm_port" "$work/seed" > "$work/web.log" &
    pids+=($!)
    for kind in v1 v2; do
        python3 tools/peer.py make "$kind" "$work/seed/data" "$work/t.torrent"
        python3 - "$work/t.torrent" "http://$ip:$tm_port/" <<'PY'
import sys
path, url = sys.argv[1:]
data = open(path, "rb").read()
# "url-list" sorts after every other key a torrent file has.
open(path, "wb").write(data[:-1] + b"8:url-list%d:%se" % (len(url), url.encode()))
PY
        rm -rf "$work/bt/data"
        bt_leech --no-dht "$work/t.torrent"
        diff -r "$work/seed/data" "$work/bt/data"
    done
    ;;
https) # A private torrent whose tracker speaks HTTPS, in each version of TLS we accept.
    openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=tracker -addext "subjectAltName=IP:$ip" -keyout "$work/key.pem" -out "$work/cert.pem" 2> /dev/null
    cat "$work/key.pem" "$work/cert.pem" > "$work/both.pem"
    export SSL_CERT_FILE="$work/cert.pem"
    transmission-create -p -s 256 -t "https://$ip:$tracker_port/announce" -o "$work/t.torrent" "$work/seed/data" > /dev/null
    for version in 1.2 1.3; do
        start_tracker "$work/both.pem" "$version"
        "$bt_bin" --no-map --no-resume --allow-private-trackers -p "$hub_port" -o "$work/seed" "$work/t.torrent" 2> "$work/seed.log" &
        seeder=$!
        pids+=("$seeder")
        wait_announced "$hub_port" 0
        rm -rf "$work/bt/data"
        bt_leech --no-resume "$work/t.torrent"
        diff -r "$work/seed/data" "$work/bt/data"
        kill "$tracker" "$seeder"
        wait "$tracker" "$seeder" || true
    done
    ;;
tui) # The terminal program downloads and seeds, and picks up where it left off.
    start_tracker
    start_transmission false
    make_torrent "http://$ip:$tracker_port/announce"
    remote -a "$work/t.torrent" -w "$work/seed" > /dev/null
    tui 40 seeding qq -- "$work/t.torrent"
    diff -r "$work/seed/data" "$work/bt/data"
    tui 40 seeding qq --
    [ "$(grep -c "^$bt_port completed left 0" "$work/tracker.log")" = 1 ]
    ;;
tui_many) # A v1, a hybrid and a v2 torrent at once, sharing a limit by priority, one of them paused.
    start_tracker
    ports=("$tm_port" "$rpc_port" "$hub_port")
    for kind in v1 hybrid v2; do
        mkdir "$work/seed/$kind-files"
        head -c 24000000 /dev/urandom > "$work/seed/$kind-files/a"
        head -c 700001 /dev/urandom > "$work/seed/$kind-files/b"
        python3 tools/peer.py make "$kind" "$work/seed/$kind-files" "$work/$kind.torrent" "http://$ip:$tracker_port/announce"
        python3 tools/peer.py run "$work/seed" "$ip:${ports[0]}" "$work/$kind.torrent" > "$work/peer-$kind.log" 2>&1 &
        pids+=($!)
        wait_announced "${ports[0]}" 0
        ports=("${ports[@]:1}")
    done
    # The v2 torrent gets twice the hybrid one's share, so it finishes first.
    tui 60 \
        '(?s)v1-files .* down .*hybrid-files .* down .*v2-files .* down ' gp \
        'v1-files .* paused ' G+ \
        '>high *v2-files ' '' \
        'v1-files .* paused .*\n.*hybrid-files .* down .*\n.*v2-files .* seeding ' '' \
        '(?s)hybrid-files .* seeding .*Rates.*[⠁-⣿▁-█]' gp \
        'v1-files .* down ' '' \
        'v1-files .* seeding .*\n.*hybrid-files .* seeding .*\n.*v2-files .* seeding ' qq \
        -- --max-down 6M "$work"/{v1,hybrid,v2}.torrent
    for kind in v1 hybrid v2; do diff -r "$work/seed/$kind-files" "$work/bt/$kind-files"; done
    ;;
*)
    echo "unknown case $1" >&2
    exit 2
    ;;
esac

#!/bin/sh
# Only the disposable namespace's loopback interface receives traffic rules.
set -eu
cd "$(dirname "$0")/../.."
# A link rate per path and direction, as tc spells it. Without one, netem releases packets in bursts
# that can overflow the kernel's receive backlog, which shows as retransmissions without netem drops.
RATE=
if [ "${1:-}" = "--rate" ]; then
    RATE=$2
    shift 2
fi
# Large files from the native swarm instead of 32 MiB from the Python one.
RUN="run.py --peers 64 --mib 32 --netem-stats"
if [ "${1:-}" = "--large" ]; then
    RUN="large.py --peers 32"
    shift
fi
# Raise TCP autotuning ceilings only inside the disposable namespace.
WIDE_TCP=
if [ "${1:-}" = "--wide-tcp" ]; then
    WIDE_TCP=1
    shift
fi
export RATE RUN WIDE_TCP
profile() {
    if [ "$1" = mixed ]; then
        printf '\nMixed peers: 10, 40 and 100 ms RTT with 0, 0.1 and 0.5%% loss\n'
    else
        printf '\nAdded RTT %s ms, random loss %s%% per direction\n' "$1" "$2"
    fi
    unshare --user --map-root-user --net sh -ec '
        ip link set lo mtu 1500 up
        if [ -n "$WIDE_TCP" ]; then
            sysctl -q -w net.ipv4.tcp_wmem="4096 16384 134217728" net.ipv4.tcp_rmem="4096 131072 134217728"
        fi
        limit="limit 50000${RATE:+ rate $RATE}"
        ethtool -K lo tso off gso off gro off
        if [ "$1" = mixed ]; then
            tc qdisc add dev lo root handle 1: prio bands 3 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
            tc qdisc add dev lo parent 1:1 netem $limit delay 5ms
            tc qdisc add dev lo parent 1:2 netem $limit delay 20ms loss 0.1%
            tc qdisc add dev lo parent 1:3 netem $limit delay 50ms loss 0.5%
            # Both directions of each connection must see the same path.
            for field in src dst; do
                tc filter add dev lo parent 1: protocol ip prio 1 u32 match ip "$field" 127.0.0.16/28 flowid 1:2
                tc filter add dev lo parent 1: protocol ip prio 1 u32 match ip "$field" 127.0.0.32/27 flowid 1:3
            done
        else
            tc qdisc add dev lo root handle 1: prio bands 3 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
            tc qdisc add dev lo parent 1:1 netem $limit delay "$(($1 / 2))ms" loss "${2}%"
        fi
        # The addresses run.py --dead uses.
        tc filter add dev lo parent 1: protocol ip prio 1 u32 match ip dst 127.1.0.0/24 action drop
        if [ "$1" = mixed ]; then label=mixed; else label="$1ms-$2%"; fi
        label=$label${RATE:+-$RATE}${WIDE_TCP:+-wide-tcp}
        shift 2
        exec python3 benchmarks/network/$RUN --profile "$label" "$@"
    ' swarm "$@"
}
if [ "${1:-}" = "--only" ]; then
    rtt=$2 loss=$3
    shift 3
    profile "$rtt" "$loss" "$@"
    exit
fi
if [ "${1:-}" != "--mixed-only" ]; then
    profile 0 0 "$@"
    profile 40 0 "$@"
    profile 40 0.5 "$@"
    profile 100 0.5 "$@"
else
    shift
fi
profile mixed 0 "$@"

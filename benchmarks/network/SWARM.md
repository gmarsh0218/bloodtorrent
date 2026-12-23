# Downloads from 64 peers under latency and loss

Use the [network suite prerequisites](README.md) and Linux with user and
network namespaces, iproute2, util-linux, ethtool and kernel support for
netem, prio and u32 classification. Run as a regular user. The script
creates a new network namespace per profile and changes only its loopback
interface. It exits if the host disallows unprivileged namespaces.

```sh
# Build the four clients, then run all profiles
benchmarks/network/run.sh --swarm

# After building, run just the mixed profile or vary swarm size
benchmarks/network/swarm.sh --mixed-only
benchmarks/network/swarm.sh --peers 16 32 64 --rounds 1 --clients bloodtorrent
```

With Ubuntu's versioned Rust packages, prefix the build command with
`PATH=/usr/lib/rust-1.97/bin:$PATH`. Keep `--swarm` and `--mixed-only`
before the other options. Allow several minutes for the full comparison.
The default timeout is 60 seconds per transfer. A timeout or verification
error stops the suite.

Put `--rate` first to cap each path's link rate, and `--only RTT LOSS` or
`--mixed-only` after it to pick one profile. Use a rate for comparisons:
without one, packet bursts can overflow the kernel's receive backlog. The
backlog column counts those losses across the whole host.

```sh
# Twenty pairs with every trial saved, then paired ratios and intervals
benchmarks/network/swarm.sh --rate 2gbit --clients bloodtorrent rqbit --rounds 20 --trials target/bench/trials.csv
for metric in complete_s exit_s durable_s; do
    python3 benchmarks/network/compare.py target/bench/trials.csv bloodtorrent rqbit --metric "$metric"
done
# Another build, unreachable addresses, several sources per piece
benchmarks/network/swarm.sh --only 40 0 --build old=path/to/bt --clients old bloodtorrent --peers 32 --dead 40
benchmarks/network/swarm.sh --only 40 0.5 --sources 4
# uTP left on, as by default, and every fourth peer leaving halfway through its share
benchmarks/network/swarm.sh --only 40 0 --utp --sources 2 --depart
```

## What changes

The driver uses the same [private torrent and verification method](README.md)
as the loopback suite. Each download uses 32 MiB split into 128 pieces
of 256 KiB, with two exclusive pieces per peer. This deliberately makes
completion sensitive to slow peers and connection ramp-up. Every peer has
to contribute. The driver checks every byte after the client exits.

Use a fresh CSV for the three timings. All start at launch. `complete_s`
ends when the driver reads Bloodtorrent’s seeding report or rqbit’s
completion message on stderr. This includes the time to report verification.
The two libtorrent workers leave this field blank. `exit_s` (also
`elapsed_s`) ends at process exit. Bloodtorrent syncs before it exits,
while the rqbit worker does not. Use `durable_s` for the comparison at
equal durability. The driver calls `fsync` on the downloaded file after
either worker exits, before checking the contents. With `--metric`,
`compare.py` shows median seconds per client and the median paired speed
ratio (rival time divided by client time). It defaults to `durable_s`,
falling back to `elapsed_s` for older CSVs.

Linux netem applies half the specified added round-trip time (RTT) in
each direction, including handshakes, requests and acknowledgements.
Packet loss is independent in both directions. TCP handles recovery.
All profiles use a 1,500-byte MTU, disabled TSO, GSO and GRO, and a queue
limit of 50,000 packets per path. Even the zero-delay control uses these
settings. Compare within this suite, since the original loopback test has
a different file size, peer count and TCP configuration.

| Profile | Added RTT | Random packet loss per direction |
|---|---:|---:|
| Control | 0 ms | 0% |
| Delay | 40 ms | 0% |
| Delay and loss | 40 ms | 0.5% |
| Longer path | 100 ms | 0.5% |
| Mixed | 10 / 40 / 100 ms | 0 / 0.1 / 0.5% |

In the mixed profile, addresses ending in 16–31 use the medium path and
32–63 use the long path. All other addresses use the short path. At the
default 64 peers this gives 16 short, 16 medium and 32 long paths. At
smaller peer counts some groups may be absent. Each group has its own
netem queue under a priority scheduler.

This models selected WAN conditions locally. Public swarms also have
varying uplink limits, competing traffic, redundant pieces, peer churn
and discovery delays. The clients here receive explicit peer lists.
The fixed payload is reproducible. Random packet drops vary between runs.

## Results

These predate the connection scheduling fix and the `--rate` option. See the
[optimization report](OPTIMIZATION.md) for current numbers.

Medians of three trials per client and profile on the same WSL2 host as
the [loopback results](README.md). Total throughput includes launch,
connection setup, download, verification by the client and shutdown.
Overlap counts intersecting first-request to last-block intervals.
Drops count packets discarded by netem. Retransmissions count TCP segments
retransmitted by both ends in the namespace. TCP can retransmit without
a netem drop, for example after an ACK arrives late. The counters include
control traffic and can include delayed packets from the preceding trial.

| Profile | Client | Total MiB/s | Peak MiB | Overlap | Drops | Retransmissions |
|---|---|---:|---:|---:|---:|---:|
| Control | bloodtorrent | 10.42 | 29.00 | 20 | 0 | 403 |
| Control | libtorrent | 11.95 | 50.69 | 30 | 0 | 372 |
| Control | rqbit | 208.28 | 24.29 | 28 | 0 | 585 |
| Control | lt-python | 11.89 | 63.73 | 30 | 0 | 423 |
| Delay | bloodtorrent | 9.41 | 27.34 | 20 | 0 | 497 |
| Delay | libtorrent | 10.44 | 55.80 | 30 | 0 | 965 |
| Delay | rqbit | 33.93 | 25.62 | 64 | 0 | 2601 |
| Delay | lt-python | 10.26 | 67.31 | 30 | 0 | 289 |
| Delay and loss | bloodtorrent | 9.04 | 27.46 | 21 | 98 | 361 |
| Delay and loss | libtorrent | 7.36 | 53.11 | 30 | 91 | 142 |
| Delay and loss | rqbit | 20.66 | 25.02 | 62 | 108 | 2472 |
| Delay and loss | lt-python | 9.43 | 65.61 | 30 | 76 | 179 |
| Longer path | bloodtorrent | 6.06 | 27.91 | 21 | 129 | 244 |
| Longer path | libtorrent | 6.93 | 52.74 | 32 | 111 | 248 |
| Longer path | rqbit | 9.14 | 25.38 | 62 | 115 | 373 |
| Longer path | lt-python | 5.95 | 64.80 | 34 | 116 | 213 |
| Mixed | bloodtorrent | 5.78 | 27.35 | 20 | 69 | 362 |
| Mixed | libtorrent | 6.44 | 52.76 | 24 | 66 | 225 |
| Mixed | rqbit | 9.17 | 24.80 | 32 | 67 | 258 |
| Mixed | lt-python | 6.76 | 65.58 | 25 | 58 | 166 |

The 64-peer control highlights connection startup. At the time, Bloodtorrent's
[engine](../../pkg/engine/engine.blood) attempted connections on a one-second
tick with at most 20 outstanding dials. With 64 required peers the fourth
batch starts about three seconds after the first, limiting this 32 MiB
test to roughly 10.7 MiB/s even with instant transfers. A larger payload
or fewer required peers reduces the effect of this fixed cost.

See the [optimization report](OPTIMIZATION.md) for the follow-up scheduling,
request depth and memory experiments against rqbit.

## Long, fast TCP paths

For a large transfer from the native Rust sender, build the Rust workers and
the release client in `target/bench`. With the baseline binary saved as
`bt-pace`, run a rotating comparison using this command.

```sh
benchmarks/network/swarm.sh --rate 1gbit --large --wide-tcp --only 100 0 \
  --peers 1 2 4 --layouts 256 --out /dev/shm --rounds 5 --reqq 2048 \
  --build pace=target/bench/bt-pace --clients pace bloodtorrent rqbit \
  --trials target/bench/long.csv
```

- Omit `--reqq` for the original sender with no extension support. With
  `--reqq N`, a peer that negotiates BEP 10 gets an empty extension map
  and a request queue advertisement before the unchoke. The sender does
  not enforce this limit. Zero exercises the client's unknown-limit case.
- Omit `--wide-tcp` to use the system's usual TCP autotuning ceilings. This
  switch raises both ceilings to 128 MiB **only inside the network namespace**.
  A 2 Gbit/s path at 100 ms needs about 24 MiB of data in flight even before
  accounting for kernel bookkeeping. Small socket buffers can hide a change
  in the request window.
- The first speed column divides the layout size in MiB by the time from
  launch through verified completion. The driver also records exit time,
  durability, CPU seconds, client peak RSS and repeated payload. It checks
  every byte after each trial. The rate applies to the whole emulated path.

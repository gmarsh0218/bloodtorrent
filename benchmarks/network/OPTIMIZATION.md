# How Bloodtorrent can outperform rqbit

## Outcome

Steps 1 to 3 below are implemented. Step 4 was measured and needed no
change. The rest of this report is the original analysis, and describes
the engine as it was at `614e10e`.

- **Dialing** refills once per turn when a slot or candidate comes free, up
  to 64 pending and 16 outright failures a turn. The last of 64 peers is
  now accepted 65 ms after launch at 40 ms RTT, where it took 3 s. With 40
  unreachable addresses listed ahead of 32 live peers, limits of 20, 32 and
  64 finished in 20.7, 10.8 and 0.6 s.
- **Request depth** starts at 16 and goes to 32 on the first answer within a
  second. After that it follows twice the delivery rate times the quickest
  response, up to 250, and falls back to 16 while pieces waiting for the disk
  fill half the memory bound. `Status` counts duplicate and cancelled bytes.
- **Memory**: all sockets read into one shared 256 KiB buffer, and a
  connection keeps only its unfinished message. This replaces the smaller
  read cap. Up to 8 MiB of piece buffers are reused after they are written.
- **Picker and disk worker** are unchanged. Over 1 GiB from 64 peers with 8
  sources per piece, SHA-1 was 71% of user CPU and no scan reached 1.5%.
  That transfer went from 297 to 524 MiB/s (rqbit 324) and peak RSS from 66
  to 17 MiB (rqbit 30), medians of three.

### On top of Phase 2

The sections below were measured before uTP, encryption and v2 support
were merged. Rebased onto those, with uTP off because the test peers speak
only TCP:

| Test | Master | This change | rqbit |
|---|---:|---:|---:|
| 40 ms, 2 Gbit/s, MiB/s (5 trials) | 9.41 | 62.62 | 54.76 |
| 40 ms, 2 Gbit/s, peak MiB | 31.41 | 28.83 | 24.25 |
| 1 GiB, 8 sources, MiB/s (3 trials) | 317.32 | 505.36 | 325.10 |
| 1 GiB, 8 sources, peak MiB | 50.65 | 40.76 | 29.87 |

One-peer loopback is 1.10 (1.05–1.15) times master over 30 pairs. Peak
memory is no longer within 10% of rqbit. The lossy profiles were not
repeated.

With uTP on, the default, TCP-only peers still started about 3 s late at
this point. The next section removes that.

### TCP and uTP at once

The engine used to try uTP first and wait 3 s before falling back to TCP.
Now it dials both as one connection, which takes one slot, and greets over
whichever connects first. Over five pairs at 40 ms with uTP on, the median
went from 8.95 to 62.98 MiB/s and peak RSS from 42.83 to 30.32 MiB.

Transmission allows one pending handshake per IP address. It hears our uTP
first and then hangs up on the TCP connection that beat it here. So a uTP
link that has connected stays until the peer greets us over TCP, and takes
over if TCP is closed. `interop.sh race` covers this at 40 ms RTT.

These runs leave uTP on. Peers speak only TCP and the link rate is 2 Gbit/s.
The first five rows and the departing ones are 32 MiB. The four impaired
profiles ran at the same time, as did the two departing ones. The ratio is
above 1 when Bloodtorrent is faster.

| Profile | Pairs | MiB/s | rqbit MiB/s | Speed ratio (95% CI) | RSS | rqbit RSS |
|---|---:|---:|---:|---:|---:|---:|
| Control | 20 | 150.22 | 198.01 | 0.76 (0.68–0.79) | 29.61 | 22.90 |
| 40 ms | 20 | 60.87 | 56.05 | 1.05 (0.99–1.14) | 30.22 | 23.79 |
| 40 ms, 0.5% | 20 | 18.37 | 20.97 | 0.94 (0.80–0.98) | 30.13 | 24.07 |
| 100 ms, 0.5% | 20 | 9.51 | 9.20 | 1.00 (0.93–1.07) | 29.90 | 24.13 |
| Mixed | 20 | 11.08 | 9.90 | 1.15 (0.96–1.41) | 27.04 | 22.40 |
| Departing, 40 ms | 10 | 48.48 | 47.66 | 1.00 (0.90–1.03) | 30.29 | 23.94 |
| Departing, 40 ms, 0.5% | 10 | 18.71 | 19.51 | 0.97 (0.81–1.35) | 30.34 | 23.84 |
| 1 GiB, 40 ms | 10 | 95.74 | 101.39 | 0.95 (0.87–1.00) | 35.10 | 27.51 |

No download failed. **The 10% target is still not met**, and at 40 ms with
0.5% loss this build was slower than rqbit. Nothing points to the race: two
more batches of 20 there put uTP on against off at 0.96 (0.77–1.42) and
1.03 (0.92–1.19), though such wide intervals could hide a small cost. Peak memory is 21–32% above rqbit in the 20-pair profiles.

In the departing runs every fourth peer leaves halfway through its share and
each piece has two sources. The 1 GiB runs lost packets to the kernel's
receive backlog even with a link rate, a median of 10,733 per download for
Bloodtorrent and 6,413 for rqbit, so they say less about the clients.

### Against rqbit, before Phase 2

Twenty interleaved pairs per profile, 64 peers, 32 MiB and a 2 Gbit/s link
rate. No download failed. The ratio is the median of paired elapsed times,
above 1 when Bloodtorrent is faster. The four delayed profiles ran at the
same time in separate namespaces.

| Profile | MiB/s | rqbit MiB/s | Speed ratio (95% CI) | RSS | rqbit RSS |
|---|---:|---:|---:|---:|---:|
| Control | 164.70 | 199.24 | 0.82 (0.76–0.85) | 22.55 | 22.77 |
| 40 ms | 60.67 | 55.44 | 1.09 (0.98–1.15) | 22.80 | 24.29 |
| 40 ms, 0.5% | 19.62 | 20.24 | 0.97 (0.86–1.21) | 22.30 | 24.06 |
| 100 ms, 0.5% | 8.89 | 9.71 | 0.99 (0.80–1.15) | 22.50 | 24.26 |
| Mixed | 9.68 | 10.33 | 0.97 (0.88–1.17) | 14.79 | 22.59 |

**The 10% target is not met.** The impaired profiles are at parity. The
memory, failure and loopback criteria are met: against the old build over 14
pairs, 1, 4 and 16 peers came out at 1.07, 0.99 and 1.02.

Bloodtorrent syncs its files before exiting and this rqbit worker never
does. Without that sync, a throwaway build ran at 1.02 (1.01–1.02) times
rqbit in the control and 1.22 (1.16–1.26) at 40 ms. In the same batches the
normal build managed 0.42 and 1.01, so sync cost also varies a lot between
runs. The sync stays.

On the lossy profiles 90% of the payload is sent within 0.6 s and the
remaining seconds go to the few peers waiting on TCP retransmission. Each
piece has one source here, so no client can fetch it elsewhere.

### Correction to the earlier measurements

Without a link rate, netem releases packets in bursts that overflow the
kernel's 1,000-packet receive backlog. About 3,000 packets per download were
lost this way in the 40 ms profile and do not show as netem drops. This
likely explains the retransmissions under *Memory experiment*, and it
affects every table below. `swarm.sh --rate 2gbit` brought retransmissions
there from about 2,000 to 80.

### Not covered

There are no runs with matched loss schedules: the installed iproute2 6.1
cannot seed netem. Handshake and verified-piece times are not recorded; the
driver logs accept, first whole piece sent and 90% sent instead.
[All trials](trials.csv) from the paired runs here are saved, the newer ones
in the batches that start with `race`.

## Decision

Start with connection scheduling. Bloodtorrent already led rqbit on all
three [128 MiB loopback downloads](README.md), including 504 versus 354
MiB/s at 16 peers. It lost all five [64-peer trials](SWARM.md). The larger
swarm changes the amount of work per connection as well as the network.
Each peer owns just 512 KiB, and finishing requires every peer. Time to
reach the last peer matters more here than sustained bandwidth.

**The first change to build is a bounded, event-driven dialer.** In an
isolated experiment, simply refilling the existing 20 connection slots
after each poll batch reached 61.26 MiB/s with 40 ms RTT and no injected
loss. The existing client recorded 9.41 MiB/s in the original suite.
rqbit reached 29.69 MiB/s in the new run. This establishes a useful
direction. It does not establish a general win on lossy networks.

The 32-block prototype exceeded rqbit’s median throughput in all five
profiles in its batch, but used 27–52% more peak RSS. Adding the smaller
read cap brought memory down to or below rqbit in every profile. That
combined build was 61% faster at 40 ms without loss and within 6% of
rqbit in either direction on the three lossy profiles. **Prioritize
scheduling, then tune request depth and receive size independently.**
The results do not justify shipping all four edits together.

## Where the three seconds go

The [engine](../../pkg/engine/engine.blood) calls `dial_more` from
`tick` once per second. It starts up to 20 dials at a time. A successful
connection moves from Connecting to Greeting on socket readiness, freeing
a slot, but that slot can sit empty until the next tick. With 64 required
peers, even successful connections start in waves of 20, 20, 20 and 4.
The final wave starts about three seconds in. The resulting ceiling of
32 MiB / 3 s = 10.67 MiB/s closely matches the measured 10.42 MiB/s control.

rqbit 9.1.0 uses an outgoing peer queue and a semaphore with a default
limit of 128 in `torrent_state/live/mod.rs` (`task_peer_adder`).
The important difference is how promptly the next peer can start. The
Bloodtorrent experiment below separates that effect from the limit itself.

## What I tested

I built temporary release binaries from revision `614e10e` and used the
[swarm driver](swarm.sh) on the same Ryzen 7 9800X3D WSL2 host. The
production client is unchanged. Numbers are median end-to-end MiB/s,
including process launch, verification, writes and exit. Each new column
uses three downloads per profile, rotating the order of clients. **Stock**
is the historical result from the original report. The other columns
were measured together. All clients received identical payloads and
piece assignments. Linux chose random drops independently for each trial.

| Profile | Stock | Refill | 64 dials | 32 blocks | rqbit |
|---|---:|---:|---:|---:|---:|
| Control | 10.42 | 280.07 | 243.17 | 319.80 | 219.03 |
| 40 ms | 9.41 | 61.26 | 81.36 | 74.16 | 29.69 |
| 40 ms, 0.5% | 9.04 | 17.12 | 18.40 | 24.50 | 20.13 |
| 100 ms, 0.5% | 6.06 | 8.52 | 7.63 | 10.78 | 8.57 |
| Mixed | 5.78 | 10.82 | 10.08 | 10.09 | 9.16 |

### Reproduce the variants

Make these changes in a disposable copy, building each variant with
`blood build bt.main --release -o target/bench/bt`. Run
`benchmarks/network/swarm.sh --clients bloodtorrent rqbit --rounds 3`
after building the [network workers](README.md). To interleave several
builds, give each a distinct binary name in the driver's `CLIENTS` map
and route those names through the Bloodtorrent branch of `command`.

1. **Refill** adds `e.dial_more(std.sys.Clock.now())` immediately after
   `e.ready = ready` in `Engine.turn`. Keep the existing tick call.
2. **64 dials** adds `MAX_DIALING = 64` to Refill. Leave the total peer
   limit at 80.
3. **32 blocks** starts from 64 dials and changes `MIN_PIPELINE` from 16
   to 32 in [core.blood](../../pkg/core/core.blood). That constant also
   affects the per-second depth formula.
4. **32 KiB reads** starts from 64 dials with the original 16-block
   minimum. Pass `std.num.min(budget, 32768)` to `fd_recv` in
   `Engine.read_from`. Keep the per-turn budget at 256 KiB.
5. **Combined** uses the 32-block variant with 32 KiB reads. The
   [experimental patch](experiment.patch) captures the exact edits.
   It applies to the original checkout with `git apply` and is for
   measurement only.

### Memory experiment

In a second batch I repeated 64 dials against the smaller read size and
rqbit. RSS is peak resident memory in MiB.

| Profile | 64 dials RSS | 32 KiB reads RSS | rqbit RSS | 64 dials MiB/s | 32 KiB reads MiB/s | rqbit MiB/s |
|---|---:|---:|---:|---:|---:|---:|
| Control | 40.43 | 24.57 | 24.79 | 275.26 | 285.43 | 206.37 |
| 40 ms | 39.10 | 26.21 | 25.92 | 77.29 | 62.74 | 35.03 |
| 40 ms, 0.5% | 37.32 | 25.11 | 26.16 | 16.98 | 18.46 | 17.25 |
| 100 ms, 0.5% | 39.11 | 24.55 | 25.69 | 8.44 | 10.35 | 8.09 |
| Mixed | 32.73 | 19.28 | 25.36 | 9.94 | 8.41 | 11.73 |

Smaller reads consistently cut peak RSS. They also coincided with an
increase from 234 to 2,377 TCP retransmissions at 100 ms and 0.5% loss.
Netem drops were 114 and 145 respectively. This distinction matters
because the retransmission counter includes both endpoints. Inspect
receive queue occupancy, ACK timing, syscall counts and reactor delays
before adopting a smaller cap. Test 64 and 128 KiB as intermediate sizes.

### Combined experiment

This third batch compares the complete prototype directly with rqbit.
The percentage is the change in median throughput relative to rqbit.
RSS is in MiB. Compare within each batch because loss and timing varied.

| Profile | Combined MiB/s | rqbit MiB/s | Speed difference | Combined RSS | rqbit RSS |
|---|---:|---:|---:|---:|---:|
| Control | 198.39 | 198.20 | +0.1% | 21.18 | 24.65 |
| 40 ms | 55.75 | 34.60 | +61.1% | 26.15 | 26.27 |
| 40 ms, 0.5% | 17.11 | 17.78 | -3.8% | 25.02 | 25.76 |
| 100 ms, 0.5% | 8.75 | 8.30 | +5.4% | 25.54 | 25.68 |
| Mixed | 9.96 | 10.04 | -0.8% | 18.11 | 24.92 |

The [measurement CSV](experiment.csv) includes all three batches of
medians, including sender rate, overlap, drops and retransmissions.
Individual trial durations were not retained by the driver.

The mixed result is especially sensitive to the run. The 64-dial build
went from 10.08 versus 9.16 MiB/s in the first batch to 9.94 versus
11.73 in the second. Even the ranking changed. Treat small gaps as
unresolved until the repeated comparison below.

## Implementation sequence

### 1. Start connections as soon as slots open

Use a pending-work flag set when candidates arrive, a connection succeeds
or fails, or an existing peer leaves. Refill once after processing the
ready batch and worker completions. Keep the timer for retry deadlines
and idle maintenance. Skip new dials during shutdown. The experimental
unconditional call proves timing matters but can scan up to 2,000
candidates on every busy turn.

Keep the 80-peer limit, duplicate suppression, bans and retry deadlines.
Count failed starts against a per-turn attempt budget so a list of
unreachable addresses cannot stall the reactor. Compare 20, 32 and 64
pending connections under unreachable peers before choosing a default.
Record first and last dial, handshake, first block and last verified
piece timestamps. The direct test is whether the last healthy peer
starts without waiting for a second tick.

### 2. Pay for requests only when they keep the connection busy

The [request scheduler](../../pkg/core/core.blood) starts with 16 requests
of 16 KiB, exactly one piece here. With 32 requests it can ask for both
pieces immediately. The current rate adjustment runs once a second,
after many of these short transfers have already finished. At 40 ms
and 0.5% loss, the 32-block trial reached 24.50 MiB/s versus 18.40 for
64 dials alone and 20.13 for rqbit. Random loss and three samples make
this a candidate for replication.

Try an early ramp based on delivered bytes and request-to-block time.
Start at 16, increase toward 32 when early requests complete promptly,
and estimate the useful outstanding bytes from delivery rate multiplied
by response time. Track queue delay separately from network RTT. Clamp
depth to the existing maximum of 250, honor choke and snub state, and
reduce the window when disk work backs up. Track duplicate and cancelled
bytes alongside throughput. At 64 peers, 32 requests each represent
32 MiB of potential outstanding data. Actual allocation depends on
which blocks have arrived.

### 3. Control the memory cost of concurrency

Measure receive buffer capacities, active piece bytes, queued commits
and allocation counts separately. The [read loop](../../pkg/engine/engine.blood)
keeps an input buffer per connection. The piece assembler allocates a
zeroed piece on its first block and moves completed pieces to the disk
worker. The 256 MiB piece budget does not cap total process RSS.
Test bounded receive growth and reuse of completed piece buffers with
a strict pool byte limit. Return buffers only after verification and
writing finish. Preserve the ability to assemble large frames across
multiple reads.

### 4. Profile sustained downloads before changing the picker or disk worker

In [picker.blood](../../pkg/core/picker.blood), `choose_piece` scans
the piece table and `find_active` scans partial pieces. The engine also
looks up connections by linear search and flushes every connection.
Count scans and CPU time per MiB on large, replicated torrents. If the
scans dominate, index peer IDs and active pieces first, maintaining
indices when entries move. Keep rarest-first selection and randomized
tie breaking.

The [disk worker](../../pkg/engine/jobs.blood) handles hashing and writing
serially and syncs at shutdown. Measure queue age, hash time, write time
and final sync separately. Only split hashing into a bounded worker pool
if commits limit throughput. Keep verification before writing, surface
disk errors and retain shutdown sync. Compare both clients at equivalent
durability boundaries before drawing storage conclusions.

## How to decide whether we beat rqbit

Use these proposed acceptance criteria for a release candidate. They
are stricter than the exploratory measurements above.

1. **Correctness first.** Run Blood tests, the existing simulated swarm
   and Transmission interop. Add cases for delayed connects, refused
   sockets, stalled handshakes, duplicate addresses, tracker arrivals,
   stop during a burst, corrupted pieces and disk failures. Verify the
   outstanding dial limit and memory bound after every transition.
2. **Separate startup from sustained speed.** Repeat the 32 MiB test at
   16, 32 and 64 peers and add a 1 GiB transfer with 64 peers. Compare
   total elapsed time, time to first verified piece, time to 90% and
   time from 90% to completion. Repeat with several sources per piece,
   bandwidth caps and departing peers. The current exclusive assignment
   cannot demonstrate the benefit of endgame duplication.
3. **Measure the distribution.** Save individual trials, alternate the
   client order, run at least 20 pairs per profile and record failures.
   Compare paired elapsed-time ratios and report bootstrap confidence
   intervals. Replay matched impairment schedules where feasible.
   Independent packet drops can produce different stalls on each run.
4. **Define the win in advance.** Aim for at least 10% higher median
   end-to-end throughput than rqbit in each impaired profile, with the
   95% confidence interval excluding parity, no increase in failed
   downloads and peak RSS within 10% of rqbit. Preserve the existing
   1/4/16-peer loopback throughput within 5%. Report any missed target
   individually so a large control win cannot hide a long-path loss.

## What to defer

Do not spend the first iteration on SHA-1, metadata decoding or adding
disk threads. The [hash benchmarks](../README.md) already put the two
clients close together. A 32 MiB payload at 2,400 MiB/s takes roughly
13 ms of standalone hashing, far below the observed connection delays.
Revisit this ordering if profiling sustained transfers reveals a different
bottleneck.

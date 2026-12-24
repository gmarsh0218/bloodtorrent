# Loopback downloads

Run from the repository root on Linux with the [benchmark dependencies](../README.md)
and Blood packages installed. The first build also fetches the full rqbit
client and its dependencies. Allow space for Rust builds and the test file.

```sh
benchmarks/network/run.sh
# Short correctness run
benchmarks/network/run.sh --mib 8 --rounds 1
# Custom swarm sizes and clients
benchmarks/network/run.sh --clients bloodtorrent rqbit --peers 2 8 --rounds 5
```

On Ubuntu with versioned Rust packages, prefix these commands with
`PATH=/usr/lib/rust-1.97/bin:$PATH`. Use `--timeout` to adjust the 60-second
limit per download. After building, `python3 benchmarks/network/run.py`
reruns the suite without rebuilding.

## Method

The driver generates a deterministic 128 MiB private torrent with 256 KiB
pieces. A Python event loop serves the payload from memory over TCP. Each
peer listens on a distinct loopback address and advertises every Nth piece,
so the client must download from all N peers. Clients get an explicit peer
list. No tracker, public swarm or external payload is involved.

Each trial starts a fresh client with an empty output directory. The driver
checks the exit status, confirms that each peer sent data and compares the
entire file to the source outside the timer. It deletes the output after
each trial. Medians cover three trials per configuration, rotating client
order. BencodePy has no transfer engine. The Python libtorrent client uses
the same engine and settings as the C++ client.

- **Send MiB/s** divides useful payload size by the interval from the first
  request to the final block handed to the sender's TCP transport. Socket
  buffering can put this ahead of receipt. This includes gaps between peers.
- **Exit MiB/s** (formerly **Total MiB/s**) uses wall time from process launch to exit, including
  session setup, connections, piece verification, file writes and shutdown.
  It excludes the driver's final comparison. The OS may cache writes.
  For equal durability, compare **durable_s**. See the [swarm timing
  definitions](SWARM.md#what-changes) for all three times.
- **Peak MiB** is the largest Linux client VmHWM observed by polling
  /proc/PID/status every 5 ms. This includes shared mappings and runtime
  memory, excludes the peer driver and can miss a peak just before exit.
- **Overlap** counts the maximum number of peer service intervals covering
  the same instant. Each interval spans a peer's first request to its last
  block submission, including idle gaps. It measures neither open socket
  count nor simultaneous CPU execution.

The sender shares one event loop across peers. Its CPU capacity, the
filesystem cache and loopback latency all affect these results. They do
not predict public swarm performance or isolate the network stack.

See [LARGE.md](LARGE.md) for large and many-file downloads, seeding and restarts.

## Results

AMD Ryzen 7 9800X3D, Ubuntu 24.04 under WSL2, Blood 0.0.19, libtorrent
2.0.10 (C++ and CPython 3.12.3), rqbit 9.1.0. Each row summarizes three
verified 128 MiB downloads.

| Client | Peers | Send MiB/s | Total MiB/s | Peak MiB | Overlap |
|---|---:|---:|---:|---:|---:|
| bloodtorrent | 1 | 834.99 | 405.53 | 6.02 | 1 |
| libtorrent | 1 | 912.73 | 193.64 | 145.25 | 1 |
| rqbit | 1 | 181.28 | 166.66 | 14.75 | 1 |
| lt-python | 1 | 914.44 | 186.58 | 157.90 | 1 |
| bloodtorrent | 4 | 872.89 | 418.25 | 7.54 | 4 |
| libtorrent | 4 | 997.20 | 161.45 | 148.59 | 4 |
| rqbit | 4 | 357.81 | 308.62 | 17.45 | 4 |
| lt-python | 4 | 1069.69 | 159.41 | 164.24 | 4 |
| bloodtorrent | 16 | 993.22 | 503.81 | 13.24 | 16 |
| libtorrent | 16 | 1106.43 | 161.66 | 153.48 | 16 |
| rqbit | 16 | 443.26 | 353.70 | 22.61 | 16 |
| lt-python | 16 | 1074.10 | 159.82 | 162.87 | 16 |

## WAN emulation

[Run the 64-peer swarm suite](SWARM.md) to compare added latency, packet
loss and mixed paths in isolated Linux network namespaces.

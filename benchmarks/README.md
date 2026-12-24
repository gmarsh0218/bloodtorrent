# Torrent library benchmarks

Run `blood pkg fetch` and `benchmarks/run.sh` from the repository root.
Use `--smoke` for a correctness pass, `--suite distros` for the two Linux
distribution torrents, or `--suite core` for everything else.

In addition to the project's Blood and Clang toolchain, install Python 3.10+
with venv and libtorrent bindings, a C++17 compiler, pkg-config, libtorrent
2.0 and OpenSSL development headers, and recent stable Rust with Cargo.
On Ubuntu 24.04 with versioned Rust packages, the following worked here.

```sh
sudo apt-get install g++ pkg-config libtorrent-rasterbar-dev libssl-dev cargo-1.97 python3-libtorrent python3-venv
PATH=/usr/lib/rust-1.97/bin:$PATH benchmarks/run.sh
```

The script builds release binaries, creates a virtual environment with access
to system packages and installs BencodePy 0.9.5. First use fetches locked Rust
dependencies and seven SHA-256 checked metadata files from pinned GitHub
commits. The files stay under `target/bench/`. No tracker or peer connections
are made and no torrent payloads are downloaded.

## Website

`benchmarks/record.sh` measures the installed Blood version with this suite and
the [network suites](network/README.md), and saves every batch and download in
`benchmarks/results/<version>/`. Run it on an idle machine and commit the folder.
A push to master then publishes it. The page lists every version with a folder.

```sh
python3 site/build.py && python3 -m http.server -d target/site   # preview
```

## Published benchmarks recreated

- [BencodePy](https://github.com/eweast/BencodePy/tree/a9c145bd087c61dd8fb28a9dfad46d085c8b8290/tests/benchmarks)
  decodes and encodes five torrents in memory. We use the original TorA through
  TorE samples, time each separately and release each result immediately.
  The original profiles a batch and retains results.
- [Bento](https://github.com/folz/bento/blob/master/bench/generate_data.exs)
  isolates different data shapes. We reproduce the DHT find_node query, 10,000
  files, 8 MiB piece string, tracker scrape with 2,000 binary keys, 100,000
  integers and 50,000 strings. Python generates different deterministic
  random bytes. The 10,000-deep list exceeds Blood's default depth of 64
  and is omitted. These inputs exercise the codec alone.
- [fbdtemme/bencode](https://github.com/fbdtemme/bencode/tree/d30b335336c02f43100930b73e1da3fb8a388927/benchmark/resources)
  compares decoders including libtorrent. We use its original Fedora 30
  and Ubuntu 20.04.1 metadata for decoding and add full v1 parsing.

Python libtorrent exposes the same C++ engine through Python. Its recent
[PyPI downloads](https://pypistats.org/packages/libtorrent) exceeded those of
[torf](https://pypistats.org/packages/torf) and
[torrentool](https://pypistats.org/packages/torrentool) when checked.
Downloads are a popularity proxy. BencodePy adds a pure-Python codec.

## How to read the results

Each worker reads identical bytes and warms up outside the timer. The driver
calibrates batches to about 50 ms, rotates worker order and takes the median
of five batches, each in a fresh process. Results include the worker loop,
return-value handling and result destruction. Python timings include binding
and interpreter overhead. Small gaps may be noise.

- **Decode** constructs the library's generic representation. Blood and C++
  return indexes into the input, rqbit borrows strings in a value tree, and
  Python builds Python objects. The 8 MiB string can be referenced without
  scanning its contents. libtorrent also defers integer conversion.
- **Encode** serializes an already decoded value into a new buffer. C++ uses
  an owning entry and a string back inserter. Every codec must first convert
  the input back to identical bytes outside the timed loop.
- **Parse** includes decoding, info hashing and validation with Blood's
  `bt.metainfo.parse`, libtorrent's `torrent_info` or rqbit's
  `torrent_from_bytes` and `validate`. Validation and ownership differ.
  The driver checks a weighted digest checksum plus file count and piece
  string length. Synthetic torrents use 256 KiB pieces.
- **Hash** uses the same resident buffer through `std.crypto.sha1`,
  `libtorrent::hasher` or `librqbit-sha1-wrapper`. The Python bindings lack
  a standalone hasher. BencodePy only supports the codec tests.

## Local results

AMD Ryzen 7 9800X3D, Ubuntu 24.04 under WSL2. Blood 0.0.19 with Clang 18.1.3,
libtorrent 2.0.10 with GCC 13.3 and CPython 3.12.3, rqbit core and bencode
9.1.0 with Rust 1.97.1, BencodePy 0.9.5. These in-memory timings exclude
process startup, file reads and network transfers.

### Parse in µs per operation (lower is better)

| Input | bloodtorrent | libtorrent C++ | rqbit | libtorrent Python |
|---|---:|---:|---:|---:|
| Fedora 30 | 62.39 | 124.62 | 59.57 | 250.01 |
| Ubuntu 20.04.1 | 31.19 | 63.74 | 29.68 | 68.04 |
| 1 file, 64 pieces | 0.74 | 2.10 | 1.10 | 4.03 |
| 1 file, 16384 pieces | 142.89 | 277.93 | 132.17 | 587.59 |
| 1000 files, 1000 pieces | 115.80 | 342.61 | 156.52 | 348.63 |

### Decode in µs per operation (lower is better)

| Input | bloodtorrent | libtorrent C++ | rqbit | libtorrent Python | BencodePy |
|---|---:|---:|---:|---:|---:|
| Fedora 30 | 0.19 | 0.28 | 0.46 | 165.14 | 10.66 |
| Ubuntu 20.04.1 | 0.19 | 0.28 | 0.49 | 70.09 | 10.04 |
| TorA | 0.15 | 0.23 | 0.42 | 2.93 | 7.76 |
| TorB | 0.15 | 0.23 | 0.43 | 3.05 | 8.11 |
| TorC | 0.14 | 0.22 | 0.37 | 2.43 | 6.96 |
| TorD | 0.42 | 0.68 | 1.37 | 266.19 | 27.85 |
| TorE | 0.21 | 0.36 | 0.61 | 3.01 | 11.73 |
| find_node | 0.08 | 0.17 | 0.23 | 1.04 | 4.53 |
| files 10k | 343.37 | 511.42 | 1157.25 | 6388.35 | 26765.51 |
| pieces 8 MiB | 0.06 | 0.12 | 0.14 | 10823.34 | 121.52 |
| scrape 2k | 90.21 | 228.90 | 323.12 | 1249.69 | 5918.26 |
| integers 100k | 629.94 | 409.75 | 1264.38 | 12081.72 | 29754.01 |
| strings 50k | 195.30 | 309.92 | 690.37 | 6500.05 | 16800.54 |

### Encode in µs per operation (lower is better)

| Input | bloodtorrent | libtorrent C++ | rqbit | libtorrent Python | BencodePy |
|---|---:|---:|---:|---:|---:|
| TorA | 0.54 | 16.80 | 2.42 | 21.87 | 17.34 |
| TorB | 0.45 | 16.78 | 2.12 | 21.14 | 16.72 |
| TorC | 0.32 | 13.76 | 2.04 | 17.48 | 14.58 |
| TorD | 2.55 | 259.00 | 194.47 | 460.47 | 97.15 |
| TorE | 0.36 | 4.85 | 2.67 | 10.30 | 12.34 |
| find_node | 0.10 | 0.14 | 0.72 | 1.84 | 6.01 |
| files 10k | 420.65 | 551.56 | 2654.59 | 10753.33 | 15122.63 |
| pieces 8 MiB | 133.90 | 12282.02 | 5234.66 | 18263.23 | 2701.39 |
| scrape 2k | 125.13 | 258.99 | 886.44 | 2405.44 | 3371.69 |
| integers 100k | 645.70 | 898.54 | 1891.20 | 16843.40 | 21683.35 |
| strings 50k | 265.46 | 649.02 | 806.19 | 8648.91 | 10253.80 |

### Hash in MiB/s (higher is better)

| Input | bloodtorrent | libtorrent C++ | rqbit |
|---|---:|---:|---:|
| 16 KiB | 2370.63 | 2384.63 | 2301.25 |
| 256 KiB | 2377.90 | 2390.15 | 2375.23 |
| 1024 KiB | 2404.58 | 2395.93 | 2349.27 |


## Network and memory

The [loopback suite](network/README.md) measures TCP transfers, peak client
RSS and overlapping peer activity with the full download clients.

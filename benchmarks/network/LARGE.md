# Large downloads, seeding and restarts against rqbit

Measured on 23 December 2026 against rqbit 9.1.0, with 16 cores under
WSL2 and an ext4 disk. Peers are native threads on the same machine that compute
their data instead of reading it, so these are the limits of the client and
the disk, not of a network. Figures are medians. Every trial is in
[trials](trials), and every downloaded byte was checked.

- **Complete** ends when every piece is verified and handed to the system.
- **On disk** ends when the files are synced. Bloodtorrent syncs before it
  exits. rqbit does not, so the driver does it after rqbit has exited.

## Downloads

Eight peers, three to five rounds. The first three rows are a build with the
many-files fix, on top of #7. The rest are an older build, from before #7.

| Download | Complete, s | rqbit | On disk, s | rqbit |
|---|---:|---:|---:|---:|
| 8 files of 1 GiB | 9.6 | 39.7 | 10.2 | 40.0 |
| 2,000 files, 4 KiB to 4 MiB | 1.0 | 3.0 | 5.7 | 8.1 |
| 10,000 files of 64 KiB | 2.7 | 2.2 | 8.9 | 34.9 |
| 2 GiB, 256 KiB pieces | 1.2 | 6.3 | 7.2 | 9.0 |
| 2 GiB, 1 MiB pieces | 1.1 | 8.7 | 5.9 | 10.8 |
| 2 GiB, 16 MiB pieces | 3.3 | 7.9 | 5.3 | 9.8 |
| 8 torrents of 1 GiB at once | 10.3 | 40.6 | 12.3 | 41.2 |
| 1 GiB, 32 peers at 2 MiB/s each | 16.0 | 16.1 | 16.4 | 16.4 |
| 1 GiB, 32 peers at 0.25 to 10 MiB/s | 18.3 | 21.0 | 20.2 | 21.3 |

- Completion of the 10,000 files varies a lot, from 0.9 to 3.6 s here. A
  later batch of seven rounds, not saved here, had a median of 1.4 s against rqbit's 2.3 s.
- Their time to disk depends on how fast the disk syncs small files, which
  changed between batches for reasons not found. rqbit took 7.3 s in an earlier
  batch and 9.5 s in a single round with the same files. Do not read the 34.9 s
  as a steady fourfold lead.
- `bt` takes one torrent per process, so the eight torrents ran as eight
  processes with 419 MiB between them. `bt-tui` ran them in one, in 10.9 s and
  371 MiB. rqbit needed 37 MiB.

## Seeding

A complete torrent in the page cache, five rounds. Bloodtorrent has its
default 8 upload slots. rqbit does not limit them.

| Torrent | Downloaders | MiB/s | rqbit | CPU s | rqbit | Peak MiB | rqbit |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2 GiB | 1 | 1244 | 203 | 2.0 | 14.2 | 13.5 | 14.4 |
| 2 GiB | 8 | 1983 | 340 | 10.8 | 176.2 | 18.0 | 20.0 |
| 2 GiB | 32 | 2016 | 319 | 41.9 | 751.0 | 19.4 | 23.4 |
| 8 × 1 GiB | 1 | 1230 | 196 | 8.2 | 57.8 | 14.5 | 14.6 |

## Restarts

Time until the client knows where it stands, with 4 GiB in one file, five
rounds. Damage is one flipped byte in 1% of the pieces, which eight peers can
replace.

| Files | Saved progress | Cached | Seconds | rqbit |
|---|---|---|---:|---:|
| Intact | No | Yes | 0.22 | 1.91 |
| Intact | No | No | 3.31 | 5.53 |
| Intact | Yes | Yes | 0.01 | 0.02 |
| Intact | Yes | No | 0.01 | 0.13 |
| Damaged | No | Yes | 0.24 | 2.06 |
| Damaged | No | No | 3.32 | 5.11 |
| Damaged | Yes | Yes | 0.29 | missed |
| Damaged | Yes | No | 3.31 | missed |

With saved progress, rqbit reported the damaged files as complete in every
trial. Its session list was removed first, so that it could be given peers, and
its record of finished pieces kept. Bloodtorrent saw that they had changed since, and repaired them. The
results with 8 × 1 GiB are alike.

## Where rqbit is ahead

- **Memory.** Downloads of one torrent peaked at 48 to 106 MiB against 21 to
  27 for rqbit, and rechecks at about 75 against 14. Over emulated links
  with 16 to 64 peers it is around 110 to 270 against 19 to 29. A piece
  stays in memory until it has been verified, because unverified data is never
  written.
- **Time to exit**, where the disk is the limit, since rqbit leaves the
  writing to the system.

## Reproduce

Build `target/bench/bt` and the Rust workers as in the [README](README.md).

```sh
python3 benchmarks/network/large.py --peers 8 --layouts 8x1024 --rounds 5
python3 benchmarks/network/large.py --peers 8 --piece 256 --layouts 10000x0.0625
python3 benchmarks/network/large.py --peers 8 --piece 1024 --layouts mixed:2000:1:4096
python3 benchmarks/network/large.py --peers 8 --piece 1024 --layouts 1024 --torrents 8
python3 benchmarks/network/large.py --peers 32 --piece 1024 --layouts 1024 --rate 4x10,12x1,16x0.25
python3 benchmarks/network/seed_restart.py seed --layouts 2048 --leechers 1 8 32
python3 benchmarks/network/seed_restart.py restart --layouts 4096
```

`seed_restart.py` keeps its files in `target/bench/data`. Neither driver may
share the machine with other work while it runs.

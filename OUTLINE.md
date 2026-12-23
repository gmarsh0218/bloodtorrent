# `bloodtorrent` — Architectural Outline & Implementation Blueprint

An engineering blueprint for building a modern, high-throughput BitTorrent engine in **Blood** (`anomalyco/blood`, targeting `v0.0.19+`).

---

## Goals Checklist

Tick an item only when it works and its tests pass. Phase details and exit gates are in [section 6](#6-toolchain-setup--phased-implementation-roadmap).

### Phase 0: Bootstrap
- [x] Blood `v0.0.19` and Clang installed in the `bloodtorrent` WSL2 distro
- [x] Throwaway project passes check, lint, test, build and run
- [x] `workspace.blood` and skeleton packages with strict `caps`
- [ ] CI runs check, lint and test (workflow written; not run on GitHub yet)
- [x] **Gate:** empty workspace passes `blood check && blood lint && blood test`

### Design fixes (before Phase 1)
- [x] Add missing caps: `.Process` for `tracker`, `.Stdio` for `storage`, both for `engine`
- [x] Keep `core`, `dht` and `utp` pure: pass in map keys, node IDs and time
- [x] Split `tracker` into a pure UDP state machine and an HTTP adapter 
- [x] Set the HTTP client policy: allow plain HTTP; private addresses only by opt-in
- [x] Define the crash-safe order: write piece, sync, then commit resume data
- [x] Define what happens when magnet metadata reveals a private torrent
- [x] Add a basic choker to Phase 1, since its gate requires seeding
- [x] Have `core.step` write actions to a reusable buffer
- [x] Use `bsqlite`'s `*_with_key` constructors for peer-supplied data
- [x] Prove one reactor, one worker and one channel run under simulation (they can't; the fallback in §4, Tier 3 is adopted and tested)

### Phase 1: Core v1 MVP
- [x] Bencode
- [x] `.torrent` parsing, infohash and path sanitizing
- [x] Peer Wire protocol
- [x] Piece picker and endgame
- [x] Multi-file disk I/O and SHA-1 verification
- [x] HTTP tracker
- [x] Network reactor
- [x] Minimal CLI (`apps/bt`)
- [x] **Gate:** 3-peer simulated swarm test passes
- [x] **Gate:** download and seed a real Linux ISO with `libtorrent` or `transmission`

### Phase 2: Modern Swarms
- [x] UDP trackers
- [x] Extension Protocol and magnet metadata
- [x] Mainline DHT (IPv4 only)
- [x] Peer Exchange (IPv4 only)
- [x] Fast Extension
- [x] Fast resume with `bsqlite`
- [x] **Gate:** download from only a magnet link, with no `.torrent` file or HTTP tracker

### Phase 3: Congestion & Performance
- [x] uTP with LEDBAT
- [x] Bandwidth limits
- [ ] ~~Linux `io_uring` fast path~~ — measured and not built; see [§3.6](#io_uring-sendfile-and-mmap-measured-not-built)
- [ ] ~~`mmap` / `sendfile` seeding~~ — the same
- [x] Choker tuning
- [x] Model checks and crash tests
- [x] **Gate:** zero-allocation budgets, line-rate loopback benchmarks and all model proofs pass (10 Gbit/s over plain TCP; encryption reaches 4 and uTP 2.4)

### Phase 4: Hardening & Compatibility
- [x] TLS 1.2+ HTTPS trackers (`tls_ffi`)
- [x] IPv6 (trackers, peers and listening; not DHT, uTP or PEX)
- [x] Local Service Discovery
- [x] UPnP / NAT-PMP (tested against simulated routers only)
- [x] WebSeeds
- [x] Protocol encryption
- [x] **Gate:** full interoperability matrix passes (`tools/interop.sh`)

### Phase 5: UI & BitTorrent v2
- [x] Terminal UI (`apps/bt-tui`)
- [ ] Desktop UI (optional; not started)
- [x] BitTorrent v2 and hybrid torrents
- [x] **Gate:** TUI manages multiple v1, hybrid and v2 torrents with pause/resume, priorities and bandwidth graphs

---

## 1. Design Goals & Architectural Thesis

### Protocol Scope
- **Universal Real-World Baseline (v1 / BEP 3 + modern extensions):**
  - **BEP 3** — Bencode, `.torrent` metainfo, SHA-1 piece/infohash verification, HTTP tracker, TCP Peer Wire protocol.
  - **BEP 23 & BEP 7** — Compact IPv4/IPv6 peer lists.
  - **BEP 12** — Multi-tracker `announce-list`.
  - **BEP 15** — UDP Tracker protocol.
  - **BEP 5** — Mainline DHT (Kademlia over UDP).
  - **BEP 10 & BEP 9** — Extension Protocol + `ut_metadata` (Magnet link resolution).
  - **BEP 11** — Peer Exchange (PEX).
  - **BEP 27** — Private torrents (strictly disables DHT, PEX, and LSD).
  - **BEP 6** — Fast Extension (`HaveAll`, `HaveNone`, `Suggest`, `RejectRequest`, `AllowedFast`).
  - **BEP 29** — uTP (Micro Transport Protocol / LEDBAT over UDP).
- **Planned Extension Seams:**
  - **BEP 14** (Local Service Discovery), **BEP 19** (WebSeeds), **MSE/PE** (768-bit DH + RC4 transport obfuscation), and **BEP 52** (BitTorrent v2 / hybrid torrents with SHA-256 Merkle trees).

### Core Architecture: Sans-I/O + Capability-Typed Effects + Deterministic Simulation
Blood's type and effect system (`needs`, `fails`, `provide`, package-level `caps`, linear handles, and `std.sim`) naturally drives a four-layer design:

1. **Pure Sans-I/O Protocol Core (`caps: []`)** — Every codec, parser, and protocol state machine (Bencode, Metainfo, Peer Wire, Piece Picker, Choker, DHT, uTP) takes bytes/events in and returns typed actions out. Zero sockets, zero disk, zero clocks, zero randomness, enforced at compile time by `caps: []`. Time, node IDs, hash keys, seeds and secrets are always passed in by `pkg/engine`.
2. **Single-Threaded (or Sharded) Network Reactor** — Drives hundreds of non-blocking TCP sockets and shared UDP sockets via `std.sys.Net` + `std.sys.Poll` + `std.sys.TimerHeap` (`Poll.wait_timers`), and byte pacing.
3. **Offloaded Disk & Hashing Worker Pool** — Runs positional file I/O (`std.sys.Fs.read_at`/`write_at`), SHA-1/SHA-256 piece verification, and `bsqlite` fast-resume persistence on `std.tasks.PoolTasks`, communicating with the reactor over bounded `std.sync.Channel` queues.
4. **Deterministic Simulation & Formal Verification First** — Because the runtime depends only on Blood services (`Net`, `Poll`, `Fs`, `Clock`, `Random`, `Tasks`), the goal is for the *entire* engine to run unmodified under `std.sim.SimNet` + `SimPoll` + `SimFs` + `SimClock` + `Tasks.Deterministic` for reproducible swarm fault injection, alongside `pkg/verify` property tests and finite-state model checks. The Phase 0 spike showed one exception: disk and tracker workers can't be simulated as forks, so simulation runs their queued jobs on the reactor (see §4, Tier 3).

```mermaid
flowchart LR
    subgraph Frontends["Frontends (apps/*)"]
        CLI["apps/bt (CLI/Daemon)"]
        TUI["apps/bt-tui (pkg/tui)"]
    end

    subgraph Engine["Runtime Reactor (pkg/engine)"]
        CMD["Command / Event Channels"]
        LOOP["Reactor Loop\n(std.sys.Poll + TimerHeap)"]
        RL["Bandwidth Pacer\n(per torrent)"]
        HTRK["pkg/tracker_http\n(HTTP adapter on PoolTasks)"]
        MUX["UDP Demux\n(Tracker / DHT / uTP)"]
    end

    subgraph Pure["Sans-I/O Core (caps: [])"]
        WIRE["pkg/wire\n(BEP 3/6/9/10/11)"]
        CORE["pkg/core\n(Swarm, Picker, Choker)"]
        DHT["pkg/dht\n(BEP 5 Kademlia)"]
        UTP["pkg/utp\n(BEP 29 LEDBAT)"]
        TRK["pkg/tracker\n(UDP FSM + HTTP codec)"]
    end

    subgraph Disk["Disk & State Pool (pkg/storage)"]
        POOL["PoolTasks Workers"]
        IO["Positional File I/O\n(Fs.read_at / write_at)"]
        HASH["SHA-1 / SHA-256\n(std.crypto)"]
        DB["Fast Resume DB\n(pkg/bsqlite)"]
    end

    CLI <--> CMD
    TUI <--> CMD
    CMD <--> LOOP
    LOOP <--> RL
    LOOP <--> WIRE
    LOOP <--> MUX
    WIRE <--> CORE
    MUX <--> DHT
    MUX <--> UTP
    MUX <--> TRK
    LOOP <--> HTRK
    HTRK <--> TRK
    DHT <--> CORE
    UTP <--> WIRE
    TRK <--> CORE
    CORE <--> POOL
    POOL <--> IO
    POOL <--> HASH
    POOL <--> DB
```

---

## 2. Workspace & Package Layout

Splitting the codebase into capability-bounded Blood workspace packages ensures untrusted-input parsers and protocol logic can **never** accidentally perform host I/O, and lets `blood check` / `blood test` incrementally re-verify only affected packages.

```text
bloodtorrent/
├── workspace.blood
├── package.lock
├── OUTLINE.md
├── pkg/
│   ├── bencode/          # caps: [] — Bencode parser, serializer, raw-span extractor
│   ├── metainfo/         # caps: [] — .torrent (BEP 3/12/27/52), magnet URIs (BEP 9)
│   ├── wire/             # caps: [] — Peer Wire codec (BEP 3/6/9/10/11)
│   ├── core/             # caps: [] — Swarm, PiecePicker, Choker, PeerSession FSM
│   ├── dht/              # caps: [] — Mainline DHT routing table & KRPC FSM (BEP 5)
│   ├── utp/              # caps: [] — uTP LEDBAT state machine & packet codec (BEP 29)
│   ├── tracker/          # caps: [] — UDP tracker FSM (BEP 15), HTTP announce URL/response codec
│   ├── tracker_http/     # caps: [.Net, .Clock, .Fs, .Process, .Random, .Scheduler] — pkg/http adapter
│   ├── storage/          # caps: [.Fs, .Clock, .Scheduler, .Stdio] — Multi-file I/O, hashing, bsqlite state
│   ├── engine/           # caps: [.Net, .Fs, .Clock, .Random, .Scheduler, .Process, .Stdio] — Reactor & public API
│   ├── hashtree/         # caps: [] — BitTorrent v2 Merkle trees and proofs (BEP 52)
│   ├── mse/              # caps: [] — Encrypted handshake and RC4 (MSE/PE)
│   ├── resume/           # Progress database (bsqlite)
│   ├── lan/, lan_net/    # Local discovery and port mapping: pure codecs, and their sockets
│   ├── webseed/, webfetch/ # Web seeds (BEP 19): pure range mapping, and the HTTP client
│   └── tls_ffi/          # allow_ffi: true — OpenSSL shim for HTTPS in TLS 1.2 and 1.3
└── apps/
    ├── bt/               # CLI downloader & headless daemon (@derive(std.cli.Command))
    └── bt-tui/           # Interactive terminal UI (pkg/tui)
```

### Root `workspace.blood`

```blood
Workspace {
    toolchain: "0.0.19"
    members: [
        "pkg/*",
        "apps/*",
    ]
    grants: [
        Grant { via: ["http", "schedule"], caps: [.Clock] }
        Grant { via: ["http", "tls"], caps: [.Fs] }
        Grant { via: ["http", "tls.io"], caps: [.Fs, .Net] }
        Grant { via: ["tui", "terminal"], caps: [.Env], allow_ffi: true }
    ]
}
```

### Example Pure Package Manifest (`pkg/core/package.blood`)

```blood
Package {
    name: "bt.core"
    caps: []
    test_caps: []
    deps: [
        Dep { name: "bt.bencode", source: .Path { path: "../bencode" } }
        Dep { name: "bt.metainfo", source: .Path { path: "../metainfo" } }
        Dep { name: "bt.wire", source: .Path { path: "../wire" } }
    ]
    test_deps: [
        Dep { name: "verify", source: .Blood }
    ]
}
```

### Example Adapter Manifests

A package's `caps`, and the `Dep.caps` of everything that depends on it, must cover what its own dependencies declare. `http` declares `.Process` and `bsqlite` declares `.Stdio`, so both propagate up to `engine` and the apps.

```blood
// pkg/tracker_http/package.blood
Package {
    name: "bt.tracker_http"
    caps: [.Net, .Clock, .Fs, .Process, .Random, .Scheduler]
    deps: [
        Dep { name: "bt.tracker", source: .Path { path: "../tracker" } }
        Dep { name: "http", source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
    ]
}
```

```blood
// pkg/storage/package.blood
Package {
    name: "bt.storage"
    caps: [.Fs, .Clock, .Scheduler, .Stdio]
    deps: [
        Dep { name: "bt.metainfo", source: .Path { path: "../metainfo" } }
        Dep { name: "bsqlite", source: .Blood, caps: [.Clock, .Fs, .Stdio] }
    ]
}
```

### Example Runtime Manifest (`pkg/engine/package.blood`)

```blood
Package {
    name: "bt.engine"
    caps: [.Net, .Fs, .Clock, .Random, .Scheduler, .Process, .Stdio]
    test_caps: [.Net, .Fs, .Clock, .Random, .Scheduler, .Process, .Stdio]
    deps: [
        Dep { name: "bt.core", source: .Path { path: "../core" } }
        Dep { name: "bt.dht", source: .Path { path: "../dht" } }
        Dep { name: "bt.utp", source: .Path { path: "../utp" } }
        Dep { name: "bt.tracker", source: .Path { path: "../tracker" } }
        Dep { name: "bt.tracker_http", source: .Path { path: "../tracker_http" }, caps: [.Net, .Clock, .Fs, .Process, .Random, .Scheduler] }
        Dep { name: "bt.storage", source: .Path { path: "../storage" }, caps: [.Fs, .Clock, .Scheduler, .Stdio] }
        Dep { name: "ratelimit", source: .Blood }
    ]
    test_deps: [
        Dep { name: "verify", source: .Blood }
    ]
}
```

---

## 3. Detailed Module Design

### 3.1 `pkg/bencode` (`caps: []`)

Bencode has only four value kinds: signed 64-bit integers (`i-42e`), raw byte strings (`4:spam` — **not** guaranteed UTF-8), lists (`l...e`), and lexicographically sorted byte-keyed dictionaries (`d...e`).

**Critical BitTorrent invariant:** The infohash of a `.torrent` file (and of BEP 9 `ut_metadata`) is the SHA-1/SHA-256 of the **exact raw bytes** of the `info` dictionary value as received — never a decode-then-re-encode round-trip (which would alter unknown keys or non-strict input).

- **Representation:** Arena/flat-node tape (`Vec<Node>`) with `(start: u64, end: u64)` byte spans into the original `[u8]` buffer, avoiding recursive heap allocations and making `info` raw-slice extraction $O(1)$.
- **Strictness & Hardening:**
  - Configurable `DecodeLimits { max_depth: u64, max_items: u64, strict_order: bool }`.
  - Reject leading zeros (`i03e`), negative zero (`i-0e`), integer overflow, trailing garbage, and excessive nesting depth (`DecodeError`, never a trap).
  - Support a relaxed mode for legacy real-world `.torrent` files with slightly unsorted dictionary keys while preserving canonical sorted output in the encoder.

```blood
namespace bt.bencode

@derive(Copy, Eq, Show)
pub struct Span { start: u64, end: u64 }

@derive(Copy, Eq, Show)
pub enum DecodeError {
    UnexpectedEof { at: u64 },
    InvalidToken { at: u64 },
    InvalidInt { at: u64 },
    UnsortedDictKey { at: u64 },
    DepthExceeded { at: u64 },
    LimitExceeded { at: u64 },
    TrailingBytes { at: u64 },
}

pub fn decode(src: [u8], limits: DecodeLimits) -> Doc fails { DecodeError }
pub fn encode_into(doc: Doc, mut out: std.bytes.Bytes)
```

---

### 3.2 `pkg/metainfo` (`caps: []`)

Parses `.torrent` files (BEP 3, 12, 27, plus BEP 52 seam) and Magnet URIs (BEP 9) into validated domain types.

- **Key Types:**
  - `InfoHashV1([u8; 20])` computed via `std.crypto.sha1(raw_info_bytes)`.
  - `InfoHashV2([u8; 32])` computed via `std.crypto.sha256(raw_info_bytes)` (BEP 52 seam; truncated first 20 bytes used for tracker/DHT compatibility routing).
  - `TorrentMeta`: `info_hash`, `name`, `piece_length`, `total_length`, `pieces: Vec<[u8; 20]>`, `files: Vec<FileEntry>`, `announce_tiers: Vec<Vec<str>>`, `is_private: bool`, `raw_info: Vec<u8>` (retained for serving BEP 9 `ut_metadata` requests).
  - `MagnetLink`: parsed via `std.url` + `std.enc` (supports both 40-char hex and 32-char base32 `xt=urn:btih:...`, plus `xt=urn:btmh:1220...`, `tr=`, `dn=`, `x.pe=`).
- **Security Validation (Mandatory at Parse Time):**
  - Reject `piece_length == 0`, overflow in `sum(file.length)`, or `pieces.len() != expected_piece_count * 20`.
  - Sanitize every path component in multi-file `info.files`: reject empty segments, `.`, `..`, NUL bytes, path separators (`/` and `\`), Windows drive prefixes (`C:`), and reserved device names (`CON`, `NUL`, etc.).

---

### 3.3 `pkg/wire` (`caps: []`)

Implements the TCP/uTP Peer Wire protocol (BEP 3) and standard wire extensions (BEP 6, 9, 10, 11).

- **Handshake (68 bytes):**
  - `19` + `"BitTorrent protocol"` + `reserved: [u8; 8]` + `info_hash: [u8; 20]` + `peer_id: [u8; 20]`.
  - Reserved bits: `reserved[5] & 0x10` (BEP 10 Extension Protocol), `reserved[7] & 0x01` (BEP 5 DHT), `reserved[7] & 0x04` (BEP 6 Fast Extension).
- **Zero-Copy Incremental Framing:**
  - Incoming TCP reads append into a per-peer `rx: std.bytes.Bytes`.
  - `try_decode_frame(rx: [u8], max_msg_len: u64) -> DecodeStatus`: reads big-endian 4-byte length prefix via `std.bytes.Reader`, returns `.NeedMore`, `.Complete { msg, consumed }`, or fails `WireError.FrameTooLarge` / `WireError.Malformed`.
  - After processing, the caller advances the buffer via `rx.consume(consumed)` (which is $O(1)$ when fully drained, avoiding repeated allocations).
  - Outgoing messages encode directly into `tx: std.bytes.Bytes` using `push_u32_be` / `put_u32_be` (or scatter-gather `Net.send_vectored2` for `Piece` messages: 13-byte header + block slice without copying the 16 KiB payload).
- **Messages Supported:**
  - Core BEP 3: `KeepAlive`, `Choke`, `Unchoke`, `Interested`, `NotInterested`, `Have(u32)`, `Bitfield(Vec<u8>)`, `Request(BlockReq)`, `Piece { index, begin, data }`, `Cancel(BlockReq)`.
  - BEP 5: `Port(u16)`.
  - BEP 6 Fast: `HaveAll`, `HaveNone`, `SuggestPiece(u32)`, `RejectRequest(BlockReq)`, `AllowedFast(u32)`.
  - BEP 10 Extended: `Extended { id: u8, payload }` covering handshake (`id == 0`), `ut_metadata` (BEP 9: `request` / `data` / `reject`), and `ut_pex` (BEP 11: `added`, `added.f`, `dropped`, `added6`, `dropped6`).

---

### 3.4 `pkg/core` (`caps: []`) — Sans-I/O Swarm Brain

All torrent scheduling logic lives here as a deterministic state machine driven by `step(now_ns: u64, ev: CoreEvent, mut out: Vec<CoreAction>)`. The reactor owns `out`, drains it after each step and reuses its capacity, so a warm step does not allocate for its action list.

#### Subcomponents
1. **`PiecePicker`:**
   - Maintains local `have` bitfield, per-piece `availability: Vec<u32>` across connected peers, and active `PartialPiece` map (keyed by piece index; tracks 16 KiB block states: `Missing`, `Requested { peers }`, `Received`).
   - **Selection policy:**
     - **Random-first** for the first 1–4 pieces (gets uploadable pieces quickly).
     - **Rarest-first** in steady state (bucketed by availability count for $O(1)$ amortized selection, breaking ties randomly via injected seed).
     - **Strict priority:** prefer finishing already-started partial pieces before opening new ones to keep RAM bounded and produce verified `Have` announcements rapidly.
     - **Endgame mode:** once all remaining missing blocks are already in-flight, allow duplicate requests to multiple unchoked peers; as soon as a block arrives, emit `SendCancel` to all other peers holding that request.
   - **Per-peer request pipelining:** adaptive queue depth (e.g., 16–250 blocks based on Bandwidth-Delay Product `rate * rtt / 16 KiB`, capped by peer's advertised `reqq` from BEP 10 handshake).

2. **`Choker`:**
   - Runs every **10 seconds** (`now_ns` ticks):
     - Ranks interested peers by rolling 20-second EWMA download rate (while leeching) or upload rate (while seeding).
     - Unchokes top $N$ upload slots (default 4–8, configurable).
   - **Optimistic unchoke** rotates every **30 seconds**, giving newly connected peers 3× higher selection weight to bootstrap tit-for-tat.
   - **Anti-snubbing:** if an unchoked peer sends no piece data for 60 seconds, mark snubbed and deprioritize until a block arrives.

3. **`PeerSession` FSM:**
   - Tracks `am_choking`, `am_interested`, `peer_choking`, `peer_interested`, remote bitfield, negotiated BEP 10 extension IDs (`ut_metadata`, `ut_pex`), in-flight outbound requests (with per-request timeout), and inbound request queue.
   - Handles **magnet metadata bootstrap** (BEP 9) before transitioning the torrent from `FetchingMetadata` to `Downloading` / `Seeding`.

4. **Hash-map Security:**
   - All maps keyed by peer addresses, peer IDs, or external infohashes use **`std.SecureMap`** (per Blood's `SECURITY.md`, plain `std.Map` uses a predictable hash and must not hold untrusted keys).
   - `SecureMap.new()` needs `std.sys.Random`, which `caps: []` forbids. Pure packages take a `std.crypto.SipKey` in their constructors and call `SecureMap.with_key(key)`. `pkg/engine` creates each key with `SipKey.random()`; tests pass a fixed key.

---

### 3.5 `pkg/storage` (`caps: [.Fs, .Clock, .Scheduler, .Stdio]`)

Maps logical `(piece_index, offset, len)` byte ranges onto one or many OS files safely and efficiently.

- **`FileLayout` & Span Resolution:**
  - Precomputes cumulative byte offsets for every file in the torrent.
  - Binary search maps `(piece * piece_length + offset, len)` into 1..K `FileSlice { file_idx, file_offset, buf_offset, len }` descriptors (handling pieces that straddle file boundaries).
- **Positional I/O & Sparse Allocation:**
  - Opens files with `std.sys.OpenHow.ReadWriteCreateNoFollow` (prevents symlink escape attacks) under a managed LRU descriptor cache (respecting OS open-file limits on torrents with thousands of files).
  - Uses **`std.sys.Fs.truncate(fd, file_len)`** for instant sparse preallocation (avoids slow zero-filling on modern filesystems; optional full preallocation flag).
  - Uses **`std.sys.Fs.read_at`** and **`std.sys.Fs.write_at`** (POSIX `pread`/`pwrite`, Win32 overlapped offset I/O) so multiple workers can read/write disjoint pieces without file-cursor races.
  - **Seeding:** Workers read adjacent requested blocks (up to 8) in one call. `mmap` and `sendfile` were considered and left out; see [§3.6](#io_uring-sendfile-and-mmap-measured-not-built).
- **Verification & Worker Pool:**
  - When the last 16 KiB block of a piece arrives (or on initial disk recheck), the reactor submits a `DiskJob.VerifyAndCommit` over a bounded `std.sync.Channel` to a `PoolTasks` worker pool.
  - Workers hash via streaming `std.crypto.Sha1` (or `Sha256` for v2) — never blocking the network event loop.
  - **Unverified blocks stay in memory** until their piece passes its hash check; only verified pieces are written. A global partial-piece budget (e.g., 256 MiB) bounds this: when it is full, open no new pieces and finish existing ones. Always allow one open piece, even if it alone exceeds the budget.
  - **Commit order (mandatory):**
    1. Verify the piece hash in memory.
    2. `Fs.write_at` every file slice of the piece.
    3. `Fs.sync` every file touched, plus `Fs.sync_dir_os` on the parent directory of any newly created file.
    4. Only then commit the piece's verified bit to `bsqlite`.
  - Batch steps 3 and 4 across pieces (e.g., every few seconds or N MiB, and on clean shutdown). A crash may lose recent bits, which only costs a recheck; it must never leave a bit set for data that is not durable.
  - `Have` may be announced after step 2, because it does not depend on surviving a crash. On any write or sync error, do not set the bit.
  - **Per-peer hash-failure attribution:** Track which peer(s) contributed blocks to each piece; if a piece fails SHA-1 verification, mark contributors with strikes and ban peers that repeatedly deliver corrupt data.
- **Fast-Resume & State Persistence (`pkg/bsqlite`):**
  - Store torrent metadata, verified piece bitfields, file completion flags, total uploaded/downloaded counters, and cached peer endpoints in a local SQLite database using Blood's pure-Blood `pkg/bsqlite` (WAL mode).
  - Remember to set `db.set_clock_wall_ns(std.sys.Clock.wall().ns)` before timestamped queries (`bsqlite` starts with a deterministic fixed clock by default).
  - Open with `Database.open_rw_with_key` (or another `*_with_key` constructor) and a random `SipKey` supplied by `pkg/engine`. The default constructors use an all-zero hash key, and the database holds peer-supplied data.

---

### 3.6 `pkg/engine` — Network Reactor, Concurrency & Rate Limiting

#### `io_uring`, `sendfile` and `mmap`: measured, not built
`tools/bench.sh` sends 1 GiB from one `bt` to another over loopback, both on a RAM disk (WSL2, 16 cores):

| Transport | Rate | Seeder CPU | Leecher CPU |
|---|---|---|---|
| TCP | 10 Gbit/s | 0.9 s/GiB | 1.3 s/GiB |
| TCP, encrypted | 4.2 Gbit/s | 2.1 s/GiB | 2.3 s/GiB |
| uTP | 2.4 Gbit/s | 3.9 s/GiB | 3.3 s/GiB |

- **`io_uring`** saves system calls on sockets, but before any tuning the seeder already made only 0.14 `sendto`, 0.15 `recvfrom` and 0.07 `epoll` calls per 16 KiB block. The cost was one `pread` and 1.4 `futex` calls per block for handing work to the disk threads, so adjacent blocks are now read together. `std.sys.Uring` cannot send datagrams to an address, so it does not help uTP, where calls per packet do dominate.
- **`sendfile` and `mmap`** would make the reactor wait for the disk whenever data is not cached, stalling every peer. They also cannot serve encrypted or uTP peers.
- **What limits each now:** SHA-1 in the leecher over TCP, RC4 when encrypted, and the kernel's work per datagram for uTP. Batching datagrams (`sendmmsg`, GSO) would help uTP most, once Blood's standard library offers it.

#### Why a Reactor Over `Poll` + `TimerHeap` (Not Thread-Per-Peer)
Blood's `std.tasks.PoolTasks` runs on OS threads, so spawning 500 tasks for 500 peers would waste threads and contention. Instead, `pkg/engine` follows the proven `libtorrent` / `pkg/http` reactor pattern:

- **One reactor loop (or sharded by torrent group)** owns:
  - `poller: std.sys.Poller` (`std.sys.Poll.open()`) — `epoll` on Linux, `kqueue` on macOS, `WSAPoll` on Windows, and `SimPoll` in tests.
  - `timers: std.sys.TimerHeap` — drives keep-alives (120s), request timeouts (15–30s), choke ticks (10s), optimistic unchoke (30s), tracker re-announces, DHT transaction timeouts, and uTP retransmit timers in one unified `std.sys.Poll.wait_timers(mut poller, mut timers, mut events, max_wait)` call.
  - **Cross-thread wakeup:** a `std.sys.Waker` from `Poller.waker` signaled whenever the Disk Pool or CLI/TUI pushes a message into the reactor's `std.sync.Channel`.
  - **Level-triggered readiness by default:** Important for cross-platform compatibility because Windows `WSAPoll` rejects `InterestFlag.Edge` with `ENOTSUP`.
- **Non-blocking TCP Lifecycle:**
  1. Outbound dial: `std.sys.Net.connect_start(addr)` → if `.InProgress(fd)`, register `Writable` with `Poll` + connect timeout in `TimerHeap` → on `Writable`, call `std.sys.Net.connect_finish(fd)`.
  2. Inbound accept: `std.sys.Net.accept_nonblocking(listener)`.
  3. Writes: `std.sys.Net.send_from(fd, tx, off)` (or `send_vectored2` for `Piece` header + body); register `Writable` interest only while `tx` is non-empty.
  4. Reads: `std.sys.Net.recv_upto(fd, mut rx, budget)` capped by the download rate limiter's admitted byte budget.
- **Bandwidth Throttling** (planned with `pkg/ratelimit`; built as a small token bucket, `Pace` in `pkg/engine/link.blood`, which the terminal UI divides among torrents by priority):
  - Global + per-torrent `ratelimit.Limiter` (exact 128-bit rational GCRA token bucket, zero heap allocations).
  - Weighted byte reservations (`check_n(now_ns, bytes)` / `reserve_n`) gate both `recv_upto` read budgets and `send_from` write slices, with `TimerHeap` re-arming sockets at `now_ns + retry_after_ns`.
- **Shared UDP Multiplexing:**
  - One IPv4 (and optional IPv6) UDP socket bound to the listen port handles:
    - **DHT (BEP 5):** payloads starting with `'d'` and ending with `'e'` (bencoded KRPC dicts).
    - **UDP Trackers (BEP 15):** matched by active 32-bit `transaction_id` at byte offset 4.
    - **uTP (BEP 29):** valid 20-byte uTP header (`version == 1`, type `0..=4`) matched by `(remote_addr, connection_id)`.

---

### 3.7 Trackers, DHT, uTP & Optional Modules

#### HTTP / HTTPS & UDP Trackers (`pkg/tracker` + `pkg/tracker_http`)
- **Split:** `pkg/tracker` (`caps: []`) holds the UDP state machine, HTTP announce URL building and response parsing. `pkg/tracker_http` is a thin adapter that performs the HTTP request. The UDP machine takes `now_ns` and random transaction IDs as inputs.
- **UDP Trackers (BEP 15):** Pure state machine over the reactor's UDP socket:
  1. `Connect` (magic `0x41727101980`, action `0`, random `tx_id`) → receives `connection_id` valid for 60s.
  2. `Announce` (action `1`, 98-byte packet) / `Scrape` (action `2`) with exponential retry `15 * 2^n` seconds (up to `n = 8`).
- **HTTP / HTTPS Trackers (BEP 3/23/7/12):**
  - `pkg/tracker_http` uses `pkg/http` (`http.Client`) running off-reactor on `PoolTasks` so DNS resolution (`std.sys.Dns`) and TLS handshakes never block peer traffic.
  - **Client policy:** `pkg/http` refuses cleartext HTTP and private addresses by default. Set `allow_http: true`, since many trackers are HTTP-only. Keep `allow_private_ips: false`, because tracker URLs come from untrusted torrents (SSRF); enable it only in tests or through an explicit user option for LAN trackers. Apply the same policy to every redirect.
  - **IPv4 only:** the `v0.0.19` client dials IPv4 only. BEP 7 peer lists still work, but reaching IPv6-only trackers needs upstream support or our own dialer (Phase 4).
  - **Important TLS 1.2 Strategy:** Blood's first-party `pkg/tls` is **TLS 1.3 only and unaudited**, whereas many real-world BitTorrent HTTPS trackers still serve **TLS 1.2**.
    - *Phase 1–2 (pure Blood, zero FFI):* Use `pkg/http` through `pkg/tracker_http` (works with all HTTP trackers, UDP trackers, DHT, and TLS 1.3 HTTPS trackers).
    - *Production / broad tracker compatibility:* Introduce an optional leaf package `pkg/tls_ffi` (`allow_ffi: true`, `extern service` + narrow C11 shim following `pkg/quic`'s pattern) binding OpenSSL / BoringSSL / Windows Schannel so TLS 1.2 + 1.3 are both supported and audited.

#### Mainline DHT (`pkg/dht`, BEP 5)
- 160-bit node ID (generated by `pkg/engine` and passed in, optionally BEP 42 IP-derived).
- Routing table of up to 160 `k=8` buckets organized by XOR distance; splits buckets containing our own node ID and tracks `Good` / `Questionable` (15m idle) / `Bad` nodes.
- KRPC RPCs: `ping`, `find_node`, `get_peers`, `announce_peer`.
- Parallel iterative lookup ($\alpha = 3$ in-flight queries) to resolve magnet/infohash peers without a tracker.
- Rotating write tokens (`SHA-1(secret || peer_ip)`, with secrets and transaction IDs supplied by `pkg/engine`, rotated every 5 minutes, accepting current or previous secret) to prevent spoofed `announce_peer` pollution.
- **BEP 27 enforcement:** if `torrent.is_private`, the engine never queries or announces that infohash on DHT.
- **Magnet links to private torrents:** the `private` flag is unknown until the metadata arrives, so a magnet may already have used DHT or PEX. As soon as verified metadata shows `private == 1`, and before requesting any piece:
  1. Cancel DHT lookups and announces for the infohash, and disable PEX and LSD.
  2. Disconnect and forget every peer not supplied by a tracker, including cached endpoints.
  3. Continue with tracker peers only.
  - The initial lookup cannot be undone. Document this, and offer a "trackers only" option for magnets that skips DHT and PEX from the start.

#### uTP (`pkg/utp`, BEP 29)
- Sans-I/O connection engine over the shared UDP socket, presenting the same byte-stream interface (`read` / `write` / `close`) to `PeerSession` as TCP.
- Implements 20-byte header + selective ACK (`SACK`) extension, microsecond timestamps (derived from the `now_ns` the engine passes in, `now_ns / 1000`), and **LEDBAT** delay-based congestion control (100 ms `CCONTROL_TARGET`, tracks `base_delay` over rolling 2-minute windows to yield politely to interactive traffic).
- Implements half-open SYN/STATE handshake, fast retransmit on 3 duplicate ACKs, MTU discovery (starting conservatively at 1200–1400 bytes), and clean `ST_FIN` / `ST_RESET` teardown.

#### Optional Extensions (Later Phases)
- **Local Service Discovery (BEP 14):** IPv4 multicast `239.192.152.143:6771` via `std.sys.Net.join_multicast_v4`.
- **UPnP / NAT-PMP:** UDP multicast SSDP discovery (`Net.join_multicast_v4`) + `pkg/http` + `pkg/xml` for automatic port forwarding.
- **Protocol Encryption (MSE/PE):** 768-bit Diffie-Hellman modular exponentiation using `std.BigInt` + `std.crypto.Sha1` + a small (~25-line) pure-Blood RC4 cipher.
- **BitTorrent v2 / Hybrid (BEP 52):** Extends `pkg/metainfo`, `pkg/wire` (`HashRequest` / `Hashes` / `HashReject`), and `pkg/storage` using `std.crypto.Sha256` and `pkg/merkle` for 16 KiB block-level Merkle verification and file-aligned pieces.

---

## 4. Verification, Testing & Simulation Strategy

This is where Blood gives `bloodtorrent` an unfair advantage over typical systems-language implementations.

### Tier 1 — Property-Based Testing & Fuzzing (`pkg/verify` + `blood test --fuzz`)
Every parser facing untrusted network data gets shrinking property tests and VM fuzz targets:
- **`pkg/bencode`:**
  - `decode(encode(v)) == v` for arbitrary generated trees.
  - Arbitrary byte mutations never trap — only return `.Ok` or a typed `DecodeError`.
- **`pkg/wire`:**
  - Differential framing: feed a serialized stream of messages in arbitrary chunk sizes (1 byte at a time, split across header/payload, coalesced batches) and assert identical decoded message sequences.
- **`pkg/metainfo` & `pkg/storage`:**
  - Path sanitizer rejects every traversal/absolute/NUL/reserved-name fuzz case.
  - Piece-to-file span mapping invariant: for any random list of file sizes and `piece_length`, every byte in `0..total_length` maps bijectively with zero gaps or overlaps.

### Tier 2 — Exhaustive Finite-State Model Checking (`pkg/verify` `Model<S, A>`)
Model critical protocol algorithms on small finite state spaces (e.g., 3 peers × 4 pieces × 2 blocks) and **prove** safety and liveness invariants (`verify.Proof.Proved`):

```blood
// Example invariant check for PiecePicker + Endgame in pkg/core
impl verify.Model<PickerState, PickerAction> for PickerModel {
    fn init(_m: Self, mut out: Vec<PickerState>) { ... }
    fn actions(m: Self, s: PickerState, mut out: Vec<PickerAction>) { ... }
    fn step(m: Self, s: PickerState, a: PickerAction) -> Option<PickerState> { ... }
    fn check(_m: Self, s: PickerState, mut broken: Vec<verify.FailureId>) {
        // 1. Never request a block belonging to an already-verified piece
        // 2. Outside endgame, a block is never assigned to >1 peer concurrently
        // 3. After receiving any valid block in endgame, all duplicate peers get Cancel
        // 4. Verified bitfield is strictly monotonic (never loses a verified piece)
    }
}
```

- Also model-check:
  - **Choker** (never exceeds `max_unchoked` slots; optimistic unchoke visits every interested peer).
  - **uTP FSM** (no stuck windows, clean close on packet loss/reordering, sequence wraparound).
  - **DHT routing table** (bucket invariants, no duplicate node IDs, eviction never drops `Good` nodes for unverified newcomers).

### Tier 3 — Deterministic Swarm Simulation (`std.sim.SimNet` + `SimPoll` + `SimFs` + `SimClock`)
**Prove this first (Phase 0 spike).** Two behaviours in `v0.0.19` could break the plan:
- `SimPoll.wait` advances virtual time itself, with no explicit yield to worker tasks seen in its source. A disk job could therefore appear to time out before its worker runs.
- Native `Tasks.Deterministic` runs each `fork` inline, so a long-lived worker loop blocked on an empty channel would hang. The BIR VM (`blood test --engine vm`) uses cooperative fibers instead.

The spike is one reactor, one worker and one bounded channel: submit a job, wake the poller on completion, and assert that it finishes before a longer timer fires. If it fails, put job execution behind a small service: pooled workers in production, and in simulation an explicit step that runs queued jobs before each poll wait.

**Result:** it failed under simulation. Native `Tasks.Deterministic` hangs on the worker loop, and the VM refuses `Poller.waker` as a host effect. The fallback is adopted: simulation runs queued jobs on the reactor before each poll wait, and production uses pooled workers. `pkg/engine/spike_tests.blood` covers both.

With that fallback, wire the **same `pkg/engine` reactor code** against Blood's in-memory deterministic layers:

```blood
test "3-peer swarm completes download under packet loss and resets" (seed: u64) {
    provide {
        std.tasks.Tasks.Deterministic,
        std.sim.SimTapeStore,
        std.sim.SimClockStore,
        std.sim.SimNetStore,
        std.sim.NetEnv,        // SimClock + SimNet + SimPoll (no DNS: add std.sys.Dns.Memory for hostnames)
        std.sim.SimRandom,
        std.sim.SimDisk,
        std.sys.SimFs,
    } {
        // 1 seeder + 2 leechers + 1 simulated tracker on loopback SimNet
        // Inject short TCP writes, transient EAGAIN, jitter, and mid-piece ECONNRESET
        // Assert all leechers reach 100% and match seeder bytes bit-for-bit
    }
}
```

- **Crash consistency tests:** Use `std.sim.CutSweep` with `SimFs` to simulate power loss at every disk barrier during piece writes + `bsqlite` fast-resume commits, asserting that every piece marked verified after recovery is present on disk and matches its hash.
- **Private magnet test:** fetch metadata from a DHT peer, reveal `private == 1`, and assert that no further DHT/PEX traffic occurs and that only tracker peers remain.
- Any failure produces a reproducible `bt1_` replay token (`blood test --replay <TOKEN>`).

### Tier 4 — Real-World Interoperability & Performance Budgets
- **Loopback live tests** against `transmission-daemon` / `libtorrent` (`qbittorrent-nox`):
  - Leech a multi-file torrent from `libtorrent` (verify SHA-1 bit-for-bit).
  - Seed a torrent to `libtorrent` (verify upload path + choking).
  - Resolve a magnet link via BEP 9 + BEP 10 from a live peer.
  - Bootstrap DHT against local simulated DHT nodes, then live public bootstrap nodes (`router.bittorrent.com:6881`, `dht.transmissionbt.com:6881`).
- **Performance & Allocation Gates:**
  - Use `@budget(max_heap_allocs: 0)` in test wrappers for hot framing/reactor poll paths and warm `core.step` calls with a reused `out` buffer.
  - Track throughput, CPU instructions, and live heap via `blood profile --alloc --heap-live --compare <TAG>`.

---

## 5. Security & Hardening Checklist

1. **Hash-Flooding Protection:** Use `std.SecureMap` (never `std.Map`) for all maps indexed by peer IP/port, peer ID, infohash, DHT node ID, or KRPC transaction ID, with random keys injected by the engine. Open `bsqlite` with a random key too.
2. **Untrusted Input Bounds:** Cap bencode depth (e.g., 64), max wire message length (e.g., `piece_length` / 128 KiB for blocks, 2 MiB for bitfields), BEP 9 metadata total size (e.g., 16 MiB), and per-peer RX/TX buffers (e.g., 256 KiB–2 MiB) before disconnecting misbehaving peers.
3. **Filesystem Isolation:** Strict path sanitization + `OpenHow.ReadWriteCreateNoFollow` to prevent `../` or symlink escapes outside the download root.
4. **Private Torrent Compliance (BEP 27):** Enforce at the engine layer (not just UI): `is_private == true` hard-disables DHT, PEX, and LSD for that torrent and strips non-tracker peer sources. For magnets, apply this the moment metadata reveals the flag (§3.7).
5. **Resource Exhaustion Limits:** Cap total connections, per-torrent peers, half-open TCP dials, open file descriptors (LRU cache), and in-flight disk queue memory (apply backpressure by pausing `Readable` interest on peer sockets when disk write queue is full).
6. **Cryptography / TLS Posture:** Keep `std.crypto.Sha1`/`Sha256` strictly for content integrity (where BitTorrent mandates them) and isolate any production HTTPS tracker TLS behind an audited FFI shim if targeting legacy TLS 1.2 or security-sensitive private trackers.
7. **Tracker SSRF:** Allow cleartext HTTP trackers but refuse private addresses by default, including after redirects.
8. **Durability:** Never record a piece as verified before its data is synced (§3.5).
9. **Toolchain Risk:** Blood is pre-alpha, and its `SECURITY.md` says the ownership checker still accepts some unsafe programs. Do not treat "it compiles" as proof of memory safety when parsing hostile input; keep fuzzing in CI.

---

## 6. Toolchain Setup & Phased Implementation Roadmap

### Developer Environment Note (Windows Host)
- Because Blood `v0.0.19` currently publishes prebuilt binaries for **Linux x86-64 / arm64 and macOS arm64** (and Windows native is experimental without a prebuilt release ZIP yet):
  - **Recommended daily dev loop:** Run Blood inside **WSL2 (Linux x86-64)** using the official prebuilt `install.sh` — gives instant setup, fast `blood test --engine vm` and native builds, and access to Linux `io_uring` (`std.sys.Uring`). Use a dedicated general-purpose distro (e.g., Ubuntu) rather than `docker-desktop` or one that belongs to another project.
  - **Native Windows target:** Cross-emit LLVM IR from WSL2 and bootstrap a native `x86_64-pc-windows-msvc` `blood.exe` following `docs/windows-bootstrap.md` (requires Clang 16+, `lld-link`, and MSVC Build Tools). Designing the reactor strictly level-triggered on `std.sys.Poll` guarantees portability to Windows `WSAPoll`.

### Delivery Phases

| Phase | Scope | Key Packages | Exit / Verification Gate |
|---|---|---|---|
| **Phase 0: Bootstrap** | Install Blood toolchain, create `workspace.blood` & skeleton packages with strict `caps`, verify CI (`blood check`, `blood lint`, `blood test`). Run the simulation spike (§4, Tier 3). | All `package.blood` files | Empty workspace builds & passes `blood check && blood lint && blood test`; simulation spike passes, or the job-execution fallback is adopted |
| **Phase 1a: One Peer** | Download one single-file torrent from one known local peer. No tracker, choker, endgame or database. | `bencode`, `metainfo`, `wire`, minimal `core`, `storage`, `engine`, `bt` | File matches bit-for-bit from a local `transmission`/`libtorrent` seeder, and the same transfer passes under simulation |
| **Phase 1b: Core v1 MVP** | Bencode, `.torrent` parser (BEP 3/12/27), SHA-1, Peer Wire (BEP 3), PiecePicker + Endgame, basic Choker (fixed upload slots + optimistic unchoke), positional multi-file disk I/O, HTTP tracker (BEP 3/23), `Poll`+`TimerHeap` reactor, minimal CLI (`apps/bt`). No fast-resume yet: recheck existing files on startup. | `bencode`, `metainfo`, `wire`, `core`, `storage`, `tracker`, `tracker_http`, `engine`, `bt` | Download & seed a real Linux ISO `.torrent` cleanly against `libtorrent`/`transmission` + pass `SimNet` 3-peer swarm test |
| **Phase 2: Modern Swarms** | UDP Trackers (BEP 15), Extension Protocol (BEP 10), Magnet + `ut_metadata` (BEP 9), Mainline DHT (BEP 5), PEX (BEP 11), Fast Extension (BEP 6), private-magnet handling, `bsqlite` fast-resume with sync-before-commit ordering and `CutSweep` crash tests. | `dht`, `wire`, `tracker`, `storage`, `engine` | Download a torrent starting *only* from a `magnet:?xt=urn:btih:...` URI with no `.torrent` file and no HTTP trackers; private-magnet and crash-consistency tests pass |
| **Phase 3: Congestion & Perf** | uTP (BEP 29 LEDBAT) over shared UDP, `ratelimit` bandwidth shaping, evaluation of `std.sys.Uring`, `mmap_ro_fd` and `sendfile` (left out, §3.6), Choker tuning, `verify` model checks. | `utp`, `core`, `storage`, `engine` | Zero-alloc hot-path budgets pass; sustained line-rate loopback benchmarks; all `verify.Model` proofs `.Proved` |
| **Phase 4: Hardening & Compat** | Optional `pkg/tls_ffi` (TLS 1.2+ audited HTTPS trackers), IPv6 (BEP 7, including an IPv6-capable tracker dialer), LSD (BEP 14), UPnP/NAT-PMP, WebSeeds (BEP 19), optional MSE/PE. | `tls_ffi`, `tracker`, `tracker_http`, `engine` | Interop matrix passes across public/private HTTP, HTTPS (TLS 1.2/1.3), UDP, IPv4/IPv6, and encrypted peers |
| **Phase 5: UI & BitTorrent v2** | Interactive TUI (`apps/bt-tui` via `pkg/tui`), optional native desktop UI (`pkg/ui`), BEP 52 BitTorrent v2 / hybrid torrent support (`pkg/merkle` + `Sha256`). | `bt-tui`, `metainfo`, `wire`, `storage` | Live TUI managing multiple concurrent v1/hybrid/v2 torrents with pause/resume, priorities, and bandwidth graphs |

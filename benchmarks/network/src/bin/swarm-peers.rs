//! A fast loopback swarm for large transfers: one thread per connection, and a payload that is
//! computed instead of stored, so neither the disk nor an event loop on this side limits the client.
//!
//! swarm-peers make LAYOUT PIECE_KIB OUT.torrent [NAME]
//! swarm-peers serve LAYOUT PIECE_KIB OUT.torrent PEERS SOURCES RATE_SPEC [REQQ]   (until stdin closes)
//! swarm-peers leech LAYOUT PIECE_KIB OUT.torrent TARGET PEERS [PIPELINE]
//! swarm-peers write LAYOUT DIR
//! swarm-peers verify LAYOUT DIR [NAME]
//! swarm-peers size LAYOUT
//!
//! LAYOUT lists file sizes in MiB, such as `4096` or `8x1024` or `700,3x0.5`,
//! or `mixed:COUNT:MIN_KIB:MAX_KIB` for deterministic log-uniform file sizes.
//! RATE_SPEC is a single MiB/s value for all peers (`0` for unlimited) or a
//! comma-separated `COUNTxRATE` list matching PEERS, such as `4x10,12x1,16x0.25`.

use std::collections::{HashMap, VecDeque};
use std::fs::{self, File};
use std::io::{self, IoSlice, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::os::fd::AsRawFd;
use std::os::unix::fs::FileExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, AtomicU8, Ordering::Relaxed};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, SystemTime};

const BLOCK: u64 = 16384;
const BASE: usize = 64 << 20;
/// A prime below `BASE - BLOCK`, so blocks take different windows of the base data.
const WINDOWS: u64 = 67092469;
const BATCH: usize = 32;

struct Payload {
    base: Vec<u8>,
    files: Vec<u64>,
    total: u64,
}

fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9e3779b97f4a7c15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
    z ^ (z >> 31)
}

impl Payload {
    fn new(layout: &str) -> Self {
        let mut state = 2026u64;
        let mut base = Vec::with_capacity(BASE);
        while base.len() < BASE {
            base.extend_from_slice(&splitmix64(&mut state).to_le_bytes());
        }
        let mut files = Vec::new();
        for part in layout.split(',') {
            if let Some(rest) = part.strip_prefix("mixed:") {
                let mut fields = rest.split(':');
                let count: usize = fields.next().expect("mixed count").parse().expect("mixed count");
                let min_bytes = fields.next().expect("mixed min KiB").parse::<u64>().expect("mixed min KiB") * 1024;
                let max_bytes = fields.next().expect("mixed max KiB").parse::<u64>().expect("mixed max KiB") * 1024;
                assert!(count >= 2 && min_bytes > 0 && max_bytes >= min_bytes, "bad mixed spec {part}");
                let mut rng = 0x51a7_2026_u64;
                let ratio = (max_bytes as f64) / (min_bytes as f64);
                files.push(min_bytes);
                files.push(max_bytes);
                for _ in 2..count {
                    let u = (splitmix64(&mut rng) >> 11) as f64 / ((1u64 << 53) as f64);
                    let bytes = ((min_bytes as f64) * ratio.powf(u)).round() as u64;
                    files.push(bytes.clamp(min_bytes, max_bytes));
                }
            } else {
                let (count, size) = part.split_once('x').unwrap_or(("1", part));
                let bytes = (size.parse::<f64>().expect("file size") * 1048576.0).round() as u64;
                files.extend(std::iter::repeat_n(bytes, count.parse().expect("file count")));
            }
        }
        let total = files.iter().sum();
        Payload { base, files, total }
    }

    /// The payload from `at` until the end of its block, or `len` if that is less.
    fn part(&self, at: u64, len: u64) -> &[u8] {
        let from = (at / BLOCK * 48271 % WINDOWS + at % BLOCK) as usize;
        &self.base[from..from + len.min(BLOCK - at % BLOCK) as usize]
    }

    fn gather(&self, mut at: u64, mut len: u64, out: &mut Vec<u8>) {
        while len > 0 {
            let part = self.part(at, len);
            out.extend_from_slice(part);
            at += part.len() as u64;
            len -= part.len() as u64;
        }
    }
}

fn sha1(data: &[u8]) -> Vec<u8> {
    crypto_hash::digest(crypto_hash::Algorithm::SHA1, data)
}

fn parallel<T: Send>(count: u64, work: impl Fn(u64) -> T + Sync) -> Vec<T> {
    let threads = thread::available_parallelism().unwrap().get() as u64;
    let work = &work;
    let mut out: Vec<(u64, T)> = thread::scope(|s| {
        let handles: Vec<_> = (0..threads)
            .map(|t| s.spawn(move || (t..count).step_by(threads as usize).map(|i| (i, work(i))).collect::<Vec<_>>()))
            .collect();
        handles.into_iter().flat_map(|h| h.join().unwrap()).collect()
    });
    out.sort_by_key(|(i, _)| *i);
    out.into_iter().map(|(_, v)| v).collect()
}

fn make(payload: &Payload, piece: u64, out: &Path, name: &str) {
    let hashes = parallel(payload.total.div_ceil(piece), |i| {
        let mut data = Vec::with_capacity(piece as usize);
        payload.gather(i * piece, piece.min(payload.total - i * piece), &mut data);
        sha1(&data)
    })
    .concat();
    let mut info = b"d".to_vec();
    if let [length] = payload.files[..] {
        info.extend(format!("6:lengthi{length}e4:name{}:{name}", name.len()).bytes());
    } else {
        info.extend(b"5:filesl");
        for (i, length) in payload.files.iter().enumerate() {
            let fname = format!("f{i:04}.bin");
            info.extend(format!("d6:lengthi{length}e4:pathl{}:{fname}ee", fname.len()).bytes());
        }
        info.extend(format!("e4:name{}:{name}", name.len()).bytes());
    }
    info.extend(format!("12:piece lengthi{piece}e6:pieces{}:", hashes.len()).bytes());
    info.extend(hashes);
    info.extend(b"7:privatei1ee");
    fs::write(out, [&b"d4:info"[..], &info, b"e"].concat()).unwrap();
    // The caller needs the info hash to serve it again without hashing the payload.
    fs::write(out.with_extension("hash"), sha1(&info)).unwrap();
}

struct Peer {
    payload: Arc<Payload>,
    seen: Arc<Vec<AtomicU8>>,
    piece: u64,
    index: u64,
    peers: u64,
    sources: u64,
    rate: f64,
    reqq: Option<u32>,
    digest: Vec<u8>,
    sent: AtomicU64,
    repeat: AtomicU64,
    /// Microseconds since 1970 of the first request and the last block.
    first: AtomicU64,
    last: AtomicU64,
}

fn now_us() -> u64 {
    SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).unwrap().as_micros() as u64
}

impl Peer {
    fn owns(&self, piece: u64) -> bool {
        (self.index + self.peers - piece % self.peers) % self.peers < self.sources
    }

    fn serve(&self, mut stream: TcpStream) -> io::Result<()> {
        stream.set_nodelay(true)?;
        let mut hello = [0u8; 68];
        stream.read_exact(&mut hello)?;
        if hello[28..48] != self.digest[..] {
            return Err(io::Error::other("bad handshake"));
        }
        let count = self.payload.total.div_ceil(self.piece);
        let mut bits = vec![0u8; count.div_ceil(8) as usize];
        for i in (0..count).filter(|i| self.owns(*i)) {
            bits[(i / 8) as usize] |= 128 >> (i % 8);
        }
        let mut out = b"\x13BitTorrent protocol\0\0\0\0\0\0\0\0".to_vec();
        // BEP 10 uses bit 20 from the end of the reserved bytes. Keep the old handshake by default.
        if self.reqq.is_some() {
            out[25] |= 0x10;
        }
        out.extend(&self.digest);
        out.extend(format!("-BN0001-{:012}", self.index).bytes());
        out.extend((bits.len() as u32 + 1).to_be_bytes());
        out.push(5);
        out.extend(bits);
        if let Some(reqq) = self.reqq.filter(|_| hello[25] & 0x10 != 0) {
            // Extended message, handshake id zero, no extension messages of our own.
            let payload = format!("d1:mde4:reqqi{reqq}ee");
            out.extend((payload.len() as u32 + 2).to_be_bytes());
            out.extend([20, 0]);
            out.extend(payload.bytes());
        }
        out.extend([0, 0, 0, 1, 1]);
        stream.write_all(&out)?;

        let mut wanted: VecDeque<[u32; 3]> = VecDeque::new();
        let mut rx: Vec<u8> = Vec::new();
        let mut chunk = vec![0u8; 65536];
        let mut due = Instant::now();
        loop {
            // Waits for requests only when there is nothing to send.
            let flags = if wanted.is_empty() { 0 } else { libc::MSG_DONTWAIT };
            let got = unsafe { libc::recv(stream.as_raw_fd(), chunk.as_mut_ptr().cast(), chunk.len(), flags) };
            if got == 0 {
                return Ok(());
            }
            if got < 0 {
                let e = io::Error::last_os_error();
                if e.kind() != io::ErrorKind::WouldBlock {
                    return Err(e);
                }
            } else {
                rx.extend(&chunk[..got as usize]);
                let mut at = 0;
                while rx.len() - at >= 4 {
                    let len = u32::from_be_bytes(rx[at..at + 4].try_into().unwrap()) as usize;
                    if len > 1 << 20 {
                        return Err(io::Error::other("oversized message"));
                    }
                    if rx.len() - at < 4 + len {
                        break;
                    }
                    let msg = &rx[at + 4..at + 4 + len];
                    if len == 13 && (msg[0] == 6 || msg[0] == 8) {
                        let req = [1, 5, 9].map(|i| u32::from_be_bytes(msg[i..i + 4].try_into().unwrap()));
                        if msg[0] == 8 {
                            wanted.retain(|r| *r != req);
                        } else {
                            let [piece, begin, size] = req.map(u64::from);
                            let end = piece * self.piece + begin + size;
                            if !self.owns(piece) || begin + size > self.piece || end > self.payload.total || size > BLOCK {
                                return Err(io::Error::other("invalid request"));
                            }
                            self.first.compare_exchange(0, now_us(), Relaxed, Relaxed).ok();
                            wanted.push_back(req);
                        }
                    }
                    at += 4 + len;
                }
                rx.drain(..at);
            }
            let batch: Vec<_> = wanted.drain(..wanted.len().min(if self.rate > 0.0 { 1 } else { BATCH })).collect();
            if batch.is_empty() {
                continue;
            }
            let heads: Vec<[u8; 13]> = batch
                .iter()
                .map(|r| {
                    let mut h = [7u8; 13];
                    h[..4].copy_from_slice(&(9 + r[2]).to_be_bytes());
                    h[5..9].copy_from_slice(&r[0].to_be_bytes());
                    h[9..].copy_from_slice(&r[1].to_be_bytes());
                    h
                })
                .collect();
            let mut parts = Vec::with_capacity(batch.len() * 3);
            let mut bytes = 0;
            for (r, h) in batch.iter().zip(&heads) {
                parts.push(IoSlice::new(h));
                let (mut at, mut len) = (r[0] as u64 * self.piece + r[1] as u64, r[2] as u64);
                bytes += len;
                while len > 0 {
                    let part = self.payload.part(at, len);
                    parts.push(IoSlice::new(part));
                    at += part.len() as u64;
                    len -= part.len() as u64;
                }
            }
            if self.rate > 0.0 {
                let interval = Duration::from_secs_f64(bytes as f64 / self.rate);
                let now = Instant::now();
                due = if now > due + interval { now + interval } else { due + interval };
                thread::sleep(due.saturating_duration_since(now));
            }
            let mut left = &mut parts[..];
            while !left.is_empty() {
                match stream.write_vectored(left)? {
                    0 => return Ok(()),
                    n => IoSlice::advance_slices(&mut left, n),
                }
            }
            for r in &batch {
                let block = r[0] as u64 * self.piece.div_ceil(BLOCK) + r[1] as u64 / BLOCK;
                if self.seen[block as usize].swap(1, Relaxed) == 1 {
                    self.repeat.fetch_add(r[2] as u64, Relaxed);
                }
            }
            self.sent.fetch_add(bytes, Relaxed);
            self.last.store(now_us(), Relaxed);
        }
    }
}

fn parse_rates(spec: &str, peers: u64) -> Vec<f64> {
    if !spec.contains(',') && !spec.contains('x') {
        let rate: f64 = spec.parse().expect("rate");
        return vec![rate; peers as usize];
    }
    let mut rates = Vec::new();
    for part in spec.split(',') {
        let (count, rate) = part.split_once('x').unwrap_or(("1", part));
        let rate: f64 = rate.parse().expect("rate");
        let count: usize = count.parse().expect("rate count");
        rates.extend(std::iter::repeat_n(rate, count));
    }
    assert_eq!(rates.len(), peers as usize, "rate spec {spec} has {} entries, expected {peers}", rates.len());
    rates
}

fn serve(payload: Payload, piece: u64, torrent: &Path, peers: u64, sources: u64, rate_spec: &str, reqq: Option<u32>) {
    let payload = Arc::new(payload);
    let digest = fs::read(torrent.with_extension("hash")).unwrap();
    let seen: Arc<Vec<AtomicU8>> = Arc::new((0..payload.total.div_ceil(piece) * piece.div_ceil(BLOCK)).map(|_| AtomicU8::new(0)).collect());
    let rates = parse_rates(rate_spec, peers);
    let mut all = Vec::new();
    let mut names = Vec::new();
    for index in 0..peers {
        let peer = Arc::new(Peer {
            payload: payload.clone(),
            seen: seen.clone(),
            piece,
            index,
            peers,
            sources: sources.min(peers),
            rate: rates[index as usize] * 1048576.0,
            reqq,
            digest: digest.clone(),
            sent: AtomicU64::new(0),
            repeat: AtomicU64::new(0),
            first: AtomicU64::new(0),
            last: AtomicU64::new(0),
        });
        let listener = TcpListener::bind(format!("127.0.0.{}:0", index + 1)).unwrap();
        names.push(listener.local_addr().unwrap().to_string());
        all.push(peer.clone());
        thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let peer = peer.clone();
                thread::spawn(move || {
                    if let Err(e) = peer.serve(stream) {
                        if e.kind() == io::ErrorKind::Other {
                            eprintln!("peer {}: {e}", peer.index);
                        }
                    }
                });
            }
        });
    }
    println!("{}", names.join(" "));
    io::stdin().read_to_end(&mut Vec::new()).unwrap();
    let sum = |f: fn(&Peer) -> &AtomicU64| all.iter().map(|p| f(p).load(Relaxed)).sum::<u64>();
    let first = all.iter().map(|p| p.first.load(Relaxed)).filter(|t| *t > 0).min().unwrap_or(0);
    let last = all.iter().map(|p| p.last.load(Relaxed)).max().unwrap_or(0);
    let used = all.iter().filter(|p| p.sent.load(Relaxed) > 0).count();
    println!("{} {} {first} {last} {used}", sum(|p| &p.sent), sum(|p| &p.repeat));
}

fn collect_files(dir: &Path, out: &mut HashMap<String, PathBuf>) {
    for entry in fs::read_dir(dir).unwrap().flatten() {
        let path = entry.path();
        if path.is_dir() {
            collect_files(&path, out);
        } else if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
            out.insert(name.to_owned(), path);
        }
    }
}

fn verify(payload: &Payload, dir: &Path, torrent_name: &str) {
    const STEP: u64 = 4 << 20;
    let mut files_by_name = HashMap::new();
    collect_files(dir, &mut files_by_name);
    if let [length] = payload.files[..] {
        let path = files_by_name.get(torrent_name).unwrap_or_else(|| panic!("{torrent_name} is missing"));
        let file = File::open(path).unwrap();
        assert_eq!(file.metadata().unwrap().len(), length, "{torrent_name} has the wrong length");
        let bad = parallel(length.div_ceil(STEP), |k| {
            let len = STEP.min(length - k * STEP);
            let (mut want, mut got) = (Vec::with_capacity(len as usize), vec![0; len as usize]);
            payload.gather(k * STEP, len, &mut want);
            file.read_exact_at(&mut got, k * STEP).unwrap();
            want != got
        });
        assert!(!bad.contains(&true), "{torrent_name} has the wrong contents");
        return;
    }
    let mut offsets = Vec::with_capacity(payload.files.len());
    let mut start = 0;
    for length in &payload.files {
        offsets.push(start);
        start += *length;
    }
    let bad = parallel(payload.files.len() as u64, |idx| {
        let i = idx as usize;
        let length = payload.files[i];
        let start = offsets[i];
        let name = format!("f{i:04}.bin");
        let path = files_by_name.get(&name).unwrap_or_else(|| panic!("{name} is missing"));
        let file = File::open(path).unwrap();
        assert_eq!(file.metadata().unwrap().len(), length, "{name} has the wrong length");
        let mut pos = 0;
        let mut want = Vec::new();
        let mut got = Vec::new();
        while pos < length {
            let len = STEP.min(length - pos) as usize;
            want.clear();
            payload.gather(start + pos, len as u64, &mut want);
            got.resize(len, 0);
            file.read_exact_at(&mut got, pos).unwrap();
            if want != got {
                return Some(name);
            }
            pos += len as u64;
        }
        None
    });
    if let Some(Some(name)) = bad.into_iter().find(|r| r.is_some()) {
        panic!("{name} has the wrong contents");
    }
}

fn write_files(payload: &Payload, dir: &Path) {
    const STEP: u64 = 4 << 20;
    let base = if payload.files.len() == 1 { dir.to_path_buf() } else { dir.join("bench") };
    fs::create_dir_all(&base).unwrap();
    let mut start = 0;
    for (i, length) in payload.files.iter().enumerate() {
        let name = if payload.files.len() == 1 { "bench".into() } else { format!("f{i:04}.bin") };
        let path = base.join(&name);
        let file = fs::OpenOptions::new().create(true).write(true).truncate(true).open(&path).unwrap();
        file.set_len(*length).unwrap();
        parallel(length.div_ceil(STEP), |k| {
            let len = STEP.min(length - k * STEP);
            let mut data = Vec::with_capacity(len as usize);
            payload.gather(start + k * STEP, len, &mut data);
            file.write_all_at(&data, k * STEP).unwrap();
        });
        file.sync_all().unwrap();
        start += length;
    }
}

struct LeecherStats {
    recv: u64,
    dup: u64,
    first: u64,
    last: u64,
    chokes: u64,
}

fn leech_one(
    payload: &Payload,
    piece: u64,
    digest: &[u8],
    blocks: &[[u32; 3]],
    piece_start: &[usize],
    target: &str,
    index: u64,
    peers: u64,
    pipeline: usize,
    origin: Instant,
) -> io::Result<LeecherStats> {
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut stream = loop {
        match TcpStream::connect(target) {
            Ok(s) => break s,
            Err(e) if e.kind() == io::ErrorKind::ConnectionRefused && Instant::now() < deadline => {
                thread::sleep(Duration::from_millis(10));
            }
            Err(e) => return Err(e),
        }
    };
    stream.set_nodelay(true)?;
    stream.set_read_timeout(Some(Duration::from_secs(30)))?;

    let mut out = b"\x13BitTorrent protocol\0\0\0\0\0\0\0\0".to_vec();
    out.extend_from_slice(digest);
    out.extend(format!("-BN0001-{index:012}").bytes());
    out.extend([0, 0, 0, 1, 2]); // Interested
    stream.write_all(&out)?;

    let mut hello = [0u8; 68];
    stream.read_exact(&mut hello)?;
    if &hello[28..48] != digest {
        return Err(io::Error::other("bad handshake"));
    }

    let num_pieces = payload.total.div_ceil(piece) as usize;
    let start_piece = (index * num_pieces as u64 / peers) as usize;
    let mut todo = VecDeque::with_capacity(blocks.len());
    for step in 0..num_pieces {
        let p = (start_piece + step) % num_pieces;
        let from = piece_start[p];
        let to = piece_start[p + 1];
        for id in from..to {
            todo.push_back(id);
        }
    }

    let mut state = vec![0u8; blocks.len()]; // 0 = todo, 1 = inflight, 2 = done
    let mut remaining = blocks.len();
    let mut inflight_order: Vec<usize> = Vec::with_capacity(pipeline * 2);
    let mut in_flight: usize = 0;
    let mut choked = true;
    let mut recv_bytes: u64 = 0;
    let mut dup_bytes: u64 = 0;
    let mut first: u64 = 0;
    let mut chokes: u64 = 0;

    let mut rx: Vec<u8> = Vec::with_capacity(512 * 1024);
    let mut chunk = vec![0u8; 256 * 1024];
    let mut tx_buf: Vec<u8> = Vec::with_capacity(pipeline * 17);

    while remaining > 0 {
        if !choked && in_flight < pipeline {
            while in_flight < pipeline {
                let Some(id) = todo.pop_front() else { break };
                if state[id] != 0 {
                    continue;
                }
                state[id] = 1;
                inflight_order.push(id);
                in_flight += 1;
                let [p, begin, len] = blocks[id];
                tx_buf.extend_from_slice(&13u32.to_be_bytes());
                tx_buf.push(6);
                tx_buf.extend_from_slice(&p.to_be_bytes());
                tx_buf.extend_from_slice(&begin.to_be_bytes());
                tx_buf.extend_from_slice(&len.to_be_bytes());
            }
            if !tx_buf.is_empty() {
                if first == 0 {
                    first = origin.elapsed().as_micros().max(1) as u64;
                }
                stream.write_all(&tx_buf)?;
                tx_buf.clear();
                if inflight_order.len() > pipeline * 4 {
                    inflight_order.retain(|&id| state[id] == 1);
                }
            }
        }

        let got = match stream.read(&mut chunk) {
            Ok(0) => {
                return Err(io::Error::other(format!(
                    "leecher {index}: unexpected EOF with {remaining} blocks remaining"
                )));
            }
            Ok(n) => n,
            Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => {
                // Keep choked connections alive past idle timeouts.
                stream.write_all(&[0, 0, 0, 0])?;
                continue;
            }
            Err(e) => return Err(e),
        };
        rx.extend_from_slice(&chunk[..got]);
        let mut at = 0;
        while rx.len() - at >= 4 {
            let len = u32::from_be_bytes(rx[at..at + 4].try_into().unwrap()) as usize;
            if len > 1 << 20 {
                return Err(io::Error::other(format!("leecher {index}: oversized message {len}")));
            }
            if rx.len() - at < 4 + len {
                break;
            }
            let msg = &rx[at + 4..at + 4 + len];
            if len > 0 {
                match msg[0] {
                    0 => {
                        // Choke
                        choked = true;
                        chokes += 1;
                        for &id in inflight_order.iter().rev() {
                            if state[id] == 1 {
                                state[id] = 0;
                                todo.push_front(id);
                            }
                        }
                        inflight_order.clear();
                        in_flight = 0;
                    }
                    1 => {
                        // Unchoke
                        choked = false;
                    }
                    7 => {
                        // Piece
                        if len < 9 {
                            return Err(io::Error::other("short piece message"));
                        }
                        let p = u32::from_be_bytes(msg[1..5].try_into().unwrap()) as usize;
                        let begin = u32::from_be_bytes(msg[5..9].try_into().unwrap());
                        let data = &msg[9..];
                        if p >= num_pieces || (begin as u64) % BLOCK != 0 {
                            return Err(io::Error::other(format!("unexpected block piece={p} begin={begin}")));
                        }
                        let id = piece_start[p] + (begin as u64 / BLOCK) as usize;
                        if id >= piece_start[p + 1] || blocks[id] != [p as u32, begin, data.len() as u32] {
                            return Err(io::Error::other(format!(
                                "bad block geometry piece={p} begin={begin} len={}",
                                data.len()
                            )));
                        }
                        let mut pos = p as u64 * piece + begin as u64;
                        let mut off = 0usize;
                        while off < data.len() {
                            let want = payload.part(pos, (data.len() - off) as u64);
                            if &data[off..off + want.len()] != want {
                                return Err(io::Error::other(format!("corrupt block piece={p} begin={begin}")));
                            }
                            pos += want.len() as u64;
                            off += want.len();
                        }
                        recv_bytes += data.len() as u64;
                        match state[id] {
                            0 => {
                                state[id] = 2;
                                remaining -= 1;
                            }
                            1 => {
                                state[id] = 2;
                                remaining -= 1;
                                in_flight -= 1;
                            }
                            _ => {
                                dup_bytes += data.len() as u64;
                            }
                        }
                    }
                    16 if len == 13 => {
                        // Reject (BEP 6)
                        let p = u32::from_be_bytes(msg[1..5].try_into().unwrap()) as usize;
                        let begin = u32::from_be_bytes(msg[5..9].try_into().unwrap());
                        if p < num_pieces && (begin as u64) % BLOCK == 0 {
                            let id = piece_start[p] + (begin as u64 / BLOCK) as usize;
                            if id < piece_start[p + 1] && state[id] == 1 {
                                state[id] = 0;
                                in_flight -= 1;
                                todo.push_front(id);
                            }
                        }
                    }
                    _ => {}
                }
            }
            at += 4 + len;
        }
        rx.drain(..at);
    }

    let last = origin.elapsed().as_micros().max(1) as u64;
    let _ = stream.write_all(&[0, 0, 0, 1, 3]); // NotInterested
    Ok(LeecherStats { recv: recv_bytes, dup: dup_bytes, first, last, chokes })
}

fn leech(payload: Payload, piece: u64, torrent: &Path, target: &str, peers: u64, pipeline: usize) {
    let payload = Arc::new(payload);
    let digest = Arc::new(fs::read(torrent.with_extension("hash")).unwrap());
    let num_pieces = payload.total.div_ceil(piece);
    let mut blocks = Vec::with_capacity(payload.total.div_ceil(BLOCK) as usize);
    let mut piece_start = Vec::with_capacity(num_pieces as usize + 1);
    for p in 0..num_pieces {
        piece_start.push(blocks.len());
        let plen = piece.min(payload.total - p * piece);
        let mut begin = 0;
        while begin < plen {
            let len = BLOCK.min(plen - begin);
            blocks.push([p as u32, begin as u32, len as u32]);
            begin += len;
        }
    }
    piece_start.push(blocks.len());
    let blocks = Arc::new(blocks);
    let piece_start = Arc::new(piece_start);
    let origin = Instant::now();

    let handles: Vec<_> = (0..peers)
        .map(|index| {
            let payload = payload.clone();
            let digest = digest.clone();
            let blocks = blocks.clone();
            let piece_start = piece_start.clone();
            let target = target.to_string();
            thread::spawn(move || {
                leech_one(&payload, piece, &digest, &blocks, &piece_start, &target, index, peers, pipeline, origin)
            })
        })
        .collect();

    let mut total_recv = 0u64;
    let mut total_dup = 0u64;
    let mut first = u64::MAX;
    let mut last = 0u64;
    let mut total_chokes = 0u64;
    let mut failed = false;
    for (i, h) in handles.into_iter().enumerate() {
        match h.join().unwrap() {
            Ok(st) => {
                total_recv += st.recv;
                total_dup += st.dup;
                if st.first > 0 {
                    first = first.min(st.first);
                }
                last = last.max(st.last);
                total_chokes += st.chokes;
            }
            Err(e) => {
                eprintln!("leecher {i}: {e}");
                failed = true;
            }
        }
    }
    if failed {
        std::process::exit(1);
    }
    if first == u64::MAX {
        first = 0;
    }
    println!("{total_recv} {total_dup} {first} {last} {total_chokes} {peers}");
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let payload = Payload::new(&args[1]);
    let piece = |i: usize| args[i].parse::<u64>().unwrap() * 1024;
    match args[0].as_str() {
        "size" => println!("{}", payload.total),
        "make" => make(&payload, piece(2), Path::new(&args[3]), args.get(4).map_or("bench", String::as_str)),
        "serve" => {
            let number = |i: usize| args[i].parse().unwrap();
            let reqq = args.get(7).map(|n| n.parse().expect("reqq must be a u32"));
            serve(payload, piece(2), Path::new(&args[3]), number(4), number(5), &args[6], reqq)
        }
        "leech" => {
            let pipeline = args.get(6).map(|s| s.parse().unwrap()).unwrap_or(128);
            leech(payload, piece(2), Path::new(&args[3]), &args[4], args[5].parse().unwrap(), pipeline)
        }
        "write" => write_files(&payload, Path::new(&args[2])),
        "verify" => verify(&payload, Path::new(&args[2]), args.get(3).map_or("bench", String::as_str)),
        other => panic!("unknown command {other}"),
    }
}

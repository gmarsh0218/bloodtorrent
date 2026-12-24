//! A fast loopback swarm for large transfers: one thread per connection, and a payload that is
//! computed instead of stored, so neither the disk nor an event loop on this side limits the client.
//!
//! swarm-peers make LAYOUT PIECE_KIB OUT.torrent
//! swarm-peers serve LAYOUT PIECE_KIB OUT.torrent PEERS SOURCES RATE_MIB [REQQ]   (until stdin closes)
//! swarm-peers verify LAYOUT DIR
//!
//! LAYOUT lists file sizes in MiB, such as `4096` or `8x1024` or `700,3x0.5`.

use std::collections::VecDeque;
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

impl Payload {
    fn new(layout: &str) -> Self {
        let mut state = 2026u64;
        let mut base = Vec::with_capacity(BASE);
        while base.len() < BASE {
            // SplitMix64
            state = state.wrapping_add(0x9e3779b97f4a7c15);
            let mut z = state;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
            base.extend_from_slice(&(z ^ (z >> 31)).to_le_bytes());
        }
        let mut files = Vec::new();
        for part in layout.split(',') {
            let (count, size) = part.split_once('x').unwrap_or(("1", part));
            let bytes = (size.parse::<f64>().expect("file size") * 1048576.0) as u64;
            files.extend(std::iter::repeat_n(bytes, count.parse().expect("file count")));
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

fn make(payload: &Payload, piece: u64, out: &Path) {
    let hashes = parallel(payload.total.div_ceil(piece), |i| {
        let mut data = Vec::with_capacity(piece as usize);
        payload.gather(i * piece, piece.min(payload.total - i * piece), &mut data);
        sha1(&data)
    })
    .concat();
    let mut info = b"d".to_vec();
    if let [length] = payload.files[..] {
        info.extend(format!("6:lengthi{length}e4:name5:bench").bytes());
    } else {
        info.extend(b"5:filesl");
        for (i, length) in payload.files.iter().enumerate() {
            info.extend(format!("d6:lengthi{length}e4:pathl9:f{i:04}.binee").bytes());
        }
        info.extend(b"e4:name5:bench");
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
                due = due.max(Instant::now()) + Duration::from_secs_f64(bytes as f64 / self.rate);
                thread::sleep(due.saturating_duration_since(Instant::now()));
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

fn serve(payload: Payload, piece: u64, torrent: &Path, peers: u64, sources: u64, rate: f64, reqq: Option<u32>) {
    let payload = Arc::new(payload);
    let digest = fs::read(torrent.with_extension("hash")).unwrap();
    let seen: Arc<Vec<AtomicU8>> = Arc::new((0..payload.total.div_ceil(piece) * piece.div_ceil(BLOCK)).map(|_| AtomicU8::new(0)).collect());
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
            rate: rate * 1048576.0,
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

fn find(dir: &Path, name: &str) -> Option<PathBuf> {
    for entry in fs::read_dir(dir).unwrap().flatten() {
        let path = entry.path();
        if path.is_dir() {
            if let Some(found) = find(&path, name) {
                return Some(found);
            }
        } else if path.file_name().unwrap() == name {
            return Some(path);
        }
    }
    None
}

fn verify(payload: &Payload, dir: &Path) {
    const STEP: u64 = 4 << 20;
    let mut start = 0;
    for (i, length) in payload.files.iter().enumerate() {
        let name = if payload.files.len() == 1 { "bench".into() } else { format!("f{i:04}.bin") };
        let path = find(dir, &name).unwrap_or_else(|| panic!("{name} is missing"));
        let file = File::open(&path).unwrap();
        assert_eq!(file.metadata().unwrap().len(), *length, "{name} has the wrong length");
        let bad = parallel(length.div_ceil(STEP), |k| {
            let len = STEP.min(length - k * STEP);
            let (mut want, mut got) = (Vec::with_capacity(len as usize), vec![0; len as usize]);
            payload.gather(start + k * STEP, len, &mut want);
            file.read_exact_at(&mut got, k * STEP).unwrap();
            want != got
        });
        assert!(!bad.contains(&true), "{name} has the wrong contents");
        start += length;
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let payload = Payload::new(&args[1]);
    let piece = |i: usize| args[i].parse::<u64>().unwrap() * 1024;
    match args[0].as_str() {
        "make" => make(&payload, piece(2), Path::new(&args[3])),
        "serve" => {
            let number = |i: usize| args[i].parse().unwrap();
            let reqq = args.get(7).map(|n| n.parse().expect("reqq must be a u32"));
            serve(payload, piece(2), Path::new(&args[3]), number(4), number(5), args[6].parse().unwrap(), reqq)
        }
        "verify" => verify(&payload, Path::new(&args[2])),
        other => panic!("unknown command {other}"),
    }
}

"""Seeding and restart benchmarks comparing bloodtorrent and rqbit 9.1.0.

Subcommands:
  seed     Leechers download a complete torrent over loopback from each client.
  restart  Time from launch until a client knows existing files are complete
           (with/without saved state, intact or 1% damaged, warm or cold cache).
"""

import argparse
import csv
import ctypes
import os
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BUILD = Path("target/bench")
SWARM = BUILD / "release/swarm-peers"
BT_BIN = BUILD / "bt"
RQBIT_BIN = BUILD / "release/rqbit-download"

LIBC = ctypes.CDLL("libc.so.6", use_errno=True)
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
CLK_TCK = os.sysconf("SC_CLK_TCK")

SEED_FIELDS = [
    "round", "client", "slots_cfg", "layout", "piece_kib", "leechers", "pipeline",
    "ok", "wall_s", "transfer_s", "upload_mibs", "transfer_mibs",
    "cpu_s", "total_cpu_s", "leech_cpu_s", "peak_mib", "dup_mib", "chokes", "cache_before",
]

RESTART_FIELDS = [
    "round", "client", "mode", "cache", "layout", "piece_kib", "peers",
    "ok", "verified", "complete_s", "exit_s", "durable_s",
    "cpu_s", "peak_mib", "sent_mib", "cache_before",
]


def parse_layout(layout: str) -> list[int]:
    files: list[int] = []
    for part in layout.split(","):
        count_s, sep, size_s = part.rpartition("x")
        count = int(count_s) if sep else 1
        size = int(float(size_s) * 1048576)
        files.extend([size] * count)
    return files


def layout_paths(layout: str, data_dir: Path) -> list[Path]:
    files = parse_layout(layout)
    if len(files) == 1:
        return [data_dir / "bench"]
    return [data_dir / "bench" / f"f{i:04d}.bin" for i in range(len(files))]


def drop_cache(paths: list[Path]) -> None:
    for p in paths:
        if not p.is_file():
            continue
        fd = os.open(p, os.O_RDONLY)
        try:
            os.fsync(fd)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)


def warm_cache(paths: list[Path]) -> None:
    buf = bytearray(4 << 20)
    for p in paths:
        if not p.is_file():
            continue
        with open(p, "rb") as f:
            while f.readinto(buf):
                pass


# Use libc.mmap directly for portable, safe mincore checks without reading pages.
LIBC.mmap.restype = ctypes.c_void_p
LIBC.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_longlong]
LIBC.munmap.restype = ctypes.c_int
LIBC.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
LIBC.mincore.restype = ctypes.c_int
LIBC.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_ubyte)]


def resident_frac(paths: list[Path]) -> float:
    PROT_READ = 1
    MAP_SHARED = 1
    MAP_FAILED = ctypes.c_void_p(-1).value
    total_pages = 0
    resident_pages = 0
    chunk_len = 256 << 20
    vec_type = ctypes.c_ubyte * (chunk_len // PAGE_SIZE)
    vec = vec_type()
    for p in paths:
        if not p.is_file():
            continue
        size = p.stat().st_size
        if size == 0:
            continue
        fd = os.open(p, os.O_RDONLY)
        try:
            off = 0
            while off < size:
                length = min(chunk_len, size - off)
                cpages = (length + PAGE_SIZE - 1) // PAGE_SIZE
                ptr = LIBC.mmap(None, length, PROT_READ, MAP_SHARED, fd, off)
                if ptr == MAP_FAILED:
                    raise OSError(ctypes.get_errno(), f"mmap failed for {p}")
                try:
                    if LIBC.mincore(ptr, length, vec) != 0:
                        raise OSError(ctypes.get_errno(), f"mincore failed for {p}")
                    # Fast count via bytes
                    raw = ctypes.string_at(vec, cpages)
                    resident_pages += sum(b & 1 for b in raw)
                    total_pages += cpages
                finally:
                    LIBC.munmap(ptr, length)
                off += length
        finally:
            os.close(fd)
    return resident_pages / total_pages if total_pages else 0.0


def proc_cpu_s(pid: int) -> float:
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        after = text[text.rfind(")") + 2:].split()
        # utime is field 14 (index 11 after state), stime is field 15 (index 12)
        return (int(after[11]) + int(after[12])) / CLK_TCK
    except OSError:
        return 0.0


def peak_rss(pid: int, box: list[float], done: threading.Event) -> None:
    while True:
        try:
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmHWM:"):
                    val = int(line.split()[1]) / 1024.0
                    if val > box[0]:
                        box[0] = val
                    break
        except OSError:
            return
        if done.wait(0.001):
            return


def snapshot_mtimes(paths: list[Path]) -> dict[Path, tuple[int, int]]:
    return {p: (st.st_atime_ns, st.st_mtime_ns) for p in paths if p.is_file() for st in [p.stat()]}


def restore_mtimes(mtimes: dict[Path, tuple[int, int]]) -> None:
    for p, (at, mt) in mtimes.items():
        if p.is_file():
            os.utime(p, ns=(at, mt))


def free_port() -> int:
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        s.bind(("::", 0))
        return s.getsockname()[1]


def ensure_fixture(layout: str, piece_kib: int, work_dir: Path) -> tuple[Path, Path, Path, Path]:
    """Ensure torrent, complete payload files, and clean template states for bt and rqbit."""
    torrent = work_dir / f"bench-{layout}-{piece_kib}.torrent"
    if not torrent.with_suffix(".hash").exists():
        subprocess.run([SWARM, "make", layout, str(piece_kib), torrent], check=True)

    data_dir = work_dir / f"data-{layout}"
    expected = parse_layout(layout)
    paths = layout_paths(layout, data_dir)
    ready = all(p.is_file() and p.stat().st_size == sz for p, sz in zip(paths, expected))
    if not ready:
        if data_dir.exists():
            shutil.rmtree(data_dir)
        data_dir.mkdir(parents=True)
        subprocess.run([SWARM, "write", layout, data_dir], check=True)

    rq_state = work_dir / f"rq-state-{layout}-{piece_kib}"
    if not (rq_state / "session.json").exists():
        if rq_state.exists():
            shutil.rmtree(rq_state)
        rq_state.mkdir(parents=True)
        subprocess.run(
            [RQBIT_BIN, "--stop", "--state", rq_state, torrent, data_dir],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True,
        )

    bt_state = work_dir / f"bt-state-{layout}-{piece_kib}.db"
    if not bt_state.exists():
        subprocess.run(
            [BT_BIN, "--no-utp", "--no-dht", "--no-lan", "--no-map", "--no-seed",
             "--state", bt_state, "-p", "0", "-o", data_dir, torrent],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True,
        )

    return torrent, data_dir, bt_state, rq_state


def copy_bt_state(src_db: Path, dst_dir: Path) -> Path:
    dst_db = dst_dir / "resume.db"
    for suffix in ("", "-wal", "-shm"):
        s = Path(str(src_db) + suffix)
        if s.exists():
            shutil.copy2(s, Path(str(dst_db) + suffix))
    return dst_db


def copy_rq_state(src_dir: Path, dst_dir: Path, keep_session_json: bool = True) -> Path:
    out = dst_dir / "rqstate"
    shutil.copytree(src_dir, out)
    if not keep_session_json:
        sj = out / "session.json"
        if sj.exists():
            sj.unlink()
    return out


# ---------------- Scenario 1: Seeding ----------------

SEED_CLIENTS = {
    "bloodtorrent": ("bt", "slots=8", ["--slots", "8"]),
    "bloodtorrent-slots64": ("bt", "slots=64", ["--slots", "64"]),
    "rqbit": ("rqbit", "defaults", []),
}


def seed_trial(client: str, layout: str, piece_kib: int, leechers: int, pipeline: int,
               torrent: Path, data_dir: Path, bt_state: Path, rq_state: Path,
               timeout: int, cache_mode: str) -> dict:
    kind, slots_cfg, extra = SEED_CLIENTS[client]
    paths = layout_paths(layout, data_dir)
    saved_mtimes = snapshot_mtimes(paths)
    if cache_mode == "cold":
        drop_cache(paths)
    elif cache_mode == "warm":
        warm_cache(paths)
    cache_before = resident_frac(paths)

    tmp_dir = Path(tempfile.mkdtemp(dir=torrent.parent, prefix="seed-state-"))
    proc = None
    try:
        if kind == "bt":
            port = free_port()
            st = copy_bt_state(bt_state, tmp_dir)
            cmd = [
                BT_BIN, "--no-utp", "--no-dht", "--no-lan", "--no-map",
                *extra, "--state", st, "-p", str(port), "-o", data_dir, torrent,
            ]
            target = f"127.0.0.1:{port}"
        else:
            st = copy_rq_state(rq_state, tmp_dir, keep_session_json=True)
            cmd = [
                RQBIT_BIN, "--seed", *extra, "--state", st, torrent, data_dir,
            ]
            target = ""

        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        log: list[str] = []
        ready_ev = threading.Event()
        target_box = [target]

        def drain_stderr():
            assert proc.stderr is not None
            for line in proc.stderr:
                log.append(line)
                if not ready_ev.is_set():
                    if kind == "bt" and "seeding" in line:
                        ready_ev.set()
                    elif kind == "rqbit" and line.startswith("ready "):
                        target_box[0] = line.split()[1].strip()
                        ready_ev.set()

        t_err = threading.Thread(target=drain_stderr, daemon=True)
        t_err.start()
        if not ready_ev.wait(30):
            proc.kill()
            raise RuntimeError(f"{client} failed to become ready: {''.join(log)[-1000:]}")
        if proc.poll() is not None:
            raise RuntimeError(f"{client} exited early ({proc.returncode}): {''.join(log)[-1000:]}")

        peak = [0.0]
        done_rss = threading.Event()
        t_rss = threading.Thread(target=peak_rss, args=(proc.pid, peak, done_rss))
        t_rss.start()

        cpu_before = proc_cpu_s(proc.pid)
        t0 = time.monotonic()
        leech_proc = subprocess.Popen(
            [SWARM, "leech", layout, str(piece_kib), torrent, target_box[0], str(leechers), str(pipeline)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        killer = threading.Timer(timeout, lambda: (leech_proc.kill(), proc.kill()))
        killer.start()
        _, l_status, l_usage = os.wait4(leech_proc.pid, 0)
        t1 = time.monotonic()
        killer.cancel()
        cpu_after = proc_cpu_s(proc.pid)
        leech_rc = os.waitstatus_to_exitcode(l_status)
        leech_out = leech_proc.stdout.read() if leech_proc.stdout else ""
        leech_err = leech_proc.stderr.read() if leech_proc.stderr else ""

        # Sample peak RSS once more before stopping
        try:
            for line in Path(f"/proc/{proc.pid}/status").read_text().splitlines():
                if line.startswith("VmHWM:"):
                    peak[0] = max(peak[0], int(line.split()[1]) / 1024.0)
        except OSError:
            pass

        # Clean stop of client
        if kind == "rqbit":
            if proc.stdin:
                proc.stdin.close()
        else:
            proc.send_signal(signal.SIGTERM)
        _, c_status, c_usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(c_status)
        done_rss.set()
        t_rss.join()
        t_err.join(timeout=2)

        if leech_rc != 0:
            raise RuntimeError(
                f"{client} leech failed ({leech_rc}): {leech_err[-1000:]}\nclient log: {''.join(log)[-1000:]}"
            )

        recv_b, dup_b, first_us, last_us, chokes, done_peers = map(int, leech_out.strip().split())
        total_bytes = sum(parse_layout(layout))
        expected_bytes = leechers * total_bytes
        if done_peers != leechers or recv_b < expected_bytes:
            raise RuntimeError(f"{client} incomplete transfer: recv={recv_b} expected={expected_bytes} done={done_peers}")

        wall_s = t1 - t0
        transfer_s = max((last_us - first_us) / 1e6, 1e-6)
        total_mib = expected_bytes / (1024 * 1024)
        return {
            "slots_cfg": slots_cfg,
            "wall_s": wall_s,
            "transfer_s": transfer_s,
            "upload_mibs": total_mib / wall_s,
            "transfer_mibs": total_mib / transfer_s,
            "cpu_s": max(cpu_after - cpu_before, 0.0),
            "total_cpu_s": c_usage.ru_utime + c_usage.ru_stime,
            "leech_cpu_s": l_usage.ru_utime + l_usage.ru_stime,
            "peak_mib": peak[0],
            "dup_mib": dup_b / (1024 * 1024),
            "chokes": chokes,
            "cache_before": cache_before,
        }
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
        if kind == "rqbit":
            # librqbit calls set_len() unconditionally on init, bumping file mtime even when unchanged.
            restore_mtimes(saved_mtimes)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run_seed(args) -> int:
    work_dir = args.out
    work_dir.mkdir(parents=True, exist_ok=True)
    new = args.trials and not args.trials.exists()
    out = args.trials.open("a", newline="") if args.trials else open(os.devnull, "w")
    writer = csv.DictWriter(out, SEED_FIELDS)
    if new:
        writer.writeheader()

    print(f"{'layout':>8} {'leech':>5} {'client':>21}  {'up MiB/s':>9} {'xfer MiB/s':>10} {'CPU s':>7} {'peak MiB':>9} {'chokes':>6}")
    failed = False
    for layout in args.layouts:
        torrent, data_dir, bt_state, rq_state = ensure_fixture(layout, args.piece, work_dir)
        for leechers in args.leechers:
            results = {c: [] for c in args.clients}
            for r in range(args.round_start, args.round_start + args.rounds):
                turn = r % len(args.clients)
                order = args.clients[turn:] + args.clients[:turn]
                for client in order:
                    time.sleep(args.rest)
                    row = {
                        "round": r, "client": client, "slots_cfg": SEED_CLIENTS[client][1],
                        "layout": layout, "piece_kib": args.piece, "leechers": leechers,
                        "pipeline": args.pipeline, "ok": 0,
                    }
                    try:
                        res = seed_trial(
                            client, layout, args.piece, leechers, args.pipeline,
                            torrent, data_dir, bt_state, rq_state, args.timeout, args.cache,
                        )
                        results[client].append(res)
                        row |= {"ok": 1} | {
                            k: (round(v, 4) if isinstance(v, float) else v) for k, v in res.items()
                        }
                    except Exception as exc:
                        failed = True
                        print(f"[ERR] {layout} L={leechers} r={r} {client}: {exc}", file=sys.stderr, flush=True)
                    writer.writerow(row)
                    out.flush()
            for client in args.clients:
                rows = results[client]
                if rows:
                    med = {k: statistics.median(x[k] for x in rows) for k in ("upload_mibs", "transfer_mibs", "cpu_s", "peak_mib", "chokes")}
                    print(
                        f"{layout:>8} {leechers:5d} {client:>21}  {med['upload_mibs']:9.1f} {med['transfer_mibs']:10.1f} "
                        f"{med['cpu_s']:7.2f} {med['peak_mib']:9.1f} {med['chokes']:6.0f}",
                        flush=True,
                    )
    out.close()
    return 1 if failed else 0


# ---------------- Scenario 2: Restarting ----------------

def choose_damaged_pieces(layout: str, piece_kib: int, pct: float, include_p0: bool) -> list[int]:
    files = parse_layout(layout)
    total = sum(files)
    piece_len = piece_kib * 1024
    num_pieces = (total + piece_len - 1) // piece_len
    count = max(1, round(num_pieces * pct / 100.0))
    # Compute first piece of each file to distinguish interior vs file-start pieces.
    file_starts = set()
    off = 0
    for sz in files:
        file_starts.add(off // piece_len)
        off += sz
    step = num_pieces / count
    pieces: list[int] = []
    if include_p0:
        for k in range(count):
            pieces.append(min(int(k * step), num_pieces - 1))
    else:
        for k in range(count):
            p = min(int((k + 0.5) * step), num_pieces - 1)
            while p in file_starts or p in pieces:
                p = (p + 1) % num_pieces
            pieces.append(p)
    return sorted(set(pieces))


def piece_byte_loc(layout: str, piece_kib: int, piece: int) -> tuple[int, int]:
    """Return (file_idx, offset_in_file) for the first byte of `piece`."""
    pos = piece * piece_kib * 1024
    for idx, sz in enumerate(parse_layout(layout)):
        if pos < sz:
            return idx, pos
        pos -= sz
    raise ValueError(f"piece {piece} out of range")


def flip_pieces(layout: str, piece_kib: int, data_dir: Path, pieces: list[int]) -> dict[int, bytes]:
    """Flip the first byte of each piece in `pieces`; return original bytes keyed by piece."""
    paths = layout_paths(layout, data_dir)
    orig: dict[int, bytes] = {}
    touched: set[int] = set()
    for p in pieces:
        fi, off = piece_byte_loc(layout, piece_kib, p)
        fd = os.open(paths[fi], os.O_RDWR)
        try:
            b = os.pread(fd, 1, off)
            orig[p] = b
            os.pwrite(fd, bytes([b[0] ^ 0xFF]), off)
            touched.add(fi)
        finally:
            os.close(fd)
    for fi in touched:
        fd = os.open(paths[fi], os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return orig


def check_and_restore_pieces(layout: str, piece_kib: int, data_dir: Path, orig: dict[int, bytes]) -> bool:
    """Return True if every damaged piece was restored to `orig`; repair any that were not."""
    paths = layout_paths(layout, data_dir)
    all_ok = True
    touched: set[int] = set()
    for p, want in orig.items():
        fi, off = piece_byte_loc(layout, piece_kib, p)
        fd = os.open(paths[fi], os.O_RDWR)
        try:
            got = os.pread(fd, 1, off)
            if got != want:
                all_ok = False
                os.pwrite(fd, want, off)
                touched.add(fi)
        finally:
            os.close(fd)
    for fi in touched:
        fd = os.open(paths[fi], os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return all_ok


def watch_complete(pipe, box: list, log: list[str]) -> None:
    for line in pipe:
        log.append(line)
        if box[0] is None and ("seeding" in line or line.startswith("complete")):
            box[0] = time.monotonic()


def restart_trial(client: str, mode: str, cache_mode: str, layout: str, piece_kib: int,
                  peers: int, damage_pct: float, torrent: Path, data_dir: Path,
                  bt_state: Path, rq_state: Path, timeout: int) -> dict:
    damaged = mode.startswith("damaged-")
    with_state = mode.endswith("-state") or mode.endswith("-state-p0")
    include_p0 = mode.endswith("-p0")

    paths = layout_paths(layout, data_dir)
    saved_mtimes = snapshot_mtimes(paths)
    tmp_dir = Path(tempfile.mkdtemp(dir=torrent.parent, prefix="restart-state-"))
    swarm = None
    orig_bytes: dict[int, bytes] = {}
    try:
        # Prepare state copy
        state_files: list[Path] = []
        bt_trial_state: Path | None = None
        rq_trial_state: Path | None = None
        if with_state:
            if client == "bloodtorrent":
                bt_trial_state = copy_bt_state(bt_state, tmp_dir)
                state_files = [p for p in tmp_dir.iterdir() if p.is_file()]
            else:
                # For damaged-state with initial_peers, remove session.json so add_torrent
                # attaches initial_peers while still loading <hash>.bitv via fastresume.
                rq_trial_state = copy_rq_state(rq_state, tmp_dir, keep_session_json=not damaged)
                state_files = [p for p in rq_trial_state.iterdir() if p.is_file()]

        if damaged:
            # Ensure mtime strictly advances beyond saved state's mtime.
            time.sleep(0.01)
            pieces = choose_damaged_pieces(layout, piece_kib, damage_pct, include_p0)
            orig_bytes = flip_pieces(layout, piece_kib, data_dir, pieces)

        # Page cache control
        if cache_mode == "cold":
            drop_cache(paths + state_files)
        else:
            warm_cache(paths + state_files)
        cache_before = resident_frac(paths)

        endpoints: list[str] = []
        if damaged:
            swarm = subprocess.Popen(
                [SWARM, "serve", layout, str(piece_kib), torrent, str(peers), str(peers), "0"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            )
            endpoints = swarm.stdout.readline().split()

        if client == "bloodtorrent":
            peer_args = [arg for ep in endpoints for arg in ("--peer", ep)]
            state_args = ["--state", bt_trial_state] if bt_trial_state else ["--no-resume"]
            cmd = [
                BT_BIN, "--no-utp", "--no-dht", "--no-lan", "--no-map", "--no-seed",
                *state_args, "-p", "0", "-o", data_dir, *peer_args, torrent,
            ]
        else:
            state_args = ["--state", rq_trial_state] if rq_trial_state else []
            cmd = [RQBIT_BIN, *state_args, torrent, data_dir, *endpoints]

        start = time.monotonic()
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        killer = threading.Timer(timeout, proc.kill)
        killer.start()
        peak = [0.0]
        complete = [None]
        log: list[str] = []
        done = threading.Event()
        threads = [
            threading.Thread(target=peak_rss, args=(proc.pid, peak, done)),
            threading.Thread(target=watch_complete, args=(proc.stderr, complete, log)),
        ]
        for t in threads:
            t.start()
        _, status, usage = os.wait4(proc.pid, 0)
        exited = time.monotonic()
        proc.returncode = os.waitstatus_to_exitcode(status)
        killer.cancel()
        done.set()
        for p in paths:
            fd = os.open(p, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        durable = time.monotonic()
        for t in threads:
            t.join()

        sent_bytes = 0
        if swarm is not None:
            swarm_out = swarm.communicate("")[0].strip()
            if swarm_out:
                sent_bytes = int(swarm_out.split()[0])
            swarm = None

        if proc.returncode != 0 or complete[0] is None:
            raise RuntimeError(f"{client} exited {proc.returncode}: {''.join(log)[-1500:]}")

        verified = 1
        if damaged:
            verified = 1 if check_and_restore_pieces(layout, piece_kib, data_dir, orig_bytes) else 0
            orig_bytes = {}

        return {
            "verified": verified,
            "complete_s": complete[0] - start,
            "exit_s": exited - start,
            "durable_s": durable - start,
            "cpu_s": usage.ru_utime + usage.ru_stime,
            "peak_mib": peak[0],
            "sent_mib": sent_bytes / (1024 * 1024),
            "cache_before": cache_before,
        }
    finally:
        if orig_bytes:
            check_and_restore_pieces(layout, piece_kib, data_dir, orig_bytes)
        if not damaged and client == "rqbit":
            # librqbit calls set_len() unconditionally on init, bumping file mtime even when unchanged.
            restore_mtimes(saved_mtimes)
        if swarm is not None:
            swarm.kill()
            swarm.wait()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run_restart(args) -> int:
    work_dir = args.out
    work_dir.mkdir(parents=True, exist_ok=True)
    new = args.trials and not args.trials.exists()
    out = args.trials.open("a", newline="") if args.trials else open(os.devnull, "w")
    writer = csv.DictWriter(out, RESTART_FIELDS)
    if new:
        writer.writeheader()

    print(f"{'layout':>8} {'mode':>18} {'cache':>5} {'client':>13}  {'comp_s':>7} {'exit_s':>7} {'CPU s':>7} {'peak':>7} {'ver':>5}")
    failed = False
    for layout in args.layouts:
        torrent, data_dir, bt_state, rq_state = ensure_fixture(layout, args.piece, work_dir)
        for mode in args.modes:
            for cache_mode in args.cache:
                results = {c: [] for c in args.clients}
                # If running complete-state after damaged trials mutated mtime, refresh bt_state.
                if mode == "complete-state":
                    bt_state.unlink(missing_ok=True)
                    for suf in ("-wal", "-shm"):
                        Path(str(bt_state) + suf).unlink(missing_ok=True)
                    _, _, bt_state, rq_state = ensure_fixture(layout, args.piece, work_dir)
                for r in range(args.round_start, args.round_start + args.rounds):
                    turn = r % len(args.clients)
                    order = args.clients[turn:] + args.clients[:turn]
                    for client in order:
                        os.sync()
                        time.sleep(args.rest)
                        row = {
                            "round": r, "client": client, "mode": mode, "cache": cache_mode,
                            "layout": layout, "piece_kib": args.piece,
                            "peers": args.peers if mode.startswith("damaged-") else 0,
                            "ok": 0, "verified": 0,
                        }
                        try:
                            res = restart_trial(
                                client, mode, cache_mode, layout, args.piece, args.peers,
                                args.damage_pct, torrent, data_dir, bt_state, rq_state, args.timeout,
                            )
                            results[client].append(res)
                            row |= {"ok": 1} | {
                                k: (round(v, 4) if isinstance(v, float) else v) for k, v in res.items()
                            }
                        except Exception as exc:
                            failed = True
                            print(f"[ERR] {layout} {mode} {cache_mode} r={r} {client}: {exc}", file=sys.stderr, flush=True)
                        writer.writerow(row)
                        out.flush()
                for client in args.clients:
                    rows = results[client]
                    if rows:
                        med = {k: statistics.median(x[k] for x in rows) for k in ("complete_s", "exit_s", "cpu_s", "peak_mib")}
                        v_cnt = sum(x["verified"] for x in rows)
                        print(
                            f"{layout:>8} {mode:>18} {cache_mode:>5} {client:>13}  "
                            f"{med['complete_s']:7.3f} {med['exit_s']:7.3f} {med['cpu_s']:7.2f} "
                            f"{med['peak_mib']:7.1f} {v_cnt}/{len(rows)}",
                            flush=True,
                        )
    out.close()
    return 1 if failed else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_seed = sub.add_parser("seed", help="Scenario 1: seeding to 1, 8, 32 leechers")
    p_seed.add_argument("--layouts", nargs="+", default=["2048", "8x1024"])
    p_seed.add_argument("--piece", type=int, default=4096)
    p_seed.add_argument("--leechers", type=int, nargs="+", default=[1, 8, 32])
    p_seed.add_argument("--pipeline", type=int, default=128)
    p_seed.add_argument("--clients", nargs="+", default=["bloodtorrent", "bloodtorrent-slots64", "rqbit"])
    p_seed.add_argument("--cache", choices=["warm", "cold", "as-is"], default="warm")
    p_seed.add_argument("--rounds", type=int, default=5)
    p_seed.add_argument("--round-start", type=int, default=0)
    p_seed.add_argument("--rest", type=float, default=1.0)
    p_seed.add_argument("--timeout", type=int, default=600)
    p_seed.add_argument("--out", type=Path, default=BUILD / "data")
    p_seed.add_argument("--trials", type=Path)

    p_res = sub.add_parser("restart", help="Scenario 2: restarting with data on disk")
    p_res.add_argument("--layouts", nargs="+", default=["4096", "8x1024"])
    p_res.add_argument("--piece", type=int, default=4096)
    p_res.add_argument("--clients", nargs="+", default=["bloodtorrent", "rqbit"])
    p_res.add_argument("--modes", nargs="+", default=["complete-nostate", "complete-state", "damaged-nostate", "damaged-state"])
    p_res.add_argument("--cache", nargs="+", choices=["warm", "cold"], default=["warm", "cold"])
    p_res.add_argument("--damage-pct", type=float, default=1.0)
    p_res.add_argument("--peers", type=int, default=8)
    p_res.add_argument("--rounds", type=int, default=5)
    p_res.add_argument("--round-start", type=int, default=0)
    p_res.add_argument("--rest", type=float, default=0.5)
    p_res.add_argument("--timeout", type=int, default=600)
    p_res.add_argument("--out", type=Path, default=BUILD / "data")
    p_res.add_argument("--trials", type=Path)

    args = parser.parse_args()
    if args.cmd == "seed":
        sys.exit(run_seed(args))
    else:
        sys.exit(run_restart(args))


if __name__ == "__main__":
    main()

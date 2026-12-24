"""Large downloads from a native loopback swarm (src/bin/swarm-peers.rs), saved per trial.

complete_s  launch until every piece is verified and handed to the system
exit_s      launch until the client has exited
durable_s   launch until the files are on disk: after the client exits, the driver syncs them, so a client
            that never syncs is held to the same end state as one that does

`swarm.sh --large` runs this under latency and loss, and LARGE.md has results."""

import argparse
import codecs
import csv
import fcntl
import os
import pty
import re
import select
import shutil
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

BUILD = Path("target/bench")
SWARM = BUILD / "release/swarm-peers"
FIELDS = ["profile", "round", "client", "torrents", "layout", "piece_kib", "peers", "sources", "rate", "ok",
          "complete_s", "exit_s", "durable_s", "cpu_s", "peak_mib", "sent_mib", "repeat_mib", "used_peers"]
CLIENTS = {
    "bloodtorrent": BUILD / "bt",
    "bt-tui": BUILD / "bt-tui",
    "rqbit": BUILD / "release/rqbit-download",
}

TUI_ROWS, TUI_COLS = 40, 120
TOKEN = re.compile(
    r"\x1b\[([0-9;:?<>=]*)[ -/]*([@-~])|\x1b[\]P_^X].*?(?:\x07|\x1b\\)|\x1b[ -/]*[0-~]|[\x00-\x1f\x7f]|[^\x00-\x1f\x7f]",
    re.S,
)
PARTIAL = re.compile(r"\x1b(?:\[[0-9;:?<>=]*[ -/]*|[\]P_^X](?:(?!\x07|\x1b\\).)*|[ -/]*)?\Z", re.S)


class Screen:
    """Minimal VT100 cell grid matching tools/drive_tui.py."""

    def __init__(self, rows=TUI_ROWS, cols=TUI_COLS):
        self.rows, self.cols = rows, cols
        self.cells = [[" "] * cols for _ in range(rows)]
        self.row = self.col = 0
        self.rest = ""

    def feed(self, text):
        text = self.rest + text
        partial = PARTIAL.search(text)
        self.rest = text[partial.start():] if partial else ""
        for m in TOKEN.finditer(text[:partial.start()] if partial else text):
            if m[2]:
                self.control(m[1], m[2])
            elif m[0] == "\r":
                self.col = 0
            elif m[0] == "\n":
                self.row = min(self.row + 1, self.rows - 1)
            elif m[0] == "\b":
                self.col = max(self.col - 1, 0)
            elif m[0] >= " " and m[0] != "\x7f":
                if self.col < self.cols:
                    self.cells[self.row][self.col] = m[0]
                self.col += 1

    def control(self, args, final):
        if args[:1] in ("?", "<", ">", "="):
            return
        n = [int(a) if a.isdigit() else 0 for a in args.split(";")]
        one = max(n[0], 1)
        if final in "Hf":
            self.row, self.col = one - 1, max(n[1] if len(n) > 1 else 1, 1) - 1
        elif final == "A":
            self.row -= one
        elif final == "B":
            self.row += one
        elif final == "C":
            self.col += one
        elif final == "D":
            self.col -= one
        elif final == "G":
            self.col = one - 1
        elif final == "d":
            self.row = one - 1
        elif final == "X":
            self.blank(self.row, self.col, self.col + one)
        elif final == "K":
            self.blank(self.row, 0 if n[0] else self.col, self.col + 1 if n[0] == 1 else self.cols)
        elif final == "J":
            for r in range(self.rows):
                if n[0] >= 2 or (r > self.row) == (n[0] == 0) and r != self.row:
                    self.blank(r, 0, self.cols)
            if n[0] < 2:
                self.control(args, "K")
        self.row, self.col = min(max(self.row, 0), self.rows - 1), max(self.col, 0)

    def blank(self, row, start, end):
        for c in range(start, min(end, self.cols)):
            self.cells[row][c] = " "

    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.cells)


def start_local_tracker(peer_map):
    """Serves BEP 23 compact peers for each torrent info_hash over loopback HTTP."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if urlsplit(self.path).path != "/announce":
                return self.send_error(404)
            query = parse_qs(urlsplit(self.path).query, encoding="latin-1")
            info_hash = query["info_hash"][0].encode("latin-1")
            packed = peer_map.get(info_hash, b"")
            body = b"d8:intervali60e5:peers%d:%se" % (len(packed), packed)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/announce"


def add_announce(torrent_path, announce_url, out_path):
    raw = Path(torrent_path).read_bytes()
    assert raw.startswith(b"d4:info"), f"unexpected torrent layout in {torrent_path}"
    url = announce_url.encode()
    patched = b"d8:announce%d:%s" % (len(url), url) + raw[1:]
    Path(out_path).write_bytes(patched)


def command(name, torrent, dest, endpoints):
    if name == "rqbit":
        return [CLIENTS[name], torrent, dest, *endpoints]
    peers = [arg for endpoint in endpoints for arg in ("--peer", endpoint)]
    return [CLIENTS[name], "--no-utp", "--no-dht", "--no-lan", "--no-map", "--no-resume", "--no-seed", "-p", "0", "-o", dest,
            *peers, torrent]


def peak_rss(pid, box, done):
    while not done.wait(0.01):
        try:
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmHWM:"):
                    box[0] = int(line.split()[1]) / 1024
        except OSError:
            return


def watch(pipe, box, log):
    """Both clients say so on a line of their own when the last piece is in."""
    for line in pipe:
        log.append(line)
        if box[0] is None and ("seeding" in line or line.startswith("complete")):
            box[0] = time.monotonic()


def fsync_tree(dest):
    for path in dest.rglob("*"):
        if path.is_file():
            fd = os.open(path, os.O_RDONLY)
            os.fsync(fd)
            os.close(fd)


def run_single_proc(cmd, timeout):
    start = time.monotonic()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    killer = threading.Timer(timeout, proc.kill)
    killer.start()
    peak, complete, log, done = [0.0], [None], [], threading.Event()
    threads = [threading.Thread(target=peak_rss, args=(proc.pid, peak, done)),
               threading.Thread(target=watch, args=(proc.stderr, complete, log))]
    for t in threads:
        t.start()
    _, status, usage = os.wait4(proc.pid, 0)
    exited = time.monotonic()
    rc = os.waitstatus_to_exitcode(status)
    killer.cancel()
    done.set()
    for t in threads:
        t.join()
    if rc or complete[0] is None:
        raise RuntimeError(f"{cmd[0]} exited with {rc}: {''.join(log)[-1500:]}")
    return start, complete[0], exited, usage.ru_utime + usage.ru_stime, peak[0]


def run_multi_bt(binary, torrents, dest, all_endpoints, timeout):
    start = time.monotonic()
    procs = []
    peaks, completes, logs, dones = [], [], [], []
    exits, usages, rcs = [None] * len(torrents), [None] * len(torrents), [None] * len(torrents)
    for torrent, endpoints in zip(torrents, all_endpoints):
        peers = [arg for ep in endpoints for arg in ("--peer", ep)]
        cmd = [binary, "--no-utp", "--no-dht", "--no-lan", "--no-map", "--no-resume", "--no-seed", "-p", "0", "-o", dest,
               *peers, torrent]
        procs.append(subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True))
        peaks.append([0.0])
        completes.append([None])
        logs.append([])
        dones.append(threading.Event())

    def kill_all():
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass

    killer = threading.Timer(timeout, kill_all)
    killer.start()

    def waiter(idx):
        _, status, usage = os.wait4(procs[idx].pid, 0)
        exits[idx] = time.monotonic()
        rcs[idx] = os.waitstatus_to_exitcode(status)
        usages[idx] = usage
        dones[idx].set()

    threads = []
    for i, p in enumerate(procs):
        threads.append(threading.Thread(target=peak_rss, args=(p.pid, peaks[i], dones[i])))
        threads.append(threading.Thread(target=watch, args=(p.stderr, completes[i], logs[i])))
        threads.append(threading.Thread(target=waiter, args=(i,)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    killer.cancel()
    for i, (rc, comp) in enumerate(zip(rcs, completes)):
        if rc or comp[0] is None:
            raise RuntimeError(f"bt[{i}] exited with {rc}: {''.join(logs[i])[-1500:]}")
    return (
        start,
        max(c[0] for c in completes),
        max(exits),
        sum(u.ru_utime + u.ru_stime for u in usages),
        sum(p[0] for p in peaks),
    )


def run_bt_tui(binary, torrents, names, dest, all_endpoints, timeout):
    peer_map = {}
    for torrent, endpoints in zip(torrents, all_endpoints):
        info_hash = Path(torrent).with_suffix(".hash").read_bytes()
        packed = b"".join(
            socket.inet_aton(ep.rsplit(":", 1)[0]) + int(ep.rsplit(":", 1)[1]).to_bytes(2, "big")
            for ep in endpoints
        )
        peer_map[info_hash] = packed

    server, announce_url = start_local_tracker(peer_map)
    tmp_dir = Path(tempfile.mkdtemp(dir=dest.parent))
    try:
        patched = []
        for i, torrent in enumerate(torrents):
            p = tmp_dir / f"tui-{i}.torrent"
            add_announce(torrent, announce_url, p)
            patched.append(str(p))

        cmd = [str(binary), "--no-utp", "--no-dht", "--no-lan", "--no-map", "--no-resume",
               "--allow-private-trackers", "-p", "0", "-o", str(dest), *patched]
        patterns = [re.compile(rf"\b{re.escape(name)}\b.*\bseeding\b") for name in names]

        start = time.monotonic()
        pid, terminal = pty.fork()
        if pid == 0:
            os.environ["TERM"] = "xterm-256color"
            os.execvp(cmd[0], cmd)
        fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", TUI_ROWS, TUI_COLS, 0, 0))

        peak, done = [0.0], threading.Event()
        rss_thread = threading.Thread(target=peak_rss, args=(pid, peak, done))
        rss_thread.start()

        screen = Screen()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        complete_t = None
        quit_sent = False
        deadline = start + timeout
        try:
            while True:
                now = time.monotonic()
                if now > deadline:
                    os.kill(pid, 9)
                    raise RuntimeError(f"bt-tui timed out after {timeout}s:\n{screen.text()}")
                wait_s = min(0.05, max(0.0, deadline - now))
                ready, _, _ = select.select([terminal], [], [], wait_s)
                if ready:
                    try:
                        chunk = os.read(terminal, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    screen.feed(decoder.decode(chunk))
                    if not quit_sent:
                        text = screen.text()
                        if all(pat.search(text) for pat in patterns):
                            complete_t = time.monotonic()
                            os.write(terminal, b"q")
                            quit_sent = True
        finally:
            _, status, usage = os.wait4(pid, 0)
            exited = time.monotonic()
            done.set()
            rss_thread.join()
            try:
                os.close(terminal)
            except OSError:
                pass
        rc = os.waitstatus_to_exitcode(status)
        if rc or complete_t is None:
            raise RuntimeError(f"bt-tui exited with {rc} (complete={complete_t is not None}):\n{screen.text()}")
        return start, complete_t, exited, usage.ru_utime + usage.ru_stime, peak[0]
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def trial(name, args, layout, peers, torrents, names):
    reqq = [] if args.reqq is None else [str(args.reqq)]
    swarms = [
        subprocess.Popen(
            [SWARM, "serve", layout, str(args.piece), torrent, str(peers), str(args.sources or peers), str(args.rate), *reqq],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        for torrent in torrents
    ]
    dest = Path(tempfile.mkdtemp(dir=args.out))
    try:
        all_endpoints = [s.stdout.readline().split() for s in swarms]
        if name == "bt-tui":
            start, complete_t, exited_t, cpu_s, peak_mib = run_bt_tui(
                CLIENTS[name], torrents, names, dest, all_endpoints, args.timeout
            )
        elif len(torrents) == 1:
            cmd = command(name, torrents[0], dest, all_endpoints[0])
            start, complete_t, exited_t, cpu_s, peak_mib = run_single_proc(cmd, args.timeout)
        elif name == "rqbit":
            cmd = [CLIENTS[name], "--multi", dest]
            for torrent, eps in zip(torrents, all_endpoints):
                cmd.extend(["--", torrent, *eps])
            start, complete_t, exited_t, cpu_s, peak_mib = run_single_proc(cmd, args.timeout)
        else:
            start, complete_t, exited_t, cpu_s, peak_mib = run_multi_bt(
                CLIENTS[name], torrents, dest, all_endpoints, args.timeout
            )

        fsync_tree(dest)
        durable_t = time.monotonic()

        total_sent = total_repeat = total_used = 0
        for s in swarms:
            sent, repeat, _, _, used = map(int, s.communicate("")[0].split())
            total_sent += sent
            total_repeat += repeat
            total_used += used

        for tname in names:
            subprocess.run([SWARM, "verify", layout, dest, tname], check=True)

        return {
            "complete_s": complete_t - start,
            "exit_s": exited_t - start,
            "durable_s": durable_t - start,
            "cpu_s": cpu_s,
            "peak_mib": peak_mib,
            "sent_mib": total_sent / 2**20,
            "repeat_mib": total_repeat / 2**20,
            "used_peers": total_used,
        }
    finally:
        for s in swarms:
            s.kill()
            s.wait()
        shutil.rmtree(dest, ignore_errors=True)


def layout_size_mib(layout):
    out = subprocess.check_output([SWARM, "size", layout], text=True).strip()
    return int(out) / 2**20


def main(args):
    new = args.trials and not args.trials.exists()
    out = args.trials.open("a", newline="") if args.trials else open(os.devnull, "w")
    writer = csv.DictWriter(out, FIELDS)
    if new:
        writer.writeheader()
    print(f"{'layout':>18} {'tor':>3} {'peers':>5} {'client':>13}  complete   exit  durable    CPU s  peak MiB  repeat MiB")
    failed = False
    for layout in args.layouts:
        size = layout_size_mib(layout) * args.torrents
        safe_layout = layout.replace(":", "_").replace(",", "-")
        if args.torrents == 1:
            names = ["bench"]
            torrents = [BUILD / f"large-{safe_layout}-{args.piece}.torrent"]
        else:
            names = [f"bench-{j}" for j in range(args.torrents)]
            torrents = [BUILD / f"large-{safe_layout}-{args.piece}-t{j}.torrent" for j in range(args.torrents)]
        for torrent, tname in zip(torrents, names):
            if not torrent.with_suffix(".hash").exists():
                subprocess.run([SWARM, "make", layout, str(args.piece), torrent, tname], check=True)
        for peers in args.peers:
            results = {name: [] for name in args.clients}
            for i in range(args.rounds):
                turn = i % len(args.clients)
                for name in args.clients[turn:] + args.clients[:turn]:
                    # Leave nothing of the last trial for this one to pay for.
                    os.sync()
                    time.sleep(args.rest)
                    row = {
                        "profile": args.profile, "round": i, "client": name, "torrents": args.torrents,
                        "layout": layout, "piece_kib": args.piece, "peers": peers, "sources": args.sources or peers,
                        "rate": args.rate, "ok": 0,
                    }
                    try:
                        result = trial(name, args, layout, peers, torrents, names)
                        results[name].append(result)
                        row |= {"ok": 1} | {k: round(v, 4) for k, v in result.items()}
                    except (RuntimeError, subprocess.CalledProcessError) as exc:
                        failed = True
                        print(exc, file=sys.stderr, flush=True)
                    writer.writerow(row)
                    out.flush()
            for name, rows in results.items():
                if rows:
                    mid = {k: statistics.median(r[k] for r in rows) for k in rows[0]}
                    speeds = " ".join(f"{size / mid[k]:8.1f}" for k in ("complete_s", "exit_s", "durable_s"))
                    print(f"{layout:>18} {args.torrents:3} {peers:5} {name:>13} {speeds} {mid['cpu_s']:8.2f} "
                          f"{mid['peak_mib']:9.1f} {mid['repeat_mib']:11.2f}", flush=True)
    sys.exit(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--layouts", nargs="+", default=["2048", "8x1024"],
                        help="file sizes in MiB (e.g. 4096, 8x1024) or mixed:COUNT:MIN_KIB:MAX_KIB")
    parser.add_argument("--torrents", type=int, default=1, help="number of concurrent torrents per trial")
    parser.add_argument("--piece", type=int, default=4096, help="piece size in KiB")
    parser.add_argument("--peers", type=int, nargs="+", default=[1, 8, 32])
    parser.add_argument("--sources", type=int, default=0, help="peers holding each piece (default: all of them)")
    parser.add_argument("--rate", default="0", help="upload limit in MiB/s, or COUNTxRATE list matching --peers")
    parser.add_argument("--reqq", type=int, help="advertise a BEP 10 request queue (default: no extensions)")
    parser.add_argument("--clients", nargs="+", default=["bloodtorrent", "rqbit"])
    parser.add_argument("--build", action="append", default=[], metavar="NAME=PATH", help="another bt binary to compare")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--rest", type=float, default=1)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--out", type=Path, default=BUILD, help="where to download to, such as /dev/shm to leave out the disk")
    parser.add_argument("--profile", default="loopback")
    parser.add_argument("--trials", type=Path, help="append every trial to this CSV")
    args = parser.parse_args()
    if args.reqq is not None:
        if not 0 <= args.reqq < 2**32:
            parser.error("--reqq must fit in a u32")
        args.profile += f"-reqq{args.reqq}"
    for build in args.build:
        name, _, path = build.partition("=")
        CLIENTS[name] = Path(path).resolve()
    main(args)

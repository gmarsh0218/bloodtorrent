"""Large downloads from a native loopback swarm (src/bin/swarm-peers.rs), saved per trial.

complete_s  launch until every piece is verified and handed to the system
exit_s      launch until the client has exited
durable_s   launch until the files are on disk: after the client exits, the driver syncs them, so a client
            that never syncs is held to the same end state as one that does

large.sh runs this under latency and loss."""

import argparse
import csv
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BUILD = Path("target/bench")
SWARM = BUILD / "release/swarm-peers"
FIELDS = ["profile", "round", "client", "layout", "piece_kib", "peers", "sources", "rate", "ok", "complete_s", "exit_s",
          "durable_s", "cpu_s", "peak_mib", "repeat_mib", "used_peers"]
CLIENTS = {"bloodtorrent": BUILD / "bt", "rqbit": BUILD / "release/rqbit-download"}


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


def trial(name, args, layout, peers, torrent):
    serve = [SWARM, "serve", layout, str(args.piece), torrent, str(peers), str(args.sources or peers), str(args.rate)]
    if args.reqq is not None:
        serve.append(str(args.reqq))
    swarm = subprocess.Popen(serve, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    dest = Path(tempfile.mkdtemp(dir=args.out))
    try:
        endpoints = swarm.stdout.readline().split()
        start = time.monotonic()
        proc = subprocess.Popen(command(name, torrent, dest, endpoints), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                text=True)
        killer = threading.Timer(args.timeout, proc.kill)
        killer.start()
        peak, complete, log, done = [0], [None], [], threading.Event()
        threads = [threading.Thread(target=peak_rss, args=(proc.pid, peak, done)),
                   threading.Thread(target=watch, args=(proc.stderr, complete, log))]
        for t in threads:
            t.start()
        _, status, usage = os.wait4(proc.pid, 0)
        exited = time.monotonic()
        proc.returncode = os.waitstatus_to_exitcode(status)
        killer.cancel()
        done.set()
        for path in dest.rglob("*"):
            if path.is_file():
                fd = os.open(path, os.O_RDONLY)
                os.fsync(fd)
                os.close(fd)
        durable = time.monotonic()
        for t in threads:
            t.join()
        sent, repeat, _, _, used = map(int, swarm.communicate("")[0].split())
        if proc.returncode or complete[0] is None:
            raise RuntimeError(f"{name} exited with {proc.returncode}: {''.join(log)[-1500:]}")
        subprocess.run([SWARM, "verify", layout, dest], check=True)
        return {"complete_s": complete[0] - start, "exit_s": exited - start, "durable_s": durable - start,
                "cpu_s": usage.ru_utime + usage.ru_stime, "peak_mib": peak[0], "repeat_mib": repeat / 2**20, "used_peers": used}
    finally:
        swarm.kill()
        swarm.wait()
        shutil.rmtree(dest)


def main(args):
    new = args.trials and not args.trials.exists()
    out = args.trials.open("a", newline="") if args.trials else open(os.devnull, "w")
    writer = csv.DictWriter(out, FIELDS)
    if new:
        writer.writeheader()
    print(f"{'layout':>10} {'peers':>5} {'client':>13}  complete   exit  durable    CPU s  peak MiB  repeat MiB")
    failed = False
    for layout in args.layouts:
        size = sum(int(c or 1) * float(s) for c, _, s in (p.rpartition("x") for p in layout.split(",")))
        torrent = BUILD / f"large-{layout}-{args.piece}.torrent"
        if not torrent.with_suffix(".hash").exists():
            subprocess.run([SWARM, "make", layout, str(args.piece), torrent], check=True)
        for peers in args.peers:
            results = {name: [] for name in args.clients}
            for i in range(args.rounds):
                turn = i % len(args.clients)
                for name in args.clients[turn:] + args.clients[:turn]:
                    # Leave nothing of the last trial for this one to pay for.
                    os.sync()
                    time.sleep(args.rest)
                    row = {"profile": args.profile, "round": i, "client": name, "layout": layout, "piece_kib": args.piece,
                           "peers": peers, "sources": args.sources or peers, "rate": args.rate, "ok": 0}
                    try:
                        result = trial(name, args, layout, peers, torrent)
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
                    speeds = " ".join(f"{size / mid[k]:8.0f}" for k in ("complete_s", "exit_s", "durable_s"))
                    print(f"{layout:>10} {peers:5} {name:>13} {speeds} {mid['cpu_s']:8.2f} {mid['peak_mib']:9.1f} "
                          f"{mid['repeat_mib']:11.1f}", flush=True)
    sys.exit(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--layouts", nargs="+", default=["2048", "8x1024"], help="file sizes in MiB, such as 4096 or 8x1024")
    parser.add_argument("--piece", type=int, default=4096, help="piece size in KiB")
    parser.add_argument("--peers", type=int, nargs="+", default=[1, 8, 32])
    parser.add_argument("--sources", type=int, default=0, help="peers holding each piece (default: all of them)")
    parser.add_argument("--rate", type=float, default=0, help="upload limit of each connection in MiB/s")
    parser.add_argument("--reqq", type=int, help="advertise a BEP 10 request queue (default: no extensions)")
    parser.add_argument("--clients", nargs="+", default=list(CLIENTS))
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

"""Linux loopback swarm. Each peer owns every Nth piece of a private v1 torrent.

--sources gives each piece to several neighbouring peers instead of one."""

import argparse
import asyncio
import csv
import hashlib
import json
import os
import random
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path

import libtorrent as lt

PIECE = 256 * 1024
MIB = 1024 * 1024
BUILD = Path("target/bench")
CLIENTS = {
    "bloodtorrent": [BUILD / "bt"],
    "libtorrent": [BUILD / "lt-download"],
    "rqbit": [BUILD / "release/rqbit-download"],
    "lt-python": [sys.executable, "benchmarks/network/client.py"],
}
# Addresses here never answer; swarm.sh drops their packets.
DEAD = "127.1.0."
MEASURES = ["send_mib_s", "total_mib_s", "peak_mib", "overlap"]
MILESTONES = ["last_accept_s", "first_piece_s", "p90_s", "repeat_mib"]
COUNTERS = ["drops", "retrans", "backlog"]
FIELDS = ["profile", "round", "client", "peers", "ok", "elapsed_s", *MEASURES, *MILESTONES, *COUNTERS,
          "complete_s", "exit_s", "durable_s"]
HEADER = b"\x13BitTorrent protocol"


def fixture(payload, path):
    pieces = b"".join(hashlib.sha1(payload[i:i + PIECE]).digest()
                      for i in range(0, len(payload), PIECE))
    info = {b"name": b"bench.bin", b"length": len(payload), b"private": 1,
            b"piece length": PIECE, b"pieces": pieces}
    path.write_bytes(lt.bencode({b"info": info}))
    return hashlib.sha1(lt.bencode(info)).digest()


class Peer:
    def __init__(self, index, count, sources, data, digest, leaves_after=None):
        self.index, self.count, self.sources = index, count, sources
        self.data, self.digest = data, digest
        # Blocks to send before going away for good.
        self.leaves_after = leaves_after
        self.accepted = self.first = self.last = None
        self.sent = []
        self.errors = []
        bits = bytearray((len(data) // PIECE + 7) // 8)
        for i in range(len(data) // PIECE):
            if self.owns(i):
                bits[i // 8] |= 128 >> (i % 8)
        self.bitfield = struct.pack(">IB", 1 + len(bits), 5) + bits

    def owns(self, piece):
        return (self.index - piece) % self.count < self.sources

    def gone(self):
        return self.leaves_after is not None and len(self.sent) >= self.leaves_after

    async def serve(self, reader, writer):
        if self.gone():
            writer.close()
            return
        if self.accepted is None:
            self.accepted = time.monotonic()
        try:
            handshake = await reader.readexactly(68)
            if handshake[:20] != HEADER or handshake[28:48] != self.digest:
                raise ValueError("bad handshake")
            writer.write(HEADER + bytes(8) + self.digest + f"-BN0001-{self.index:012}".encode())
            writer.write(self.bitfield + struct.pack(">IB", 1, 1))
            while True:
                size, = struct.unpack(">I", await reader.readexactly(4))
                if size > 65536:
                    raise ValueError("oversized message")
                msg = await reader.readexactly(size)
                if msg[:1] != b"\x06":
                    continue
                piece, offset, length = struct.unpack(">III", msg[1:])
                if (not self.owns(piece) or piece >= len(self.data) // PIECE
                        or not 0 < length <= 16384 or offset + length > PIECE):
                    raise ValueError("invalid block request")
                if self.first is None:
                    self.first = time.monotonic()
                start = piece * PIECE + offset
                writer.write(struct.pack(">IBII", 9 + length, 7, piece, offset))
                writer.write(self.data[start:start + length])
                await writer.drain()
                self.last = time.monotonic()
                self.sent.append((self.last, piece, offset, length))
                if self.gone():
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as exc:
            self.errors.append(exc)
        finally:
            writer.close()


BLOOD = {"bloodtorrent"}
UTP = False


def command(name, torrent, dest, endpoints):
    if name in BLOOD:
        peers = [arg for endpoint in endpoints for arg in ("--peer", endpoint)]
        # Nothing may outlive a trial or leave this machine. The peers here speak only TCP.
        alone = [*([] if UTP else ["--no-utp"]), "--no-dht", "--no-lan", "--no-map", "--no-resume"]
        return [*CLIENTS[name], *alone, "--no-seed", "-p", "0", "-o", dest, *peers, torrent]
    return [*CLIENTS[name], torrent, dest, *endpoints]


async def watch(pipe, log, start):
    """Time the first completion report, if the worker provides one."""
    complete = None
    async for line in pipe:
        if complete is None and line.startswith((b"seeding ", b"complete\n")):
            complete = time.monotonic() - start
        log.write(line)
    return complete


async def monitor(proc):
    peak = 0
    status = Path(f"/proc/{proc.pid}/status")
    while proc.returncode is None:
        try:
            for line in status.read_text().splitlines():
                if line.startswith("VmHWM:"):
                    peak = max(peak, int(line.split()[1]))
        except (FileNotFoundError, ProcessLookupError):
            break
        await asyncio.sleep(0.005)
    return peak / 1024


def milestones(peers, size, start):
    """Seconds from launch until the last accept, first whole piece sent and 90% sent, and MiB sent twice."""
    seen, pieces, first, p90, unique, repeat = set(), {}, None, None, 0, 0
    for at, piece, offset, length in sorted(block for peer in peers for block in peer.sent):
        if (piece, offset) in seen:
            repeat += length
            continue
        seen.add((piece, offset))
        unique += length
        pieces[piece] = pieces.get(piece, 0) + length
        if first is None and pieces[piece] == PIECE:
            first = at - start
        if p90 is None and unique >= size * 0.9:
            p90 = at - start
    accepted = [peer.accepted for peer in peers if peer.accepted]
    return max(accepted) - start, first, p90, repeat / MIB


async def trial(name, count, sources, dead, depart, payload, torrent, digest, timeout):
    # Every fourth peer leaves halfway through its share, so its neighbours must have those pieces too.
    half = max(1, len(payload) // 16384 // count // 2)
    peers = [Peer(i, count, sources, payload, digest, half if depart and i % 4 == 0 else None) for i in range(count)]
    async with AsyncExitStack() as stack:
        endpoints = []
        for peer in peers:
            host = f"127.0.0.{peer.index + 1}"
            server = await asyncio.start_server(peer.serve, host, 0)
            await stack.enter_async_context(server)
            endpoints.append(f"{host}:{server.sockets[0].getsockname()[1]}")
        endpoints = [f"{DEAD}{i + 1}:6881" for i in range(dead)] + endpoints
        dest = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=BUILD)))
        log = stack.enter_context(tempfile.TemporaryFile())
        start = time.monotonic()
        proc = await asyncio.create_subprocess_exec(*command(name, torrent, dest, endpoints),
                                                    stdout=log, stderr=asyncio.subprocess.PIPE)
        report = asyncio.create_task(watch(proc.stderr, log, start))
        memory = asyncio.create_task(monitor(proc))
        try:
            await asyncio.wait_for(proc.wait(), timeout)
            elapsed = time.monotonic() - start
            if not proc.returncode:
                with (dest / "bench.bin").open("rb") as file:
                    os.fsync(file.fileno())
                durable = time.monotonic() - start
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            complete = await report
            peak = await memory
            if proc.returncode:
                log.seek(0)
                print(log.read().decode(errors="replace")[-1500:], file=sys.stderr)
        for peer in peers:
            if peer.errors:
                raise peer.errors[0]
            if peer.last is None and sources == 1:
                raise RuntimeError(f"{name} did not use peer {peer.index}")
        if proc.returncode or not peak or (dest / "bench.bin").read_bytes() != payload:
            raise RuntimeError(f"{name} failed download or memory check")
        if complete is None and (name in BLOOD or name == "rqbit"):
            raise RuntimeError(f"{name} did not report completion")
        used = [p for p in peers if p.last]
        overlap = max(sum(p.first <= t <= p.last for p in used) for t in
                      (p.first for p in used))
        active = max(p.last for p in used) - min(p.first for p in used)
        mib = len(payload) / MIB
        times = dict(zip(MILESTONES, milestones(peers, len(payload), start)))
        times.update(elapsed_s=elapsed, complete_s=complete, exit_s=elapsed, durable_s=durable)
        return (mib / active, mib / elapsed, peak, overlap), times


def counters():
    output = subprocess.check_output(["tc", "-s", "-j", "qdisc", "show", "dev", "lo"])
    drops = sum(q["drops"] for q in json.loads(output) if q["kind"] == "netem")
    tcp = [line.split() for line in Path("/proc/net/snmp").read_text().splitlines()
           if line.startswith("Tcp:")]
    # Packets the host's receive queue had no room for, in every namespace.
    backlog = sum(int(line.split()[1], 16) for line in Path("/proc/net/softnet_stat").read_text().splitlines())
    return drops, int(tcp[1][tcp[0].index("RetransSegs")]), backlog


def record(path, row):
    new = not path.exists()
    with path.open("a", newline="") as out:
        writer = csv.DictWriter(out, FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({key: f"{value:.4f}" if isinstance(value, float) else value for key, value in row.items()})


async def main(args):
    # In parts, since one call cannot make 256 MiB.
    rng = random.Random(2026)
    payload = b"".join(rng.randbytes(min(64, args.mib - at) * MIB) for at in range(0, args.mib, 64))
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        torrent = Path(tmp) / "bench.torrent"
        digest = fixture(payload, torrent)
        extra = "    drops  retrans  backlog" if args.netem_stats else ""
        print("client         peers  send MiB/s   exit MiB/s   peak MiB   overlap  complete_s  exit_s  durable_s" + extra, flush=True)
        for n in args.peers:
            results = {name: [] for name in args.clients}
            timings = {name: [] for name in args.clients}
            for i in range(args.rounds):
                offset = i % len(args.clients)
                for name in args.clients[offset:] + args.clients[:offset]:
                    if args.netem_stats:
                        before = counters()
                    row = {"profile": args.profile, "round": i, "client": name, "peers": n, "ok": 0}
                    try:
                        result, times = await trial(name, n, min(args.sources, n), args.dead, args.depart, payload, torrent,
                                                    digest, args.timeout)
                    except (RuntimeError, asyncio.TimeoutError) as exc:
                        if not args.trials:
                            raise
                        # A comparison counts failures instead of losing the trials around them.
                        print(f"{name} failed: {exc!r}", file=sys.stderr, flush=True)
                        record(args.trials, row)
                        continue
                    if args.netem_stats:
                        result += tuple(end - start for start, end in zip(before, counters()))
                    results[name].append(result)
                    timings[name].append(times)
                    if args.trials:
                        record(args.trials, row | {"ok": 1} | dict(zip(MEASURES + COUNTERS, result)) | times)
            for name, samples in results.items():
                if not samples:
                    continue
                send, rate, rss, overlap, *stats = map(statistics.median, zip(*samples))
                reports = [t["complete_s"] for t in timings[name] if t["complete_s"] is not None]
                complete = f"{statistics.median(reports):.3f}" if reports else "-"
                elapsed = statistics.median(t["exit_s"] for t in timings[name])
                durable = statistics.median(t["durable_s"] for t in timings[name])
                extra = f"{complete:>12} {elapsed:7.3f} {durable:10.3f}" + "".join(f"{stat:9g}" for stat in stats)
                print(f"{name:14} {n:5} {send:11.2f} {rate:12.2f} {rss:10.2f} {overlap:9g}{extra}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--netem-stats", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--build", action="append", default=[], metavar="NAME=PATH",
                        help="add another bt binary to compare")
    parser.add_argument("--clients", nargs="+", default=list(CLIENTS))
    parser.add_argument("--sources", type=int, default=1, help="peers holding each piece")
    parser.add_argument("--dead", type=int, default=0, help="unreachable addresses listed first (swarm.sh only)")
    parser.add_argument("--depart", action="store_true", help="every fourth peer leaves halfway through (needs --sources 2)")
    parser.add_argument("--utp", action="store_true", help="leave uTP on in Bloodtorrent, though no peer answers it")
    parser.add_argument("--trials", type=Path, help="append every trial to this CSV")
    parser.add_argument("--profile", default="loopback", help="label for --trials")
    parser.add_argument("--peers", type=int, nargs="+", default=[1, 4, 16])
    parser.add_argument("--mib", type=int, default=128)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    if args.trials and args.trials.exists():
        with args.trials.open(newline="") as file:
            if next(csv.reader(file), None) != FIELDS:
                parser.error("incompatible trials header, use a fresh CSV path")
    UTP = args.utp
    if args.depart and args.sources < 2:
        parser.error("--depart needs --sources 2 or more")
    for build in args.build:
        name, _, path = build.partition("=")
        CLIENTS[name] = [Path(path).resolve()]
        BLOOD.add(name)
    if unknown := [name for name in args.clients if name not in CLIENTS]:
        parser.error(f"unknown clients: {', '.join(unknown)}")
    if min(args.rounds, args.timeout, args.mib, args.sources) < 1 or not 0 <= args.dead <= 254 or not all(
            1 <= n <= min(254, args.mib * MIB // PIECE) for n in args.peers):
        parser.error("use positive parameters and at most one peer per piece (max 254)")
    asyncio.run(main(args))

"""Generate shared fixtures, validate each batch and report median timings."""

import argparse
import csv
import hashlib
import statistics
import subprocess
import sys
from pathlib import Path

from corpus import codec_fixtures, distros

BUILD = Path("target/bench")
WORKERS = {
    "bloodtorrent": [BUILD / "btbench"],
    "libtorrent": [BUILD / "ltbench"],
    "rqbit": [BUILD / "release/rqbit-bench"],
    "lt-python": [sys.executable, "benchmarks/python_worker.py", "libtorrent"],
    "bencodepy": [sys.executable, "benchmarks/python_worker.py", "bencodepy"],
}
MODES = {
    "hash": ["bloodtorrent", "libtorrent", "rqbit"],
    "parse": ["bloodtorrent", "libtorrent", "rqbit", "lt-python"],
}


def checksum(data):
    return sum(i * b for i, b in enumerate(hashlib.sha1(data).digest(), 1))


def fixtures(suite):
    if suite in ("all", "distros"):
        for label, data, info, files, pieces in distros(BUILD / "corpus"):
            yield label, "decode", data, len(data)
            yield label, "parse", data, checksum(info) + files + pieces
    if suite == "distros":
        return
    yield from codec_fixtures(BUILD / "corpus")
    for size in (16, 256, 1024):
        data = bytes(range(256)) * (size * 4)
        yield f"{size} KiB", "hash", data, checksum(data)

    for files, pieces in [(1, 64), (1, 16384), (1000, 1000)]:
        if files == 1:
            layout = f"6:lengthi{pieces * 262144}e".encode()
        else:
            entries = b"".join(
                f"d6:lengthi262144e4:pathl8:{i:04}.binee".encode()
                for i in range(files)
            )
            layout = b"5:filesl" + entries + b"e"
        hashes = b"".join(hashlib.sha1(str(i).encode()).digest() for i in range(pieces))
        info = (b"d" + layout + b"4:name5:bench12:piece lengthi262144e6:pieces"
                + str(len(hashes)).encode() + b":" + hashes + b"e")
        data = b"d4:info" + info + b"e"
        expected = checksum(info) + files + len(hashes)
        yield f"{files} file(s), {pieces} pieces", "parse", data, expected


def batch(worker, mode, path, count, expected):
    output = subprocess.check_output([*worker, mode, path, str(count)], timeout=60)
    elapsed, result = map(int, output.split())
    if result != count * expected or elapsed <= 0:
        raise ValueError(f"{worker} {path}: got {elapsed} ns, checksum {result}, "
                         f"expected {count * expected}")
    return elapsed


def calibrate(worker, mode, path, expected):
    count = 1
    while True:
        elapsed = batch(worker, mode, path, count, expected)
        if elapsed >= 3_000_000:
            return max(1, round(count * 50_000_000 / elapsed))
        count *= 5


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true", help="check each worker once without reporting timings")
    parser.add_argument("--suite", choices=("all", "distros", "core"), default="all",
                        help="core runs BencodePy, Bento and the synthetic metadata and hash tests")
    parser.add_argument("--build", action="append", default=[], metavar="NAME=PATH", help="add another btbench binary to compare")
    parser.add_argument("--csv", type=Path, help="write every batch to this file")
    args = parser.parse_args()
    rows = []
    for build in args.build:
        name, _, path = build.partition("=")
        WORKERS[name] = [Path(path).resolve()]
        for names in MODES.values():
            names.append(name)
    print(f"{'Workload':32} {'Unit':>7}", *(f"{name:>14}" for name in WORKERS))
    for label, mode, data, expected in fixtures(args.suite):
        path = BUILD / f"{mode}-{len(data)}.bin"
        path.write_bytes(data)
        names = MODES.get(mode, list(WORKERS))
        if args.smoke:
            for k in names:
                batch(WORKERS[k], mode, path, 1, expected)
            print(mode, label, "ok", flush=True)
            continue
        counts = {k: calibrate(WORKERS[k], mode, path, expected) for k in names}
        samples = {k: [] for k in names}
        for i in range(5):
            offset = i % len(names)
            for k in names[offset:] + names[:offset]:
                elapsed = batch(WORKERS[k], mode, path, counts[k], expected)
                samples[k].append(elapsed / counts[k])
        unit = "MiB/s" if mode == "hash" else "us/op"
        values = {}
        for k in names:
            batches = [len(data) * 1e9 / (2**20 * ns) if mode == "hash" else ns / 1000 for ns in samples[k]]
            values[k] = f"{statistics.median(batches):14.2f}"
            rows += [[mode, label, k, unit, i, f"{value:.5g}"] for i, value in enumerate(batches)]
        print(f"{mode + ' ' + label:32} {unit:>7}", *(values.get(k, f"{'-':>14}") for k in WORKERS), flush=True)
    if args.csv:
        with args.csv.open("w", newline="") as out:
            csv.writer(out).writerows([["suite", "input", "client", "unit", "round", "value"], *rows])


if __name__ == "__main__":
    main()

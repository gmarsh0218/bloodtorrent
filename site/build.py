"""Turn benchmarks/results/ into the static website. Usage: python3 site/build.py [OUT] (default target/site)

Each folder in benchmarks/results/ is one Blood version, as benchmarks/record.sh writes it.
REPO_URL adds links to the source, for when the repository is public."""

import csv
import json
import os
import random
import shutil
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "benchmarks/results"
OURS = "bloodtorrent"
OLD = "blood-"
SUITES = ["parse", "decode", "encode", "hash"]
# What the page shows of each download, by the column it comes from.
FIELDS = {"disk": "durable_s", "verified": "complete_s", "memory": "peak_mib"}
SUITES += [f"{network}_{field}" for network in ("loopback", "wan") for field in FIELDS]
# How the drivers name an input, and how the page does.
LABELS = {
    "0ms-0%-2gbit": "no delay",
    "40ms-0%-2gbit": "40 ms",
    "40ms-0.5%-2gbit": "40 ms, 0.5% loss",
    "100ms-0.5%-2gbit": "100 ms, 0.5% loss",
    "mixed-2gbit": "mixed paths",
    "1": "1 peer", "4": "4 peers", "16": "16 peers",
    "1 file(s), 64 pieces": "64 pieces",
    "1 file(s), 16384 pieces": "16,384 pieces",
    "1000 file(s), 1000 pieces": "1,000 files",
}


def number(version):
    return [int(n) for n in version.split(".")]


def ratio(ours, theirs, higher_is_better):
    """How many times better ours is. Above 1 is a win."""
    return ours / theirs if higher_is_better else theirs / ours


def compare(ours, theirs, higher):
    """The ratio of medians, and whether a 95% bootstrap interval of the paired rounds includes a tie."""
    rng = random.Random(1)
    pairs = [ratio(ours[i], theirs[i], higher) for i in ours if i in theirs]
    draws = sorted(statistics.median(rng.choices(pairs, k=len(pairs))) for _ in range(2000))
    return {"ratio": ratio(statistics.median(ours.values()), statistics.median(theirs.values()), higher),
            "even": draws[49] <= 1 <= draws[1949]}


def samples(folder):
    """{suite: {input: {client: {round: value}}}}, and the number of downloads that failed."""
    suites = {name: defaultdict(lambda: defaultdict(dict)) for name in SUITES}
    failed = 0
    for row in csv.DictReader((folder / "library.csv").open(newline="")):
        suites[row["suite"]][row["input"]][row["client"]][int(row["round"])] = float(row["value"])
    for name, key in [("loopback", "peers"), ("wan", "profile")]:
        file = folder / f"{name}.csv"
        for row in csv.DictReader(file.open(newline="")) if file.exists() else []:
            if row["ok"] != "1":
                failed += 1
                continue
            for field, column in FIELDS.items():
                if row[column]:  # libtorrent does not report completion
                    suites[f"{name}_{field}"][row[key]][row["client"]][int(row["round"])] = float(row[column])
    return suites, failed


def rows(inputs, higher, rivals):
    """One suite, with only the clients that `rivals` accepts next to ours."""
    out = []
    for name, clients in inputs.items():
        others = {rivals(client): rounds for client, rounds in clients.items() if client != OURS and rivals(client)}
        medians = {client: statistics.median(rounds.values()) for client, rounds in {OURS: clients[OURS], **others}.items()}
        versus = {client: compare(clients[OURS], rounds, higher) for client, rounds in others.items()}
        out.append({"input": LABELS.get(name, name), "clients": medians, "versus": versus})
    return out


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "target/site"
    versions = []
    for folder in sorted((p for p in RESULTS.iterdir() if p.is_dir()), key=lambda p: number(p.name)):
        suites, failed = samples(folder)
        clients = next(iter(suites["parse"].values()))
        # Builds with an older Blood that took turns with this one.
        old = sorted((c.removeprefix(OLD) for c in clients if c.startswith(OLD)), key=number, reverse=True)
        versions.insert(0, {
            **json.loads((folder / "meta.json").read_text()), "failed": failed,
            "suites": {suite: rows(inputs, suite == "hash", lambda c: None if c.startswith(OLD) else c)
                       for suite, inputs in suites.items()},
            "older": {v: {suite: rows(inputs, suite == "hash", lambda c: v if c == OLD + v else None)
                          for suite, inputs in suites.items()} for v in old},
        })

    data = json.dumps({"versions": versions, "repo": os.environ.get("REPO_URL", "")},
                      separators=(",", ":")).replace("<", "\\u003c")
    shutil.copytree(ROOT / "site", out, dirs_exist_ok=True, ignore=shutil.ignore_patterns("build.py", "__pycache__"))
    shutil.copytree(RESULTS, out / "results", dirs_exist_ok=True)
    page = (ROOT / "site/index.html").read_text()
    assert page.count("{{DATA}}") == 1
    (out / "index.html").write_text(page.replace("{{DATA}}", data))
    print(f"built {out} with Blood {', '.join(v['blood'] for v in versions)}")


if __name__ == "__main__":
    main()

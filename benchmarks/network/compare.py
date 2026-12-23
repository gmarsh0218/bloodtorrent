"""Paired comparison of two clients from run.py --trials, with bootstrap 95% intervals."""

import argparse
import csv
import random
from statistics import median

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("trials")
parser.add_argument("client")
parser.add_argument("rival")
args = parser.parse_args()

groups = {}
with open(args.trials, newline="") as file:
    for row in csv.DictReader(file):
        rounds = groups.setdefault((row["profile"], row["peers"]), {})
        rounds.setdefault(row["round"], {})[row["client"]] = row

rng = random.Random(1)
print("profile        peers pairs failed  MiB/s        speed ratio (95% CI)  peak MiB       p90 s")
for (profile, peers), rounds in groups.items():
    pairs = [(r[args.client], r[args.rival]) for r in rounds.values() if args.client in r and args.rival in r]
    failed = "/".join(str(sum(p[side]["ok"] == "0" for p in pairs)) for side in (0, 1))
    good = [p for p in pairs if p[0]["ok"] == p[1]["ok"] == "1"]
    if not good:
        continue
    ratios = [float(b["elapsed_s"]) / float(a["elapsed_s"]) for a, b in good]
    boot = sorted(median(rng.choices(ratios, k=len(ratios))) for _ in range(10000))
    mid = {key: "/".join(f"{median(float(p[side][key]) for p in good):.2f}" for side in (0, 1))
           for key in ("total_mib_s", "peak_mib", "p90_s")}
    print(f"{profile:14} {peers:>5} {len(good):5} {failed:>6}  {mid['total_mib_s']:14}"
          f"{median(ratios):.3f} ({boot[250]:.3f}-{boot[9749]:.3f})  {mid['peak_mib']:14} {mid['p90_s']}")

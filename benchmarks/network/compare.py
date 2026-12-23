"""Paired comparison of two clients from run.py --trials, with bootstrap 95% intervals."""

import argparse
import csv
import random
from statistics import median

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("trials")
parser.add_argument("client")
parser.add_argument("rival")
parser.add_argument("--metric", choices=["complete_s", "exit_s", "durable_s", "elapsed_s"],
                    help="launch to completion report, exit (also elapsed_s), or driver fsync (default when available)")
args = parser.parse_args()

groups = {}
with open(args.trials, newline="") as file:
    reader = csv.DictReader(file)
    fields = reader.fieldnames or []
    metric = args.metric or ("durable_s" if "durable_s" in fields else "elapsed_s")
    if metric not in fields:
        parser.error(f"missing {metric} in {args.trials}")
    for row in reader:
        rounds = groups.setdefault((row["profile"], row["peers"]), {})
        rounds.setdefault(row["round"], {})[row["client"]] = row

rng = random.Random(1)
print(f"profile        peers pairs failed  {metric:14}speed ratio (95% CI)  peak MiB       p90 s")
for (profile, peers), rounds in groups.items():
    pairs = [(r[args.client], r[args.rival]) for r in rounds.values() if args.client in r and args.rival in r]
    failed = "/".join(str(sum(p[side]["ok"] == "0" for p in pairs)) for side in (0, 1))
    good = [p for p in pairs if p[0]["ok"] == p[1]["ok"] == "1"]
    if not good:
        continue
    if any(not r[metric] for pair in good for r in pair):
        parser.error(f"missing {metric} for {args.client} or {args.rival} in {profile}")
    ratios = [float(b[metric]) / float(a[metric]) for a, b in good]
    boot = sorted(median(rng.choices(ratios, k=len(ratios))) for _ in range(10000))
    mid = {key: "/".join(f"{median(float(p[side][key]) for p in good):.3f}" for side in (0, 1))
           for key in (metric, "peak_mib", "p90_s")}
    print(f"{profile:14} {peers:>5} {len(good):5} {failed:>6}  {mid[metric]:14}"
          f"{median(ratios):.3f} ({boot[250]:.3f}-{boot[9749]:.3f})  {mid['peak_mib']:14} {mid['p90_s']}")

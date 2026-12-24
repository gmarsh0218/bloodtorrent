#!/bin/sh
# Measures this toolchain's build against the other clients and saves every number for the website.
# Run it on an otherwise idle machine, then commit benchmarks/results/<version>/.
#
# Usage: benchmarks/record.sh [OLD_VERSION=OLD_BUILDS]...
# OLD_BUILDS is a target/bench folder with the bt and btbench of an earlier version. They take turns
# with the new build, since two runs at different times also differ by the state of the machine.
set -eu
cd "$(dirname "$0")/.."
version=$(blood --version | cut -d' ' -f2)
out=benchmarks/results/$version
if [ -e "$out" ]; then
    echo "$out exists; move it away to measure $version again" >&2
    exit 1
fi
library= network= clients="bloodtorrent libtorrent rqbit lt-python"
for old in "$@"; do
    library="$library --build blood-${old%%=*}=${old#*=}/btbench"
    network="$network --build blood-${old%%=*}=${old#*=}/bt"
    clients="$clients blood-${old%%=*}"
done
mkdir -p "$out"
benchmarks/run.sh $library --csv "$out/library.csv"
benchmarks/network/run.sh $network --clients $clients --rounds 10 --trials "$out/loopback.csv"
benchmarks/network/swarm.sh --rate 2gbit $network --clients $clients --rounds 10 --trials "$out/wan.csv"
python3 - "$version" "$(git rev-parse --short HEAD)" "$(clang --version | head -1)" > "$out/meta.json" <<'PY'
import datetime, json, re, sys
cpu = re.search(r"model name\s*: (.*)", open("/proc/cpuinfo").read())[1].strip()
version, commit, clang = sys.argv[1:]
print(json.dumps({"blood": version, "date": str(datetime.date.today()), "commit": commit, "cpu": cpu,
                  "clang": re.search(r"[\d.]+", clang)[0]}, indent=2))
PY
echo "saved $out"

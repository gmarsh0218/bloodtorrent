#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
mkdir -p target/bench
blood build bt.main --release -o target/bench/bt
${CXX:-c++} -std=c++17 -O3 -DNDEBUG benchmarks/network/client.cpp \
    $(pkg-config --cflags --libs libtorrent-rasterbar) -o target/bench/lt-download
cargo build --locked --release --manifest-path benchmarks/network/Cargo.toml --target-dir target/bench
if [ "${1:-}" = "--swarm" ]; then
    shift
    exec benchmarks/network/swarm.sh "$@"
fi
exec python3 benchmarks/network/run.py "$@"

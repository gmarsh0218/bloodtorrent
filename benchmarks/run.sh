#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p target/bench
blood build btbench.main --release -o target/bench/btbench
${CXX:-c++} -std=c++17 -O3 -DNDEBUG benchmarks/libtorrent.cpp \
    $(pkg-config --cflags --libs libtorrent-rasterbar) -o target/bench/ltbench
cargo build --locked --release --manifest-path benchmarks/Cargo.toml --target-dir target/bench
python3 -m venv --system-site-packages target/bench/venv
target/bench/venv/bin/python -m pip install --disable-pip-version-check -q bencodepy==0.9.5
exec target/bench/venv/bin/python -B benchmarks/run.py "$@"

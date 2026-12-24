<img src="assets/icon.svg" width="64" height="64" alt="">

# bloodtorrent

Created in [T3 Code](https://t3.codes).

A BitTorrent client written in [Blood](https://github.com/anomalyco/blood). It downloads and seeds v1,
v2 and hybrid torrents from `.torrent` files and magnet links, over TCP and uTP, encrypted or not. It
finds peers through HTTP, HTTPS and UDP trackers, the DHT, peer exchange and the local network, and can
download from web seeds. The [outline](OUTLINE.md) has the design, the checklist and what is left out.

Blood is pre-alpha, so treat this as an experiment, not as software to trust with hostile input.

## Use

Needs Linux, Blood v0.0.21, Clang 16 or newer, and OpenSSL 3 with its headers (`libssl-dev`).

```sh
blood pkg fetch
blood build bt.main -o target/bt
target/bt -o downloads some.torrent   # downloads, then seeds until Ctrl-C
target/bt -o downloads 'magnet:?xt=urn:btih:...'
target/bt --help

blood build bt.tui.main -o target/bt-tui
target/bt-tui -o downloads            # many torrents in a terminal; press ? for the keys
```

Progress is remembered between runs. A file whose size or date has changed since is checked again, and
only the pieces that are damaged are fetched.

## Test

```sh
blood check && blood lint && blood test
tools/interop.sh   # transfers to and from Transmission and libtorrent; its first lines say what it needs
bash tools/bench.sh   # speed and CPU use over loopback
```

## Benchmarks

**[See the results by Blood version](https://gmarsh0218.github.io/bloodtorrent/)**, next to clients in Rust, C++ and Python.

[Run the benchmarks and see results](benchmarks/README.md) for bencode, v1 metadata
parsing and piece hashing against libtorrent-rasterbar (C++ and Python), rqbit
(Rust) and BencodePy (Python).

[Loopback download benchmarks](benchmarks/network/README.md) compare TCP
throughput, peak memory and concurrent peer handling across four clients.
[WAN emulation](benchmarks/network/SWARM.md) adds 64 peers, latency and TCP packet loss.

[Optimizing Bloodtorrent against rqbit](benchmarks/network/OPTIMIZATION.md)
covers the measured bottlenecks, what was changed and the results.

## License

[MIT](LICENSE). The website's fonts in `site/fonts/` are under the SIL Open Font License.

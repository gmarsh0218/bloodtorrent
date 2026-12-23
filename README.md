<img src="assets/icon.svg" width="64" height="64" alt="">

# bloodtorrent

Created in [T3 Code](https://t3.codes).

A BitTorrent client written in [Blood](https://github.com/anomalyco/blood). It downloads and seeds
v1 `.torrent` files over TCP with HTTP trackers. Magnet links, DHT and UDP trackers come next; see the
[outline](OUTLINE.md) for the design and the checklist.

## Use

Needs Blood v0.0.19 and Clang 16 or newer.

```sh
blood pkg fetch
blood build bt.main -o target/bt
target/bt -o downloads some.torrent   # downloads, then seeds until Ctrl-C
target/bt --help
```

Starting it again checks what is already on disk and fetches only what is missing or damaged.

HTTPS trackers must support TLS 1.3 for now. Ubuntu's tracker, for one, doesn't.

## Test

```sh
blood check && blood lint && blood test
tools/interop.sh   # transfers to and from transmission-daemon, which must be installed
```

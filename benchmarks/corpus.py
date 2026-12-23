"""BencodePy samples and deterministic equivalents of Bento's synthetic data."""

import hashlib
import random
import urllib.request

import libtorrent as lt

SOURCE = ("https://raw.githubusercontent.com/eweast/BencodePy/"
          "a9c145bd087c61dd8fb28a9dfad46d085c8b8290/tests/torrent%20meta%20testing%20samples/")
DIGESTS = [
    "d7cbc946824b42babb63754da9e17c86fe8ff3d5aabe7e7caec94effb14c7b71",
    "7aea6638f849dacb64dc473e72c7ab4b1d64be43f5a866872962a6d1df96085c",
    "704dd2b76338607f87e9c9762cc8e099ac50e2ce053b6e2546f1830ebb2a40f7",
    "e5ca7a27530b8112640e585488cab937695532ea9efaa87396e5c8884fc41565",
    "849121fbfcd7645f7c564845b6b88126f355528d9203a0015f65f2a4f48ab4ec",
]


DISTRO_SOURCE = ("https://raw.githubusercontent.com/fbdtemme/bencode/"
                 "d30b335336c02f43100930b73e1da3fb8a388927/benchmark/resources/")
DISTROS = [
    ("Fedora 30", "Fedora-Workstation-Live-x86_64-30.torrent",
     "14072b2f3bc3953dbae74050f0ec10406fc35c0cabf685d6f79a660c298e0720"),
    ("Ubuntu 20.04.1", "ubuntu-20.04.1-live-server-amd64.iso.torrent",
     "92d31115077353d27bbf9bf075a7c0c3cecaca0f561b4bc7da05ce31f69a1436"),
]


def sample(path, source, digest):
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(source + path.name, timeout=30) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"unexpected contents of {path}")
    if not path.exists():
        path.write_bytes(data)
    return data


def distros(directory):
    for label, filename, digest in DISTROS:
        data = sample(directory / filename, DISTRO_SOURCE, digest)
        info = lt.bdecode(data)[b"info"]
        files = len(info[b"files"]) if b"files" in info else 1
        yield label, data, lt.bencode(info), files, len(info[b"pieces"])


def synthetic():
    binary = random.Random(100101102).randbytes
    yield "find_node", {b"a": {b"id": binary(20), b"target": binary(20)},
                        b"q": b"find_node", b"t": b"aa", b"y": b"q"}
    yield "files 10k", {
        b"announce": b"http://tracker.example/announce",
        b"info": {
            b"files": [{b"length": i * 1024,
                        b"path": [f"dir{i % 100}".encode(), f"file{i}.bin".encode()]}
                       for i in range(1, 10001)],
            b"name": b"many-files", b"piece length": 262144, b"pieces": binary(20 * 2048),
        },
    }
    yield "pieces 8 MiB", {b"info": {b"name": b"big-pieces." * 12, b"piece length": 16384,
                                    b"pieces": binary(8 * 1024 * 1024)}}
    yield "scrape 2k", {b"files": {binary(20): {
        b"complete": i, b"downloaded": i * 3, b"incomplete": i % 7,
    } for i in range(1, 2001)}}
    yield "integers 100k", list(range(1, 100001))
    yield "strings 50k", [f"string-{i}".encode() for i in range(1, 50001)]


def codec_fixtures(directory):
    for letter, digest in zip("ABCDE", DIGESTS, strict=True):
        label = f"Tor{letter}"
        data = sample(directory / f"{label}.torrent", SOURCE, digest)
        for mode in ("decode", "encode"):
            yield label, mode, data, len(data)
    for label, value in synthetic():
        data = lt.bencode(value)
        for mode in ("decode", "encode"):
            yield label, mode, data, len(data)

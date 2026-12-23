"""Python clients for the same timed batch protocol as the native workers."""

import sys
from pathlib import Path
from time import perf_counter_ns

import libtorrent as lt


def operation(library, mode, data):
    if mode == "parse":
        def parse():
            meta = lt.torrent_info(data)
            digest = meta.info_hashes().v1.to_bytes()
            return (sum(i * b for i, b in enumerate(digest, 1))
                    + meta.num_files() + 20 * meta.num_pieces())
        return parse

    if library == "bencodepy":
        from bencodepy import decode, encode
    else:
        decode, encode = lt.bdecode, lt.bencode

    value = decode(data)
    if encode(value) != data:
        raise ValueError("bencode round trip failed")
    if mode == "encode":
        return lambda: len(encode(value))

    def decode_once():
        if decode(data) is None:
            raise ValueError("decode failed")
        return len(data)
    return decode_once


if __name__ == "__main__":
    library, mode, path, count = sys.argv[1:]
    run = operation(library, mode, Path(path).read_bytes())
    run()
    total = 0
    start = perf_counter_ns()
    for _ in range(int(count)):
        total += run()
    print(perf_counter_ns() - start, total)

#!/usr/bin/env python3
"""A libtorrent peer for interop.sh, which needs one that speaks v2 (Transmission 4.0 does not).

peer.py make v1|v2|hybrid DATA OUT.torrent [TRACKER]   writes a torrent file
peer.py magnet FILE.torrent                            prints a v2 magnet link
peer.py run DIR LISTEN TORRENT_OR_MAGNET [HOST:PORT]   seeds or downloads into DIR until killed,
                                                       printing "done" once it has everything
"""
import os
import sys
import time

import libtorrent as lt


def make(kind, data, out, tracker=None):
    files = lt.file_storage()
    lt.add_files(files, data)
    flags = {"v1": lt.create_torrent.v1_only, "v2": lt.create_torrent.v2_only, "hybrid": 0}[kind]
    torrent = lt.create_torrent(files, 262144, flags)
    if tracker:
        torrent.add_tracker(tracker)
    lt.set_piece_hashes(torrent, os.path.dirname(os.path.abspath(data)))
    with open(out, "wb") as f:
        f.write(lt.bencode(torrent.generate()))


def run(directory, listen, source, peer=None):
    session = lt.session({
        "listen_interfaces": listen, "enable_dht": False, "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False,
        "alert_mask": lt.alert.category_t.error_notification | lt.alert.category_t.connect_notification,
    })
    params = lt.parse_magnet_uri(source) if source.startswith("magnet:") else lt.add_torrent_params()
    if not source.startswith("magnet:"):
        params.ti = lt.torrent_info(source)
    params.save_path = directory
    torrent = session.add_torrent(params)
    if peer:
        host, _, port = peer.rpartition(":")
        torrent.connect_peer((host.strip("[]"), int(port)))
    done = False
    while True:
        for alert in session.pop_alerts():
            print(alert, flush=True)
        if not done and torrent.status().is_seeding:
            done = True
            print("done", flush=True)
        time.sleep(0.1)


command, *args = sys.argv[1:]
if command == "make":
    make(*args)
elif command == "magnet":
    print("magnet:?xt=urn:btmh:1220" + str(lt.torrent_info(args[0]).info_hashes().v2))
else:
    run(*args)

#!/usr/bin/env python3
"""A tiny HTTP BitTorrent tracker for local tests: tracker.py IP PORT.

It answers with every other peer that announced the same torrent, all at IP."""
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

ip, port = sys.argv[1], int(sys.argv[2])
swarms = {}


class Tracker(BaseHTTPRequestHandler):
    def do_GET(self):
        if urlsplit(self.path).path != "/announce":
            return self.send_error(404)
        query = parse_qs(urlsplit(self.path).query, encoding="latin-1")
        peers = swarms.setdefault(query["info_hash"][0], {})
        me = int(query["port"][0])
        event = query.get("event", ["-"])[0]
        print(me, event, "left", query["left"][0], flush=True)
        if event == "stopped":
            peers.pop(me, None)
        else:
            peers[me] = True
        packed = b"".join(socket.inet_aton(ip) + p.to_bytes(2, "big") for p in peers if p != me)
        body = b"d8:intervali60e5:peers%d:%se" % (len(packed), packed)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


ThreadingHTTPServer((ip, port), Tracker).serve_forever()

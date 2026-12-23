#!/usr/bin/env python3
"""A tiny HTTP and UDP BitTorrent tracker for local tests: tracker.py IP PORT [CERT.pem 1.2|1.3].

It answers with every other peer that announced the same torrent, all at IP.
With a certificate it speaks HTTPS instead of HTTP, in just that version of TLS."""
import os
import socket
import ssl
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

ip, port = sys.argv[1], int(sys.argv[2])
swarms = {}


def announce(how, info_hash, me, event, left):
    """Records one announce and answers with the other peers, packed."""
    peers = swarms.setdefault(info_hash, {})
    print(me, event, "left", left, how, flush=True)
    if event == "stopped":
        peers.pop(me, None)
    else:
        peers[me] = True
    return b"".join(socket.inet_aton(ip) + p.to_bytes(2, "big") for p in list(peers) if p != me)


def serve_udp():
    """BEP 15: a connection id first, then announces that quote it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((ip, port))
    ids = {}
    while True:
        data, addr = sock.recvfrom(2048)
        if len(data) < 16:
            continue
        connection, action, transaction = struct.unpack(">QII", data[:16])
        if action == 0 and connection == 0x41727101980:
            ids[addr] = int.from_bytes(os.urandom(8), "big")
            sock.sendto(struct.pack(">IIQ", 0, transaction, ids[addr]), addr)
        elif action == 1 and len(data) >= 98 and ids.get(addr) == connection:
            left, event, me = struct.unpack(">Q", data[64:72])[0], struct.unpack(">I", data[80:84])[0], struct.unpack(">H", data[96:98])[0]
            packed = announce("udp", data[16:36].decode("latin-1"), me, ["-", "completed", "started", "stopped"][event], left)
            sock.sendto(struct.pack(">IIIII", 1, transaction, 60, 0, 0) + packed, addr)


class Tracker(BaseHTTPRequestHandler):
    def do_GET(self):
        if urlsplit(self.path).path != "/announce":
            return self.send_error(404)
        query = parse_qs(urlsplit(self.path).query, encoding="latin-1")
        packed = announce("http", query["info_hash"][0], int(query["port"][0]), query.get("event", ["-"])[0], query["left"][0])
        body = b"d8:intervali60e5:peers%d:%se" % (len(packed), packed)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


threading.Thread(target=serve_udp, daemon=True).start()
server = ThreadingHTTPServer((ip, port), Tracker)
if len(sys.argv) > 3:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(sys.argv[3])
    context.minimum_version = context.maximum_version = {"1.2": ssl.TLSVersion.TLSv1_2, "1.3": ssl.TLSVersion.TLSv1_3}[sys.argv[4]]
    server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()

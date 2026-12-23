#!/usr/bin/env python3
"""Serves a directory with byte ranges, which Python's own http.server lacks.

webserver.py HOST PORT DIR   Logs one line per request: status, range, path.
"""
import http.server
import os
import re
import sys
import urllib.parse


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = os.path.normpath(root + "/" + urllib.parse.unquote(self.path))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            return self.answer(404, b"")
        size = os.path.getsize(path)
        wanted = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
        start, end = (int(wanted[1]), min(int(wanted[2]), size - 1)) if wanted else (0, size - 1)
        with open(path, "rb") as f:
            f.seek(start)
            body = f.read(end + 1 - start)
        self.answer(206 if wanted else 200, body, f"bytes {start}-{end}/{size}" if wanted else None)

    def answer(self, status, body, content_range=None):
        print(status, self.headers.get("Range"), self.path, flush=True)
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        if content_range:
            self.send_header("Content-Range", content_range)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


host, port, root = sys.argv[1], int(sys.argv[2]), os.path.realpath(sys.argv[3])
http.server.ThreadingHTTPServer((host, port), Handler).serve_forever()

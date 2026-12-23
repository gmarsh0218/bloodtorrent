"""Disposable local HTTPS/HTTP WebSeed test server for bt.webfetch tests."""
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


PAYLOAD = bytes((i * 17 + 3) & 0xff for i in range(4096))


def openssl(*args):
    subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def certificates():
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-subj", "/CN=test CA", "-keyout", "ca.key", "-out", "ca.pem",
            "-addext", "basicConstraints=critical,CA:TRUE")
    openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-subj", "/CN=seed.test", "-keyout", "key", "-out", "csr")
    Path("ext").write_text("subjectAltName=DNS:seed.test,IP:127.0.0.1\n")
    openssl("x509", "-req", "-in", "csr", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-days", "1", "-extfile", "ext", "-out", "valid.pem")


def parse_range(data):
    for line in data.split(b"\r\n"):
        if line.lower().startswith(b"range:"):
            val = line.split(b":", 1)[1].strip()
            if val.startswith(b"bytes="):
                start_s, end_s = val[6:].split(b"-", 1)
                return int(start_s), int(end_s)
    return None


def handle_req(s, plain_port):
    data = b""
    while b"\r\n\r\n" not in data:
        part = s.recv(4096)
        if not part or len(data) > 16384:
            return
        data += part
    path = data.split()[1].decode("latin-1").split("?", 1)[0]
    rng = parse_range(data)

    if path == "/file.bin" or path == "/final.bin":
        if rng is None:
            s.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        start, end = rng
        chunk = PAYLOAD[start:end + 1]
        s.sendall(
            b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes %d-%d/%d\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
            % (start, end, len(PAYLOAD), len(chunk))
            + chunk
        )
    elif path == "/whole200":
        s.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(PAYLOAD)
            + PAYLOAD
        )
    elif path == "/ignore_range_big":
        s.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(PAYLOAD)
            + PAYLOAD
        )
    elif path == "/bad_cr":
        s.sendall(
            b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-9/999\r\nContent-Length: 10\r\nConnection: close\r\n\r\n"
            + PAYLOAD[:10]
        )
    elif path == "/missing_cr":
        s.sendall(
            b"HTTP/1.1 206 Partial Content\r\nContent-Length: 10\r\nConnection: close\r\n\r\n"
            + PAYLOAD[:10]
        )
    elif path == "/oversize_206":
        s.sendall(
            b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-9/4096\r\nContent-Length: 20\r\nConnection: close\r\n\r\n"
            + PAYLOAD[:20]
        )
    elif path == "/redir":
        s.sendall(
            b"HTTP/1.1 302 Found\r\nLocation: /final.bin\r\nContent-Length: 24\r\nConnection: close\r\n\r\nRedirecting to final..."
        )
    elif path == "/downgrade":
        s.sendall(
            b"HTTP/1.1 302 Found\r\nLocation: http://seed.test:%d/final.bin\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            % plain_port
        )
    elif path.startswith("/loop"):
        n = int(path[5:] or "0")
        s.sendall(
            b"HTTP/1.1 302 Found\r\nLocation: /loop%d\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            % (n + 1)
        )
    elif path == "/busy":
        body = b"Service Unavailable - try later please"
        s.sendall(
            b"HTTP/1.1 503 Service Unavailable\r\nRetry-After: 17\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s"
            % (len(body), body)
        )
    elif path == "/missing":
        s.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    elif path == "/drip":
        s.sendall(b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-9/4096\r\nContent-Length: 10\r\n\r\n")
        for b in PAYLOAD[:10]:
            s.sendall(bytes([b]))
            time.sleep(0.05)


def serve_tls(version, plain_port):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("valid.pem", "key")
    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    ctx.minimum_version = ctx.maximum_version = version
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def accept():
        while True:
            raw, _ = listener.accept()
            def worker(sock):
                with sock:
                    sock.settimeout(3)
                    try:
                        with ctx.wrap_socket(sock, server_side=True) as s:
                            handle_req(s, plain_port)
                            s.unwrap().close()
                    except OSError:
                        pass
            threading.Thread(target=worker, args=(raw,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return port


def serve_plain():
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def accept():
        while True:
            raw, _ = listener.accept()
            def worker(sock):
                with sock:
                    sock.settimeout(3)
                    try:
                        handle_req(sock, port)
                    except OSError:
                        pass
            threading.Thread(target=worker, args=(raw,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return port


with tempfile.TemporaryDirectory() as d:
    os.chdir(d)
    certificates()
    p_plain = serve_plain()
    p_tls12 = serve_tls(ssl.TLSVersion.TLSv1_2, p_plain)
    p_tls13 = serve_tls(ssl.TLSVersion.TLSv1_3, p_plain)
    print(Path("ca.pem").resolve(), p_tls12, p_tls13, p_plain, flush=True)
    sys.stdin.read()

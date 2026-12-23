"""Loopback fixtures. Keep all private keys inside a fresh temporary directory."""
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def openssl(*args):
    subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


def certificates():
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-subj", "/CN=test CA", "-keyout", "ca.key", "-out", "ca.pem",
            "-addext", "basicConstraints=critical,CA:TRUE")
    openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-subj", "/CN=tracker.test", "-keyout", "key", "-out", "csr")
    Path("ext").write_text("subjectAltName=DNS:tracker.test,IP:127.0.0.1\n")
    for name, days in [("valid", "1"), ("expired", "-1"), ("self", "1")]:
        signer = ["-signkey", "key"] if name == "self" else ["-CA", "ca.pem", "-CAkey", "ca.key"]
        openssl("x509", "-req", "-in", "csr", *signer, "-days", days,
                "-extfile", "ext", "-out", name)


def respond(ctx, raw):
    with raw:
        raw.settimeout(3)
        try:
            with ctx.wrap_socket(raw, server_side=True) as s:
                data = b""
                while b"\r\n\r\n" not in data:
                    part = s.recv(4096)
                    if not part or len(data) > 16384:
                        return
                    data += part
                path = data.split()[1]
                host = data.split(b"Host: ")[1].split(b":")[0]
                expected = None if host == b"127.0.0.1" else "tracker.test"
                if s.sni != expected:
                    return
                if b"Connection: close\r\n" not in data:
                    return
                if path == b"/range":
                    if b"Range: bytes=1-3\r\n" not in data:
                        return
                    s.sendall(b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 1-3/10\r\nContent-Length: 3\r\n\r\nbcd")
                    s.unwrap().close()
                    return
                if path == b"/drip":
                    for b in b"HTTP/1.1 200 OK\r\n\r\nabc":
                        s.sendall(bytes([b]))
                        time.sleep(.04)
                    return
                s.sendall(b"HTTP/1.1 200 OK\r\n" + {
                    b"/short": b"Content-Length: 4\r\n\r\nabc",
                    b"/huge": b"Content-Length: 1048577\r\n\r\n",
                    b"/chunk": b"Transfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n",
                    b"/fixed": b"Content-Length: 3\r\n\r\nabc",
                }.get(path, b"\r\nabc"))
                if path != b"/abrupt":
                    s.unwrap().close()
        except OSError:
            pass


def listen(cert, version):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    def check_name(sock, name, context):
        sock.sni = name

    ctx.sni_callback = check_name
    ctx.load_cert_chain(cert, "key")
    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    ctx.minimum_version = ctx.maximum_version = version
    listener = socket.create_server(("127.0.0.1", 0))

    def accept():
        while True:
            raw, _ = listener.accept()
            threading.Thread(target=respond, args=(ctx, raw), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return listener.getsockname()[1]


with tempfile.TemporaryDirectory() as directory:
    os.chdir(directory)
    certificates()
    v = ssl.TLSVersion
    print(Path("ca.pem").resolve(), listen("valid", v.TLSv1_2), listen("valid", v.TLSv1_3),
          listen("expired", v.TLSv1_2), listen("self", v.TLSv1_2),
          listen("valid", v.TLSv1_1), flush=True)
    sys.stdin.read()

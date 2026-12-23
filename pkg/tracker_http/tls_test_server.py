"""Disposable local HTTPS/HTTP tracker test server (TLS 1.2 & TLS 1.3) for bt.tracker_http tests."""
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


def openssl(*args):
    subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def certificates():
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-subj", "/CN=test CA", "-keyout", "ca.key", "-out", "ca.pem",
            "-addext", "basicConstraints=critical,CA:TRUE")
    openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-subj", "/CN=tracker.test", "-keyout", "key", "-out", "csr")
    Path("ext").write_text("subjectAltName=DNS:tracker.test,IP:127.0.0.1\n")
    openssl("x509", "-req", "-in", "csr", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-days", "1", "-extfile", "ext", "-out", "valid.pem")
    openssl("x509", "-req", "-in", "csr", "-signkey", "key",
            "-days", "1", "-extfile", "ext", "-out", "self.pem")


def bencode_resp(v4_peers, v6_peers):
    p4 = b"".join(socket.inet_aton(ip) + port.to_bytes(2, "big") for ip, port in v4_peers)
    p6 = b"".join(socket.inet_pton(socket.AF_INET6, ip) + port.to_bytes(2, "big") for ip, port in v6_peers)
    return (
        b"d8:intervali180e5:peers%d:%s6:peers6%d:%se"
        % (len(p4), p4, len(p6), p6)
    )


def handle_req(s, tls_port, plain_port):
    data = b""
    while b"\r\n\r\n" not in data:
        part = s.recv(4096)
        if not part or len(data) > 16384:
            return
        data += part
    target = data.split()[1].decode("latin-1")
    path = target.split("?", 1)[0]

    if path == "/announce" or path == "/final":
        body = bencode_resp([("198.51.100.1", 6881)], [("2001:db8::7", 51413)])
        resp = (
            b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body)
            + body
        )
    elif path == "/redir":
        resp = (
            b"HTTP/1.1 302 Found\r\nLocation: /final\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )
    elif path == "/redir_private":
        resp = (
            b"HTTP/1.1 302 Found\r\nLocation: https://127.0.0.1:%d/final\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            % tls_port
        )
    elif path == "/redir_downgrade":
        resp = (
            b"HTTP/1.1 302 Found\r\nLocation: http://tracker.test:%d/final\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            % plain_port
        )
    elif path.startswith("/loop"):
        n = int(path[5:] or "0")
        resp = (
            b"HTTP/1.1 302 Found\r\nLocation: /loop%d\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            % (n + 1)
        )
    elif path == "/secret_hop":
        resp = (
            b"HTTP/1.1 302 Found\r\nLocation: https://tracker.test:%d/SECRET_LOC_TOKEN/fail404?passkey=SECRET_Q\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            % tls_port
        )
    else:
        resp = b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    s.sendall(resp)


def serve_tls(cert, version, port_holder):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, "key")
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
                            handle_req(s, port_holder["tls12"], port_holder["plain"])
                            s.unwrap().close()
                    except OSError:
                        pass
            threading.Thread(target=worker, args=(raw,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return port


def serve_plain(port_holder):
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def accept():
        while True:
            raw, _ = listener.accept()
            def worker(sock):
                with sock:
                    sock.settimeout(3)
                    try:
                        handle_req(sock, port_holder["tls12"], port)
                    except OSError:
                        pass
            threading.Thread(target=worker, args=(raw,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return port


with tempfile.TemporaryDirectory() as d:
    os.chdir(d)
    certificates()
    ports = {}
    ports["plain"] = serve_plain(ports)
    ports["tls12"] = serve_tls("valid.pem", ssl.TLSVersion.TLSv1_2, ports)
    ports["tls13"] = serve_tls("valid.pem", ssl.TLSVersion.TLSv1_3, ports)
    ports["self"] = serve_tls("self.pem", ssl.TLSVersion.TLSv1_2, ports)
    print(Path("ca.pem").resolve(), ports["tls12"], ports["tls13"], ports["self"], ports["plain"], flush=True)
    sys.stdin.read()

# bt.tls_ffi

Blocking HTTPS GET for Linux tracker workers. The worker resolves and approves a
numeric IPv4 or IPv6 address before each request, including every redirect. Pass
it without brackets in `Options.ip`. The HTTPS URL supplies the port, Host header
and certificate identity. Only DNS names use SNI.

Add the direct dependency and wire `provide { bt.tls_ffi.Native }` at the root.
Worker functions can propagate `needs { bt.tls_ffi.Native }` across a task pool.

```blood
Dep { name: "bt.tls_ffi", source: .Path { path: "../tls_ffi" }, allow_ffi: true, caps: [.Clock, .Fs, .Net] }
```

```blood
let response = bt.tls_ffi.get(url, bt.tls_ffi.Options { ip: approved_ip })?
```

The default timeout is 30 seconds across connect, handshake, writes and reads.
The worker should pass the remaining time if DNS and redirects share a deadline.
The timeout cannot interrupt local trust-store file I/O. Only pass a trusted
local PEM path in `ca_file`. A nonempty path replaces the system trust store.
Certificate verification is always required.

Use ASCII URLs up to 16 KiB with percent-encoded query values. The parser
accepts ASCII HTTP/1.x headers, rejects duplicate framing fields and limits
metadata to 64 KiB in total, including interim responses, chunk lines and
trailers. Body bytes default to 1 MiB. No content decoding or redirect following.
An abrupt TLS EOF fails with `Io`. A clean EOF before the end of a framed
response fails with `Truncated`.

## Dependencies

Build with Blood 0.0.19, Clang and OpenSSL 3 development files (Ubuntu
`libssl-dev`). Runtime needs libc, `libssl.so.3`, `libcrypto.so.3` (Ubuntu 24.04
`libssl3t64`) and `ca-certificates` for system trust. The native code runs with
process privileges. It has not been independently audited.

Run `blood test pkg/tls_ffi` from the workspace root. The loopback test uses
Python 3 with ssl and the openssl CLI. The fixture script generates disposable
certificates and keys in a temporary directory and listens only on 127.0.0.1.

"""Print the fixture constants for mse_tests.blood using only Python's stdlib."""
from hashlib import sha1
from struct import pack

P = int(
    "ffffffffffffffffc90fdaa22168c234c4c6628b80dc1cd129024e088a67cc74"
    "020bbea63b139b22514a08798e3404ddef9519b3cd3a431b302b0a6df25f1437"
    "4fe1356d6d51c245e485b576625e7ec6f44c42e9a63a36210000000000090563", 16
)


def rc4(key):
    table = list(range(256))
    j = 0
    for i in range(256):
        j = (j + table[i] + key[i % len(key)]) % 256
        table[i], table[j] = table[j], table[i]
    i = j = 0
    while True:
        i = (i + 1) % 256
        j = (j + table[i]) % 256
        table[i], table[j] = table[j], table[i]
        yield table[(table[i] + table[j]) % 256]


def encrypt(label, data):
    stream = rc4(sha1(label + secret + skey).digest())
    for _ in range(1024):
        next(stream)
    return bytes(b ^ next(stream) for b in data)


def field(data):
    return pack(">H", len(data)) + data


def emit(name, data):
    literal = "".join(f"\\x{b:02x}" for b in data)
    print(f'const {name}: [u8; {len(data)}] = b"{literal}"')


a = int("ab" * 20, 16)
b = int("cd" * 20, 16)
ya = pow(2, a, P)
yb = pow(2, b, P)
secret = pow(ya, b, P).to_bytes(96, "big")
assert secret == pow(yb, a, P).to_bytes(96, "big")
skey = bytes(range(20))
req2 = sha1(b"req2" + skey).digest()
req3 = sha1(b"req3" + secret).digest()
prefix = sha1(b"req1" + secret).digest() + bytes(x ^ y for x, y in zip(req2, req3))
offer = pack(">8xI", 3) + field(b"ccc") + field(b"hello")
reply = pack(">8xI", 2) + field(b"dddd")
emit("SECRET", secret)
emit("FIRST", ya.to_bytes(96, "big") + b"a")
emit("SECOND", yb.to_bytes(96, "big") + b"bb")
emit("THIRD", prefix + encrypt(b"keyA", offer))
emit("FOURTH", encrypt(b"keyB", reply + b"world"))
emit("NEXT", encrypt(b"keyA", offer + b"again")[-5:])

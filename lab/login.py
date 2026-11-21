"""An OSCAR sign-on the way AIM 4.x does it, for the lab: the login host by name (through
the client's resolver, as a Mac resolves login.oscar.aol.com), BUCP (MD5) on FLAP, then the
BOS address and cookie the server hands out, and the sign-on there, until the server says
the client is online (SNAC 01,03). Exits 0 when all of it worked.

  python3 lab/login.py [HOST [PORT [EXPECTED_BOS_HOST]]]
"""

import hashlib
import socket
import struct
import sys

seq = [0x1234]


def flap(ch, data):
    seq[0] = (seq[0] + 1) & 0xFFFF
    return b"*" + struct.pack(">BHH", ch, seq[0], len(data)) + data


def snac(fam, sub, data, req=1):
    return struct.pack(">HHHI", fam, sub, 0, req) + data


def tlv(t, v):
    return struct.pack(">HH", t, len(v)) + v


def tlvs(data):
    out = {}
    while len(data) >= 4:
        t, n = struct.unpack(">HH", data[:4])
        out.setdefault(t, data[4:4 + n])
        data = data[4 + n:]
    return out


def read_flap(s):
    head = recvn(s, 6)
    if head[:1] != b"*":
        raise ValueError("not FLAP: %r" % head)
    ch, _, n = struct.unpack(">BHH", head[1:])
    return ch, recvn(s, n)


def recvn(s, n):
    out = b""
    while len(out) < n:
        b = s.recv(n - len(out))
        if not b:
            raise ConnectionError("closed")
        out += b
    return out


def read_snac(s, fam, sub):
    while True:
        ch, data = read_flap(s)
        if ch == 2 and struct.unpack(">HH", data[:4]) == (fam, sub):
            return data[10:]
        if ch == 4:
            raise ConnectionError("signed off: %r" % data[:80])


def main(argv):
    host = argv[1] if len(argv) > 1 else "login.oscar.aol.com"
    port = int(argv[2]) if len(argv) > 2 else 5190
    expect = argv[3] if len(argv) > 3 else None
    addr = socket.gethostbyname(host)
    print("resolved %s to %s" % (host, addr))
    sn, pw = b"Eric Login", b"anything"
    s = socket.create_connection((addr, port), timeout=10)
    read_flap(s)                                        # the server's hello
    s.sendall(flap(1, struct.pack(">I", 1)))
    s.sendall(flap(2, snac(0x17, 0x06, tlv(1, sn))))
    data = read_snac(s, 0x17, 0x07)
    key = data[2:2 + struct.unpack(">H", data[:2])[0]]
    digest = hashlib.md5(key + pw + b"AOL Instant Messenger (SM)").digest()
    s.sendall(flap(2, snac(0x17, 0x02, tlv(1, sn) + tlv(0x25, digest) +
                           tlv(3, b"AOL Instant Messenger, version 4.0.972/MAC"))))
    t = tlvs(read_snac(s, 0x17, 0x03))
    s.close()
    if 5 not in t or 6 not in t:
        print("FAIL no BOS address: %r" % {k: v[:40] for k, v in t.items()})
        return 1
    bos = t[5].decode()
    print("BOS address %s" % bos)
    bhost, _, bport = bos.rpartition(":")
    if expect and bhost != expect:
        print("FAIL the BOS address is %s, not %s" % (bhost, expect))
        return 1
    b = socket.create_connection((bhost, int(bport or 5190)), timeout=10)
    read_flap(b)
    b.sendall(flap(1, struct.pack(">I", 1) + tlv(6, t[6])))
    read_snac(b, 0x01, 0x03)                            # host online: signed on
    b.close()
    print("PASS signed on through %s and the BOS address %s" % (host, bos))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

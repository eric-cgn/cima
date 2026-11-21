"""TOC over FLAP: framing, escaping, parsing, and a client connection.

Open OSCAR Server's TOC (docs/TOC.md upstream): FLAP frames over TCP; commands are ASCII
lines, NUL-terminated, at most 2048 bytes; server messages are colon-separated.

Text crosses this module as str whose code points are bytes (latin-1), so whatever bytes a
Mac sent arrive unchanged; the caller decodes them with the client's charset.
"""

import logging
import socket
import struct
import threading
import time

log = logging.getLogger("cima.toc")

SIGNON, DATA, ERROR, SIGNOFF, KEEPALIVE = 1, 2, 3, 4, 5
MAX_COMMAND = 2048          # client to server, including the NUL
CAP_CHAT = "748F2420-6287-11D1-8222-444553540000"
ROAST = "Tic/Toc"
_ESCAPE = '\\$"(){}[]'


def normalize(sn):
    """A screen name as the server compares it: lower case, no spaces."""
    return sn.replace(" ", "").lower()


def roast(password):
    return "0x" + "".join("%02x" % (ord(c) ^ ord(ROAST[i % len(ROAST)]))
                          for i, c in enumerate(password))


def escape(text):
    return "".join("\\" + c if c in _ESCAPE else c for c in text)


def quote(text):
    return '"' + escape(text) + '"'


def frame(kind, seq, payload):
    return struct.pack("!BBHH", 0x2A, kind, seq & 0xFFFF, len(payload)) + payload


def signon_payload(screen_name):
    sn = normalize(screen_name).encode("latin-1")
    return struct.pack("!IHH", 1, 1, len(sn)) + sn


def command_bytes(cmd):
    """A command as a DATA payload; ValueError when it is too long for the server."""
    data = cmd.encode("latin-1") + b"\0"
    if len(data) > MAX_COMMAND:
        raise ValueError("TOC command too long (%d bytes)" % len(data))
    return data


class FrameReader:
    """Bytes in, (kind, payload) frames out."""

    def __init__(self):
        self.buf = b""

    def feed(self, data):
        self.buf += data
        out = []
        while len(self.buf) >= 6:
            if self.buf[0] != 0x2A:
                raise ValueError("bad FLAP marker 0x%02x" % self.buf[0])
            _, kind, _, length = struct.unpack("!BBHH", self.buf[:6])
            if len(self.buf) < 6 + length:
                break
            out.append((kind, self.buf[6:6 + length]))
            self.buf = self.buf[6 + length:]
        return out


# Server messages and how many fields each has; the last is free text (it may hold colons).
_FIELDS = {
    "SIGN_ON": 1, "CONFIG": 1, "CONFIG2": 1, "NICK": 1,
    "IM_IN": 3, "IM_IN2": 4, "IM_IN_ENC2": 9,
    "UPDATE_BUDDY": 6, "UPDATE_BUDDY2": 7, "ERROR": 2, "EVILED": 2,
    "CHAT_JOIN": 2, "CHAT_IN": 4, "CHAT_IN_ENC": 6, "CHAT_INVITE": 4, "CHAT_LEFT": 1,
    "GOTO_URL": 2, "PAUSE": 0, "CLIENT_EVENT2": 2, "BUDDY_CAPS2": 2,
}


def parse(line):
    """A server message as an event dict, or None for one this bridge ignores.

    {"type": "im", "from", "auto", "text"}
    {"type": "chat_in", "room", "from", "whisper", "text"}     room: the chat id (int)
    {"type": "chat_join", "room", "name"}
    {"type": "chat_left", "room"}
    {"type": "chat_members", "room", "inside", "users"}
    {"type": "chat_invite", "name", "room", "from", "text"}
    {"type": "sign_on", "version"}, {"type": "nick", "name"}, {"type": "error", "code", "arg"}
    {"type": "pause"}
    """
    word, _, rest = line.partition(":")
    if word == "CHAT_UPDATE_BUDDY":
        f = rest.split(":")
        return {"type": "chat_members", "room": int(f[0]), "inside": f[1] == "T",
                "users": [u for u in f[2:] if u]}
    n = _FIELDS.get(word)
    if n is None:
        return None
    f = rest.split(":", n - 1) if n else []
    f += [""] * (n - len(f))
    if word == "IM_IN":
        return {"type": "im", "from": f[0], "auto": f[1] == "T", "text": f[2]}
    if word == "IM_IN2":
        return {"type": "im", "from": f[0], "auto": f[1] == "T", "text": f[3]}
    if word == "IM_IN_ENC2":
        return {"type": "im", "from": f[0], "auto": f[1] == "T", "text": f[8]}
    if word == "CHAT_IN":
        return {"type": "chat_in", "room": int(f[0]), "from": f[1], "whisper": f[2] == "T",
                "text": f[3]}
    if word == "CHAT_IN_ENC":
        return {"type": "chat_in", "room": int(f[0]), "from": f[1], "whisper": f[2] == "T",
                "text": f[5]}
    if word == "CHAT_JOIN":
        return {"type": "chat_join", "room": int(f[0]), "name": f[1]}
    if word == "CHAT_LEFT":
        return {"type": "chat_left", "room": int(f[0])}
    if word == "CHAT_INVITE":
        return {"type": "chat_invite", "name": f[0], "room": int(f[1]), "from": f[2],
                "text": f[3]}
    if word in ("UPDATE_BUDDY", "UPDATE_BUDDY2"):
        cls = f[5] if len(f) > 5 else ""
        return {"type": "update_buddy", "name": f[0], "online": f[1] == "T",
                "idle": int(f[4] or 0) if f[4].isdigit() else 0,
                "away": len(cls) > 2 and cls[2] == "U"}
    if word == "SIGN_ON":
        return {"type": "sign_on", "version": f[0]}
    if word == "NICK":
        return {"type": "nick", "name": f[0]}
    if word == "ERROR":
        return {"type": "error", "code": f[0], "arg": f[1]}
    if word == "PAUSE":
        return {"type": "pause"}
    return None


class SignonError(Exception):
    pass


class Connection:
    """One screen name signed on over TOC2. on_event(event) is called from the reader
    thread for every parsed server message; on_close() when the connection ends."""

    def __init__(self, host, port, screen_name, password, on_event, on_close=None,
                 profile=None, timeout=20.0, keepalive=60.0):
        self.host, self.port = host, port
        self.screen_name, self.password = screen_name, password
        self.on_event, self.on_close = on_event, on_close
        self.profile = profile
        self.timeout, self.keepalive = timeout, keepalive
        self.sock = None
        self.seq = 0
        self.lock = threading.Lock()
        self.closed = threading.Event()

    def _send_frame(self, kind, payload):
        with self.lock:
            if self.sock is None:
                raise ConnectionError("not connected")
            self.seq = (self.seq + 1) & 0xFFFF
            self.sock.sendall(frame(kind, self.seq, payload))

    def send(self, cmd):
        self._send_frame(DATA, command_bytes(cmd))

    def connect(self, sock=None):
        """Sign on; raises SignonError or OSError. Starts the reader thread. sock: an
        already connected socket to use (one through a proxy, in the lab)."""
        s = sock or socket.create_connection((self.host, self.port), timeout=self.timeout)
        s.settimeout(self.timeout)
        reader = FrameReader()
        pending = []

        def next_frame():
            while not pending:
                data = s.recv(65536)
                if not data:
                    raise SignonError("the server closed the connection")
                pending.extend(reader.feed(data))
            return pending.pop(0)

        try:
            s.sendall(b"FLAPON\r\n\r\n")
            kind, _ = next_frame()
            if kind != SIGNON:
                raise SignonError("expected a SIGNON frame, got type %d" % kind)
            self.sock = s
            self._send_frame(SIGNON, signon_payload(self.screen_name))
            self.send("toc2_signon login.oscar.aol.com 5190 %s %s english %s" % (
                normalize(self.screen_name), roast(self.password), quote("TIC:cima")))
            while True:
                kind, payload = next_frame()
                if kind != DATA:
                    continue
                ev = parse(payload.decode("latin-1"))
                if ev and ev["type"] == "error":
                    raise SignonError("sign-on refused (TOC error %s)" % ev["code"])
                if ev and ev["type"] == "sign_on":
                    break
            self.send("toc_set_caps " + CAP_CHAT)
            if self.profile:
                self.send("toc_set_info " + quote(self.profile))
            self.send("toc_init_done")
        except BaseException:
            self.sock = None
            s.close()
            raise
        s.settimeout(None)
        threading.Thread(target=self._read, args=(s, reader, pending), daemon=True,
                         name="toc-" + normalize(self.screen_name)).start()
        threading.Thread(target=self._keepalive, daemon=True).start()

    def _read(self, s, reader, pending):
        try:
            while True:
                for kind, payload in pending:
                    if kind == DATA:
                        ev = parse(payload.decode("latin-1"))
                        if ev is not None:
                            try:
                                self.on_event(ev)
                            except Exception:
                                log.exception("event handler failed")
                    elif kind == SIGNOFF:
                        return
                pending = []
                data = s.recv(65536)
                if not data:
                    return
                pending = reader.feed(data)
        except (OSError, ValueError) as e:
            log.info("%s: connection lost: %s", self.screen_name, e)
        finally:
            self.close()

    def _keepalive(self):
        while not self.closed.wait(self.keepalive):
            try:
                self._send_frame(KEEPALIVE, b"")
            except OSError:
                return

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        with self.lock:
            s, self.sock = self.sock, None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
        if self.on_close:
            self.on_close()


def wait_until(predicate, timeout, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return predicate()

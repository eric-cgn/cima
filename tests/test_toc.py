import socket
import struct
import threading
import unittest

from cima_core import toc


class Framing(unittest.TestCase):
    def test_roast(self):
        self.assertEqual(toc.roast("password"), "0x2408105c23001130")

    def test_normalize(self):
        self.assertEqual(toc.normalize("Toc Test 1"), "toctest1")

    def test_escape(self):
        self.assertEqual(toc.escape('He said "hi" (wow) for $5 [x] {y} \\'),
                         'He said \\"hi\\" \\(wow\\) for \\$5 \\[x\\] \\{y\\} \\\\')

    def test_frame_round_trip_in_pieces(self):
        data = toc.frame(toc.DATA, 7, b"IM_IN2:a:F:F:hi") + toc.frame(toc.KEEPALIVE, 8, b"")
        r = toc.FrameReader()
        out = []
        for i in range(len(data)):
            out += r.feed(data[i:i + 1])
        self.assertEqual(out, [(toc.DATA, b"IM_IN2:a:F:F:hi"), (toc.KEEPALIVE, b"")])

    def test_header(self):
        self.assertEqual(toc.frame(toc.DATA, 0x10001, b"ab"), b"*\x02\x00\x01\x00\x02ab")

    def test_bad_marker(self):
        with self.assertRaises(ValueError):
            toc.FrameReader().feed(b"X\x02\x00\x01\x00\x00")

    def test_command_nul_and_limit(self):
        self.assertEqual(toc.command_bytes("toc_init_done"), b"toc_init_done\0")
        toc.command_bytes("x" * 2047)
        with self.assertRaises(ValueError):
            toc.command_bytes("x" * 2048)

    def test_signon_payload(self):
        self.assertEqual(toc.signon_payload("Claude Bot"),
                         struct.pack("!IHH", 1, 1, 9) + b"claudebot")


class Parsing(unittest.TestCase):
    def test_im_variants_keep_colons(self):
        self.assertEqual(toc.parse("IM_IN:Eric:F:a: b: c"),
                         {"type": "im", "from": "Eric", "auto": False, "text": "a: b: c"})
        self.assertEqual(toc.parse("IM_IN2:Eric:T:F:x:y")["text"], "x:y")
        self.assertTrue(toc.parse("IM_IN2:Eric:T:F:x:y")["auto"])
        self.assertEqual(toc.parse("IM_IN_ENC2:Eric:F:F:T: O :F:L:en:hi: there")["text"],
                         "hi: there")

    def test_chat(self):
        self.assertEqual(toc.parse("CHAT_JOIN:3:My Room"),
                         {"type": "chat_join", "room": 3, "name": "My Room"})
        self.assertEqual(toc.parse("CHAT_IN:3:Eric:F:hello: all"),
                         {"type": "chat_in", "room": 3, "from": "Eric", "whisper": False,
                          "text": "hello: all"})
        self.assertEqual(toc.parse("CHAT_IN_ENC:3:Eric:F:A:en:yo")["text"], "yo")
        self.assertEqual(toc.parse("CHAT_INVITE:Room 5:5:Eric:Come: now"),
                         {"type": "chat_invite", "name": "Room 5", "room": 5, "from": "Eric",
                          "text": "Come: now"})
        self.assertEqual(toc.parse("CHAT_UPDATE_BUDDY:3:T:Eric:Claude"),
                         {"type": "chat_members", "room": 3, "inside": True,
                          "users": ["Eric", "Claude"]})
        self.assertEqual(toc.parse("CHAT_LEFT:3"), {"type": "chat_left", "room": 3})

    def test_other(self):
        self.assertEqual(toc.parse("ERROR:901:bob"), {"type": "error", "code": "901",
                                                      "arg": "bob"})
        self.assertEqual(toc.parse("ERROR:980")["code"], "980")
        self.assertEqual(toc.parse("SIGN_ON:TOC2.0"), {"type": "sign_on", "version": "TOC2.0"})
        self.assertIsNone(toc.parse("BART2:x:y"))


class FakeServer(threading.Thread):
    """A TOC server for one connection: the handshake, then records commands."""

    def __init__(self, refuse=False):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.commands = []
        self.signon = None
        self.refuse = refuse
        self.ready = threading.Event()
        self.conn = None

    def close(self):
        self.sock.close()
        if self.conn:
            self.conn.close()

    def run(self):
        c, _ = self.sock.accept()
        self.conn = c
        buf = b""
        while len(buf) < 10:
            buf += c.recv(10 - len(buf))
        assert buf == b"FLAPON\r\n\r\n"
        c.sendall(toc.frame(toc.SIGNON, 0, struct.pack("!I", 1)))
        r = toc.FrameReader()
        while True:
            data = c.recv(4096)
            if not data:
                return
            for kind, payload in r.feed(data):
                if kind == toc.SIGNON:
                    self.signon = payload
                elif kind == toc.DATA:
                    cmd = payload.rstrip(b"\0").decode("latin-1")
                    self.commands.append(cmd)
                    if cmd.startswith("toc2_signon"):
                        msg = b"ERROR:980" if self.refuse else b"SIGN_ON:TOC2.0"
                        c.sendall(toc.frame(toc.DATA, 1, msg))
                        if not self.refuse:
                            c.sendall(toc.frame(toc.DATA, 2, b"NICK:Claude"))
                    if cmd == "toc_init_done":
                        self.ready.set()
                        c.sendall(toc.frame(toc.DATA, 3, b"IM_IN2:Eric:F:F:hi: there"))


class ConnectionTest(unittest.TestCase):
    def test_signon_and_event(self):
        srv = FakeServer()
        srv.start()
        events = []
        conn = toc.Connection("127.0.0.1", srv.port, "Claude", "secret", events.append,
                              profile="Hi")
        conn.connect()
        self.assertTrue(srv.ready.wait(5))
        ims = lambda: [e for e in events if e["type"] == "im"]
        self.assertTrue(toc.wait_until(ims, 5))
        self.assertEqual(ims()[0], {"type": "im", "from": "Eric", "auto": False,
                                    "text": "hi: there"})
        self.assertEqual(srv.signon, toc.signon_payload("Claude"))
        self.assertTrue(srv.commands[0].startswith(
            "toc2_signon login.oscar.aol.com 5190 claude %s english" % toc.roast("secret")))
        self.assertIn("toc_set_caps " + toc.CAP_CHAT, srv.commands)
        self.assertIn('toc_set_info "Hi"', srv.commands)
        conn.send('toc_send_im eric "yo"')
        self.assertTrue(toc.wait_until(lambda: 'toc_send_im eric "yo"' in srv.commands, 5))
        conn.close()
        srv.close()

    def test_refused(self):
        srv = FakeServer(refuse=True)
        srv.start()
        conn = toc.Connection("127.0.0.1", srv.port, "Claude", "bad", lambda e: None)
        with self.assertRaises(toc.SignonError):
            conn.connect()
        srv.close()


if __name__ == "__main__":
    unittest.main()

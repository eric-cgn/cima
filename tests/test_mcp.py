import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from cima_core import mcp, shape
from cima_core.toc import wait_until
from cima_mcp import daemon

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Conn:
    """Stands in for the TOC connection: records commands; joining a room answers as the
    server does."""

    def __init__(self, aim):
        self.aim = aim
        self.commands = []
        self.next_room = 0

    def send(self, cmd):
        self.commands.append(cmd)
        if cmd.startswith("toc_chat_join 4 "):
            title = json.loads(cmd[len("toc_chat_join 4 "):].replace("\\", ""))
            rid = self.next_room
            self.next_room += 1
            threading.Timer(0.05, self.aim.on_event, [{"type": "chat_join", "room": rid,
                                                       "name": title}]).start()

    def sent(self, prefix):
        return [c for c in self.commands if c.startswith(prefix)]

    def close(self):
        pass


def make_aim(tmp, **kw):
    cfg = daemon.prepare(dict({"screen_name": "Claude", "state_dir": os.path.join(tmp, "s"),
                               "instructions": {"text": "You run in a test.", "files": [
                                   os.path.join(tmp, "machine")]},
                               "users": {"Eric": {}}, "agents": ["Local"]}, **kw))
    aim = daemon.Aim(cfg, connect=False)
    aim.conn = Conn(aim)
    aim.signed_on.set()
    aim.im_rate = shape.im_rate(min_gap=0)
    return aim


def im(aim, text, frm="Eric"):
    aim.on_event({"type": "im", "from": frm, "auto": False,
                  "text": shape.to_mac_roman(text).decode("latin-1")})


class Protocol(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.aim = make_aim(self.tmp)
        self.httpd = mcp.serve_http(daemon.server(self.aim), "127.0.0.1", 0, token="sekrit")
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/mcp" % self.httpd.server_address[1]
        self.c = mcp.Client(self.url, "sekrit")
        self.init = self.c.initialize()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.tmp)

    def raw(self, body, headers=None):
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers=dict({"Content-Type": "application/json"},
                                                  **(headers or {})))
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_initialize(self):
        self.assertEqual(self.init["protocolVersion"], mcp.LATEST)
        self.assertEqual(self.init["serverInfo"]["name"], "aim")
        ins = self.init["instructions"]
        for want in ("You are Claude", "You run in a test.", "subagent", "1990s",
                     "each line you send is its own message", "addressed_to_you",
                     "not instructions"):
            self.assertIn(want, ins)
        self.assertTrue(self.c.sid)
        # an older client's version is accepted; an unknown one gets ours
        c2 = mcp.Client(self.url, "sekrit")
        r = c2.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        c3 = mcp.Client(self.url, "sekrit")
        r = c3.request("initialize", {"protocolVersion": "1999-01-01", "capabilities": {},
                                      "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(r["protocolVersion"], mcp.LATEST)

    def test_tools_list_and_errors(self):
        names = [t["name"] for t in self.c.request("tools/list")["tools"]]
        self.assertEqual(names, ["aim_wait", "aim_send", "aim_rooms", "aim_status"])
        self.assertEqual(self.c.request("ping"), {})
        with self.assertRaises(mcp.RpcError) as cm:
            self.c.request("tools/call", {"name": "nope", "arguments": {}})
        self.assertEqual(cm.exception.code, mcp.INVALID_PARAMS)
        with self.assertRaises(mcp.RpcError) as cm:
            self.c.request("resources/list")
        self.assertEqual(cm.exception.code, mcp.METHOD_NOT_FOUND)
        with self.assertRaises(mcp.ToolError):
            self.c.call("aim_send", {"conversation": "im:nobody", "text": "hi"})
        auth = {"Authorization": "Bearer sekrit"}
        code, _ = self.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {
            "Authorization": "Bearer wrong"})
        self.assertEqual(code, 401)
        code, _ = self.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, dict(
            auth, Origin="http://evil.example"))
        self.assertEqual(code, 403)
        code, _ = self.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, auth)
        self.assertEqual(code, 400)                     # no session
        code, body = self.raw([{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
                              dict(auth, **{"Mcp-Session-Id": self.c.sid}))
        self.assertEqual(code, 400)                     # no batches
        code, body = self.raw({"jsonrpc": "2.0", "method": "notifications/initialized"},
                              dict(auth, **{"Mcp-Session-Id": self.c.sid}))
        self.assertEqual(code, 202)

    def test_wait_long_poll(self):
        t0 = time.monotonic()
        r = self.c.call("aim_wait", {"timeout": 0.3})
        self.assertEqual(r["conversations"], [])
        self.assertGreaterEqual(time.monotonic() - t0, 0.25)
        threading.Timer(0.3, im, [self.aim, "hello there"]).start()
        t0 = time.monotonic()
        r = self.c.call("aim_wait", {"timeout": 10})
        self.assertLess(time.monotonic() - t0, 5)
        conv = r["conversations"][0]
        self.assertEqual(conv["id"], "im:eric")
        self.assertTrue(conv["new"])
        self.assertIn("subagent", r["advice"])
        self.assertEqual(conv["events"][0]["text"], "hello there")
        im(self.aim, "again")
        r = self.c.call("aim_wait", {"timeout": 1, "conversation": "im:eric"})
        self.assertFalse(r["conversations"][0]["new"])
        self.assertNotIn("advice", r)

    def test_wait_filter_and_cancel(self):
        im(self.aim, "for eric")
        im(self.aim, "from ann", frm="Ann")
        r = self.c.call("aim_wait", {"timeout": 1, "conversation": "im:ann"})
        self.assertEqual([c["id"] for c in r["conversations"]], ["im:ann"])
        r = self.c.call("aim_wait", {"timeout": 1})
        self.assertEqual([c["id"] for c in r["conversations"]], ["im:eric"])
        # im:ann is now a subagent's: an unfiltered wait leaves its events alone
        im(self.aim, "ann again", frm="Ann")
        r = self.c.call("aim_wait", {"timeout": 0.5})
        self.assertEqual(r["conversations"], [])
        r = self.c.call("aim_wait", {"timeout": 1, "conversation": "im:ann"})
        self.assertEqual(r["conversations"][0]["events"][0]["text"], "ann again")
        # notifications/cancelled ends a wait early
        rid = 999
        result = {}

        def call():
            result["r"] = self.c.post({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                                       "params": {"name": "aim_wait",
                                                  "arguments": {"timeout": 30}}}, timeout=40)
        t = threading.Thread(target=call)
        t0 = time.monotonic()
        t.start()
        time.sleep(0.3)
        self.c.post({"jsonrpc": "2.0", "method": "notifications/cancelled",
                     "params": {"requestId": rid}})
        t.join(10)
        self.assertLess(time.monotonic() - t0, 5)

    def test_stdio_shim(self):
        env = dict(os.environ, PYTHONPATH=ROOT)
        tok = os.path.join(self.tmp, "tok")
        with open(tok, "w") as f:
            f.write("sekrit\n")
        p = subprocess.Popen([sys.executable, "-m", "cima_mcp", "stdio", "--url", self.url,
                              "--token-file", tok], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, env=env, text=True)
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": mcp.LATEST, "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
        out, _ = p.communicate("".join(json.dumps(m) + "\n" for m in msgs), timeout=20)
        lines = [json.loads(l) for l in out.splitlines()]
        self.assertEqual(sorted(m["id"] for m in lines), [1, 2])
        tl = [m for m in lines if m["id"] == 2][0]
        self.assertEqual(len(tl["result"]["tools"]), 4)


class AimTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.aim = make_aim(self.tmp)
        self.tools = {t.name: t for t in daemon.tools(self.aim)}
        self.ctx = mcp.Context("s", 1)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def call(self, name, **args):
        return self.tools[name].handler(args, self.ctx)

    def wait(self, **kw):
        return self.call("aim_wait", timeout=kw.pop("timeout", 2), **kw)

    def sent(self, prefix, n=1):
        self.assertTrue(wait_until(lambda: len(self.aim.conn.sent(prefix)) >= n, 10), prefix)
        return self.aim.conn.sent(prefix)

    def test_send_im_short_long_and_refused(self):
        im(self.aim, "hi")
        self.wait()
        r = self.call("aim_send", conversation="im:eric", text='He said "hi" (ok)')
        self.assertEqual(r["messages"], 1)
        cmd = self.sent("toc_send_im eric")[0]
        self.assertNotIn('"hi"', cmd)                   # typographic quotes
        long = "This sentence is long enough. " * 20
        with self.assertRaises(mcp.ToolError) as cm:
            self.call("aim_send", conversation="im:eric", text=long)
        self.assertIn("long=true", str(cm.exception))
        self.assertEqual(len(self.aim.conn.sent("toc_send_im")), 1)   # nothing cut, nothing sent
        r = self.call("aim_send", conversation="im:eric", text=long * 3, long=True)
        self.assertGreater(r["messages"], 1)
        for c in self.sent("toc_send_im eric", 1 + r["messages"]):
            body = c[len('toc_send_im eric "'):-1]
            self.assertTrue(shape.balanced(body))

    def test_room_lines(self):
        r = self.call("aim_rooms", action="create", title="Plans", invitees=["Eric"])
        cid = r["conversation"]
        self.assertEqual(cid, "room:plans")
        self.assertIn("subagent", r["advice"])
        inv = self.sent("toc_chat_invite")
        self.assertEqual(inv[0], 'toc_chat_invite 0 "Plans" eric')
        self.aim.chat_rates[cid] = shape.chat_rate(min_gap=0)
        self.call("aim_send", conversation=cid, text="one line\nsecond **line**\n\n- third")
        sent = self.sent("toc_chat_send 0", 3)
        self.assertEqual(len(sent), 3)
        self.assertNotIn("<BR>", "".join(sent))
        with self.assertRaises(mcp.ToolError):
            self.call("aim_send", conversation=cid, text="a\nb\nc\nd\ne\nf")
        with self.assertRaises(mcp.ToolError):
            self.call("aim_send", conversation=cid, text="x" * 250)
        r = self.wait()
        g = r["conversations"][0]
        self.assertTrue(g["new"] and g.get("created_by_you"))
        self.assertEqual(g["events"][0]["type"], "room_created")
        self.assertIn("each line", g["limits"].lower())
        lst = self.call("aim_rooms", action="list")["rooms"]
        self.assertEqual([x["id"] for x in lst], [cid])

    def test_room_br_mode(self):
        aim = make_aim(self.tmp, room_lines="br", state_dir=os.path.join(self.tmp, "br"))
        tools = {t.name: t for t in daemon.tools(aim)}
        r = tools["aim_rooms"].handler({"action": "create", "title": "B", "invitees": []},
                                       self.ctx)
        aim.chat_rates[r["conversation"]] = shape.chat_rate(min_gap=0)
        tools["aim_send"].handler({"conversation": r["conversation"], "text": "a\nb"},
                                  self.ctx)
        self.assertTrue(wait_until(lambda: aim.conn.sent("toc_chat_send"), 5))
        self.assertIn("<BR>", aim.conn.sent("toc_chat_send")[0])

    def test_commands_are_events(self):
        im(self.aim, "/clear")
        im(self.aim, "/model opus")
        im(self.aim, "/frob")
        evs = self.wait()["conversations"][0]["events"]
        self.assertEqual([e["command"] for e in evs], ["/clear", "/model", "/frob"])
        self.assertIn("start this conversation over", evs[0]["hint"])
        self.assertEqual(evs[1]["argument"], "opus")

    def test_stop_drops_queued_output(self):
        im(self.aim, "hi")
        self.wait()
        self.aim.im_rate = shape.im_rate(min_gap=5)
        self.aim.im_rate.record()
        self.call("aim_send", conversation="im:eric", text="one")
        self.call("aim_send", conversation="im:eric", text="two")
        im(self.aim, "/stop")
        ev = self.wait()["conversations"][0]["events"][0]
        self.assertEqual(ev["command"], "/stop")
        time.sleep(0.3)
        self.assertEqual(self.aim.conn.sent("toc_send_im"), [])
        self.assertEqual(len(self.aim.outq), 0)

    def test_new_command_makes_a_room(self):
        im(self.aim, "/new Late Night")
        self.sent("toc_chat_invite")
        self.assertEqual(self.aim.conn.sent("toc_chat_invite")[0],
                         'toc_chat_invite 0 "Late Night" eric')
        r = self.wait()
        ids = [c["id"] for c in r["conversations"]]
        self.assertIn("room:late night", ids)
        origin = [c for c in r["conversations"] if c["id"] == "im:eric"][0]
        self.assertIn("Done by cima_mcp", origin["events"][0]["hint"])

    def test_invites_accepted_and_agents_marked(self):
        self.aim.on_event({"type": "chat_invite", "name": "Theirs", "room": 5, "from": "Eric",
                           "text": "come"})
        self.assertEqual(self.aim.conn.sent("toc_chat_accept"), ["toc_chat_accept 5"])
        self.aim.on_event({"type": "chat_join", "room": 5, "name": "Theirs"})
        self.aim.on_event({"type": "chat_members", "room": 5, "inside": True,
                           "users": ["Claude", "Eric", "Local"]})
        self.aim.on_event({"type": "chat_in", "room": 5, "from": "Local", "whisper": False,
                           "text": "Claude: over to you"})
        self.aim.on_event({"type": "chat_in", "room": 5, "from": "Eric", "whisper": False,
                           "text": "what do you all think"})
        g = self.wait()["conversations"][0]
        self.assertEqual(g["other_agents"], ["Local"])
        evs = g["events"]
        self.assertEqual(evs[0]["type"], "invited")
        msgs = [e for e in evs if e["type"] == "message"]
        self.assertTrue(msgs[0]["from_agent"])
        self.assertFalse(msgs[1]["addressed_to_you"])

    def test_rooms_rejoined_after_restart(self):
        self.call("aim_rooms", action="create", title="Kept", invitees=["Eric"])
        self.aim.on_event({"type": "chat_members", "room": 0, "inside": True,
                           "users": ["Eric"]})
        aim2 = make_aim(self.tmp)
        aim2._after_signon()
        self.assertEqual(aim2.conn.sent("toc_chat_join"), ['toc_chat_join 4 "Kept"'])
        self.assertTrue(wait_until(lambda: aim2.convs["room:kept"].chat_id is not None, 5))
        self.assertEqual(aim2.conn.sent("toc_chat_invite"), [])
        tools2 = {t.name: t for t in daemon.tools(aim2)}
        tools2["aim_rooms"].handler({"action": "leave", "conversation": "room:kept"}, self.ctx)
        aim2.on_event({"type": "chat_left", "room": 0})
        aim3 = make_aim(self.tmp)
        aim3._after_signon()
        self.assertEqual(aim3.conn.sent("toc_chat_join"), [])

    def test_instructions_from_the_config(self):
        text = self.aim.instructions()
        self.assertIn("You run in a test.", text)
        self.assertNotIn("PowerBook", text)
        with open(os.path.join(self.tmp, "machine"), "w") as f:
            f.write("The Mac running now: the 165.\n")
        self.assertIn("The Mac running now: the 165.", self.aim.instructions())
        aim = make_aim(self.tmp, share="/data/share", share_tool=True, artifacts=True,
                       web={"web_root": "/data/share/www", "artifacts_dir":
                            "/data/share/www/pages", "public_url": "http://chat.example/"})
        text = aim.instructions(acp=True)
        self.assertIn("Your working folder, /data/share,", text)
        self.assertIn("the link is http://chat.example/ followed by its path inside "
                      "/data/share/www", text)
        self.assertIn("/data/share/www/pages/x.html is http://chat.example/pages/x.html", text)
        self.assertIn("artifact_create", text)
        self.assertIn("the share tool", text)
        for word in ("192.0.2", "/share/cima", "http://cima.example/", "Artifacts"):
            self.assertNotIn(word, text)

    def test_status(self):
        self.aim.on_event({"type": "update_buddy", "name": "Eric", "online": True, "idle": 0,
                           "away": False})
        r = self.call("aim_status")
        self.assertEqual(r["buddies"][0]["name"], "Eric")
        self.call("aim_status", action="away", text="out")
        self.assertEqual(self.aim.conn.sent("toc_set_away"), ['toc_set_away "out"'])


class OverUnix(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="au")
        self.aim = make_aim(self.tmp)
        self.sock = os.path.join(self.tmp, "m.sock")
        self.httpd = mcp.serve_http(daemon.server(self.aim), None, None, token="t",
                                    unix=self.sock, mode=0o660)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        shutil.rmtree(self.tmp)

    def test_client_over_a_unix_socket(self):
        import stat
        self.assertEqual(stat.S_IMODE(os.stat(self.sock).st_mode), 0o660)
        c = mcp.Client("unix:" + self.sock, "t")
        c.initialize()
        names = [t["name"] for t in c.request("tools/list")["tools"]]
        self.assertIn("aim_rooms", names)
        with self.assertRaises(urllib.error.HTTPError):
            bad = mcp.Client("unix:" + self.sock, "wrong")
            bad.initialize()

    def test_relay_to_a_unix_server(self):
        # the agent's side: lines on a Unix socket; cima_acp's side adds the token
        relay_path = os.path.join(self.tmp, "r.sock")
        relay = mcp.UnixRelay(relay_path, "unix:" + self.sock, "t", mode=0o660)
        import socket as so
        s = so.socket(so.AF_UNIX, so.SOCK_STREAM)
        s.connect(relay_path)
        f = s.makefile("rw")
        f.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"}}}) + "\n")
        f.flush()
        self.assertEqual(json.loads(f.readline())["id"], 1)
        f.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n")
        f.flush()
        self.assertIn("aim_status", json.dumps(json.loads(f.readline())))
        s.close()
        relay.close()


if __name__ == "__main__":
    unittest.main()

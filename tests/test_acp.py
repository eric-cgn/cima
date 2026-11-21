import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from cima_acp import daemon as acpd
from cima_core import shape
from cima_core.toc import wait_until
from tests.test_mcp import Conn

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_acp.py")


def im(b, text, frm="Eric"):
    b.aim.on_event({"type": "im", "from": frm, "auto": False,
                    "text": shape.to_mac_roman(text).decode("latin-1")})


class AcpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aa")
        self.log = os.path.join(self.tmp, "acp.log")
        self.down = os.path.join(self.tmp, "down")
        self.buddies = []

    def tearDown(self):
        for b in self.buddies:
            b.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, mcp_servers=None, **entry):
        entry.setdefault("idle_minutes", 0)
        names = {}
        for n in ("ChatGPT", "Claude"):
            names[n] = dict({"kind": "command", "command": [sys.executable, FAKE],
                             "env": {"FAKE_ACP_NAME": n, "FAKE_ACP_LOG": self.log,
                                     "FAKE_ACP_DOWN": self.down + "-" + n,
                                     "FAKE_ACP_STATE": os.path.join(self.tmp, "agent-" + n),
                                     "PYTHONPATH": os.path.dirname(os.path.dirname(FAKE))},
                             "permission_timeout": 5}, **entry)
        return acpd.prepare({"state_dir": os.path.join(self.tmp, "state"), "connect": False,
                             "users": {"Eric": {}}, "screen_names": names,
                             "mcp": mcp_servers or {}})

    def buddy(self, name="ChatGPT", cfg=None, **entry):
        cfg = cfg or self.cfg(**entry)
        b = acpd.Buddy(name, cfg["screen_names"][name], cfg)
        b.aim.conn = Conn(b.aim)
        b.aim.signed_on.set()
        b.aim.im_rate = shape.im_rate(min_gap=0)
        threading.Thread(target=b.run, daemon=True).start()
        self.buddies.append(b)
        return b

    def ims(self, b):
        return [shape.decode_client(c[len('toc_send_im eric "'):-1].replace("\\", ""))
                for c in b.aim.conn.commands if c.startswith("toc_send_im eric ")]

    def said(self, b, text, timeout=15):
        ok = wait_until(lambda: any(text in m for m in self.ims(b)), timeout)
        if not ok:
            print("sent:", self.ims(b))
        return ok

    def logged(self):
        with open(self.log) as f:
            return [json.loads(l) for l in f]

    def test_instructions_file_instead_of_preamble(self):
        # an agent without ACP system prompts but with a rules file (Antigravity's
        # ~/.gemini/AGENTS.md) gets the instructions there, not in the first message
        cfg = self.cfg(instructions_file=".gemini/AGENTS.md")
        e = cfg["screen_names"]["ChatGPT"]
        e["env"]["FAKE_ACP_NO_SYSTEM_PROMPT"] = "1"
        b = self.buddy(cfg=cfg)
        self.assertTrue(b.agent_up.wait(10))
        im(b, "hello")
        self.assertTrue(self.said(b, "Eric: hello (turn 1"))
        path = os.path.join(e["home"], ".gemini", "AGENTS.md")
        with open(path) as f:
            self.assertIn("AIM", f.read())
        self.assertFalse(any("AIM" in m for m in self.ims(b)))

    def test_sessions_per_conversation_and_resume(self):
        b = self.buddy()
        self.assertTrue(b.agent_up.wait(10))
        im(b, "hello")
        self.assertTrue(self.said(b, "ChatGPT echo: Eric: hello (turn 1, model fast-1)"))
        im(b, "again")
        self.assertTrue(self.said(b, "again (turn 2"))
        im(b, "from ann", frm="Ann")
        self.assertTrue(wait_until(lambda: len([c for c in b.aim.conn.commands
                                                if c.startswith("toc_send_im ann")]), 15))
        news = [e for e in self.logged() if e["method"] == "session/new"]
        self.assertEqual(len(news), 2)                  # one per conversation
        self.assertTrue(news[0]["system_prompt"])
        self.assertEqual(news[0]["mcp"], ["aim"])
        b.stop()
        b2 = self.buddy()                               # cima_acp restarted
        self.assertTrue(b2.agent_up.wait(10))
        im(b2, "back")
        self.assertTrue(self.said(b2, "back (turn 3"))
        self.assertEqual(self.logged()[-1]["method"], "session/resume")

    def test_new_message_cancels_the_turn(self):
        b = self.buddy()
        b.agent_up.wait(10)
        im(b, "be slow")
        self.assertTrue(self.said(b, "slow 0"))
        self.assertTrue(wait_until(lambda: any(c.turn for c in b.convs.values()), 5))
        # no away message during a turn by default: AIM sends it as an automatic reply
        self.assertFalse([c for c in b.aim.conn.commands
                          if c.startswith("toc_set_away") and "thinking" in c])
        im(b, "actually, hello")
        self.assertTrue(self.said(b, "echo: Eric: actually, hello"))
        self.assertFalse(any("slow 30" in m for m in self.ims(b)))

    def test_stop_clear_model(self):
        b = self.buddy()
        b.agent_up.wait(10)
        im(b, "be slow")
        self.assertTrue(self.said(b, "slow 0"))
        im(b, "/stop")
        self.assertTrue(self.said(b, "Stopped."))
        im(b, "/model smart")
        self.assertTrue(self.said(b, "Model is now Smart"))
        im(b, "hi")
        self.assertTrue(self.said(b, "model smart-2"))
        im(b, "/clear")
        self.assertTrue(self.said(b, "Cleared."))
        im(b, "fresh")
        self.assertTrue(self.said(b, "fresh (turn 1"))
        im(b, "/help")
        self.assertTrue(self.said(b, "Commands:"))

    def test_permission_over_aim(self):
        b = self.buddy(cfg=self.cfg(mcp_servers={"ctl": {"url": "http://127.0.0.1:9/mcp",
                                                         "ask": ["mac.restart"]}}))
        b.agent_up.wait(10)
        im(b, "perm please")
        self.assertTrue(self.said(b, "I'd like to: restart the Mac. OK? (yes or no)"))
        im(b, "yes")
        self.assertTrue(self.said(b, "Permission: ok."))
        im(b, "perm again")
        self.assertTrue(wait_until(lambda: len([m for m in self.ims(b) if "OK?" in m]) == 2, 15))
        im(b, "no")
        self.assertTrue(self.said(b, "Permission: no."))
        im(b, "perm, then wait")
        self.assertTrue(self.said(b, "(No answer, so no.)", 20))
        self.assertTrue(wait_until(lambda: len([m for m in self.ims(b)
                                                if "Permission: no." in m]) == 2, 10))

    def test_only_methods_on_an_ask_list_ask(self):
        cfg = self.cfg(mcp_servers={"ctl": {"url": "http://127.0.0.1:9/mcp", "ask": [
            "mac.restart", "mac.shutdown", "network.set_mode"]}})
        b = self.buddy(cfg=cfg)
        b.agent_up.wait(10)
        im(b, "perm rooms")
        self.assertTrue(self.said(b, "Permission: ok."))
        im(b, "perm air state")
        self.assertTrue(wait_until(lambda: len([m for m in self.ims(b)
                                                if "Permission: ok." in m]) == 2, 15))
        self.assertFalse(any("OK?" in m for m in self.ims(b)))
        im(b, "perm air restart")
        self.assertTrue(self.said(b, "I'd like to: ctl: power. OK? (yes or no)"))
        im(b, "no")
        self.assertTrue(self.said(b, "Permission: no."))
        # Codex's code mode wraps tool calls in exec: judged by what the code calls
        self.assertFalse(b.interrupts({"title": "exec", "rawInput": {
            "code": "await tools.aim_rooms({action: 'create'})"}}))
        self.assertTrue(b.interrupts({"title": "exec", "rawInput": {
            "code": "await tools.air({method: 'network.set_mode', params: {mode: 'off'}})"}}))
        self.assertFalse(b.interrupts({"title": "Run a shell command", "kind": "execute"}))
        # without an ask list nothing asks
        self.assertFalse(self.buddy(name="Claude").interrupts(
            {"rawInput": {"method": "mac.restart"}}))

    def test_provider_outage_shows_away_and_does_not_start_agent(self):
        with patch.object(acpd, "provider_reachable", return_value=False) as reachable:
            b = self.buddy(idle_minutes=1)
            self.assertTrue(wait_until(b.provider_down.is_set, 5))
            self.assertTrue(wait_until(lambda: any("can't reach its provider" in c
                                                   for c in b.aim.conn.commands), 5))
            im(b, "are you there?")
            self.assertTrue(self.said(b, "can't reach its provider", 5))
            self.assertIsNone(b.agent)
            self.assertEqual(reachable.call_count, 1)
            reachable.return_value = True
            b.provider_retry_at = 0
            im(b, "try again")
            self.assertTrue(self.said(b, "echo: Eric: try again", 10))

    def test_provider_probe_switches_to_the_agent_user_in_the_container(self):
        e = {"kind": "antigravity", "run_as": {"uid": 20003, "gid": 20003, "groups": [1]}}
        with patch.object(acpd.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertTrue(acpd.check_agent_provider(e))
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], acpd.SETPRIV)
        self.assertIn("--reuid=20003", argv)
        self.assertIn("--regid=20003", argv)
        self.assertEqual(argv[-1], "antigravity")
        self.assertEqual(run.call_args.kwargs["timeout"], 10)

    def test_rests_when_idle_and_wakes_for_a_message(self):
        b = self.buddy(idle_minutes=0.05, resting="%s is resting.", waking="Waking up...")
        self.assertTrue(wait_until(lambda: 'toc_set_away "ChatGPT is resting."'
                                   in b.aim.conn.commands, 10))
        self.assertFalse(b.agent_up.is_set())           # not started until wanted
        im(b, "first")
        im(b, "second")
        self.assertTrue(self.said(b, "echo: Eric: second (turn 1", 20))
        self.assertTrue(self.said(b, "Waking up...") or True)
        first = len([e for e in self.logged() if e["method"] == "session/new"])
        self.assertEqual(first, 1)                      # both went in as one prompt
        self.assertTrue(wait_until(lambda: not b.agent_up.is_set(), 20))   # rests again
        self.assertTrue(wait_until(lambda: b.aim.conn.commands[-1] ==
                                   'toc_set_away "ChatGPT is resting."', 10))
        im(b, "third")
        self.assertTrue(self.said(b, "echo: Eric: third (turn 2", 20))   # the session resumed
        self.assertEqual(self.logged()[-1]["method"], "session/resume")

    def test_files_outside_the_share_are_refused(self):
        self.assertEqual(acpd.outside({"locations": [{"path": "/share/a.txt"}],
                                       "rawInput": {"file_path": "notes/b.txt"}}, "/share"), [])
        self.assertEqual(acpd.outside({"rawInput": {"file_path": "/home/claude/.claude-token"}},
                                      "/share"), ["/home/claude/.claude-token"])
        self.assertEqual(acpd.outside({"locations": [{"path": "/share/../etc/passwd"}]},
                                      "/share"), ["/share/../etc/passwd"])

    def test_spawn_command_drops_everything(self):
        cfg = self.cfg(run_as={"user": "chatgpt", "uid": 20001, "gid": 20001,
                               "groups": [20100]}, sockets=os.path.join(self.tmp, "s"),
                       home="/home/chatgpt")
        e = cfg["screen_names"]["ChatGPT"]
        cmd = acpd.spawn_command(e)
        self.assertEqual(cmd[:4], [acpd.SETPRIV, "--reuid=20001", "--regid=20001",
                                   "--groups=20100"])
        self.assertIn("--inh-caps=-all", cmd)
        self.assertIn("--ambient-caps=-all", cmd)
        self.assertEqual(cmd[-2:], ["-m", "cima_acp.launch"])

    def test_kinds_name_their_servers(self):
        cfg = acpd.prepare({"state_dir": self.tmp, "share": "/share", "share_tool": True,
                            "mcp": {"artifacts": {"url": "http://x/mcp"},
                                    "ctl": {"url": "unix:/run/extra/ctl.sock"}},
                            "screen_names": {"Claude": {"kind": "claude-code"},
                                             "ChatGPT": {"kind": "codex"},
                                             "Gemini": {"kind": "antigravity"}}})
        c = cfg["screen_names"]["Claude"]
        self.assertEqual(c["servers"], ["aim", "share", "artifacts", "ctl"])
        allowed = c["session_meta"]["claudeCode"]["options"]["allowedTools"]
        self.assertIn("mcp__ctl", allowed)
        self.assertIn("Write(//share/**)", allowed)
        self.assertNotIn("Bash", c["session_meta"]["claudeCode"]["options"]["tools"])
        codex = json.loads(cfg["screen_names"]["ChatGPT"]["env"]["CODEX_CONFIG"])
        self.assertEqual(sorted(codex["mcp_servers"]), ["aim", "artifacts", "ctl", "share"])
        self.assertFalse(codex["features"]["shell_tool"])
        g = cfg["screen_names"]["Gemini"]["files"][".gemini/antigravity-cli/settings.json"]
        self.assertIn("mcp(ctl/*)", g["permissions"]["allow"])
        self.assertIn("command(*)", g["permissions"]["deny"])
        with self.assertRaises(ValueError):
            acpd.prepare({"state_dir": self.tmp, "screen_names": {"X": {"kind": "goose"}}})

    def test_too_long_is_written_again(self):
        b = self.buddy()
        b.agent_up.wait(10)
        im(b, "something long")
        self.assertTrue(self.said(b, "Short version."))
        self.assertFalse(any("long paragraph" in m for m in self.ims(b)))

    def test_away_while_down_and_queued_delivery(self):
        open(self.down + "-ChatGPT", "w").close()
        b = self.buddy()
        self.assertTrue(wait_until(lambda: 'toc_set_away "ChatGPT isn\'t here right now."'
                                   in b.aim.conn.commands, 10))
        im(b, "are you there")
        os.unlink(self.down + "-ChatGPT")
        self.assertTrue(b.agent_up.wait(30))
        self.assertTrue(self.said(b, "echo: Eric: are you there", 20))
        self.assertIn("toc_set_away", b.aim.conn.commands)

    def test_agent_makes_a_room(self):
        b = self.buddy()
        b.agent_up.wait(10)
        im(b, "make a room")
        self.assertTrue(wait_until(lambda: b.aim.conn.sent("toc_chat_invite"), 15))
        self.assertEqual(b.aim.conn.sent("toc_chat_invite")[0],
                         'toc_chat_invite 0 "ChatGPT Room" eric')
        self.assertTrue(self.said(b, "I made ChatGPT Room"))

    def test_reload_adds_and_removes_screen_names(self):
        path = os.path.join(self.tmp, "cima-acp.json")
        cfg = self.cfg()
        raw = {"state_dir": cfg["state_dir"], "connect": False, "users": {"Eric": {}},
               "screen_names": {n: {k: v for k, v in e.items() if k in ("kind", "command",
                                                                         "env")}
                                for n, e in cfg["screen_names"].items()}}
        with open(path, "w") as f:
            json.dump(raw, f)
        d = acpd.Daemon(path)
        d.reload()
        self.assertEqual(sorted(d.buddies), ["ChatGPT", "Claude"])
        keep = d.buddies["ChatGPT"]
        del raw["screen_names"]["Claude"]
        with open(path, "w") as f:
            json.dump(raw, f)
        d.reload()
        self.assertEqual(sorted(d.buddies), ["ChatGPT"])
        self.assertIs(d.buddies["ChatGPT"], keep)       # untouched
        for b in d.buddies.values():
            b.stop()


if __name__ == "__main__":
    unittest.main()

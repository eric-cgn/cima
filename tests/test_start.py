"""cima_start: the container's configuration, what each component is given from it, the
firewall's rules and the seccomp profile."""

import json
import os
import unittest

from cima_start import config as conf
from cima_start import firewall, seccomp

BASE = {"public_host": "192.0.2.10", "share": {"path": "/share", "tool": True},
        "web": {"web_root": "/share/cima", "artifacts_dir": "/share/cima/artifacts",
                "public_url": "http://cima.example"},
        "agents": {"ChatGPT": {"kind": "codex"}, "Claude": {"kind": "claude-code"},
                   "Gemini": {"kind": "antigravity", "idle_minutes": 5}},
        "mcp": {"ctl": {"url": "unix:/run/extra/ctl.sock", "ask": ["mac.restart"],
                        "agents": ["Claude"]}}}


def cfg(**kw):
    raw = json.loads(json.dumps(BASE))
    raw.update(kw)
    return conf.prepare(raw)


class Config(unittest.TestCase):
    def test_defaults_and_links(self):
        c = cfg()
        self.assertFalse(c["auth"])
        self.assertEqual(c["web"]["public_url"], "http://cima.example/")
        self.assertEqual(c["web"]["http_port"], 8000)

    def test_refusals(self):
        for bad in ({"public_host": None}, {"nonsense": 1},
                    {"web": {"web_root": "/share/cima", "artifacts_dir": "/share/other",
                             "public_url": "http://x/"}},
                    {"web": {"web_root": "/etc", "artifacts_dir": "/etc/a",
                             "public_url": "http://x/"}},
                    {"web": {"web_root": "/share/a", "artifacts_dir": "/share/a",
                             "public_url": "http://x/", "http_port": 80}},
                    {"agents": {"A": {"kind": "codex"}, "B": {"kind": "codex"}}},
                    {"agents": {"A": {"kind": "goose"}}},
                    {"agents": {"A": {"kind": "codex", "run_as": {"uid": 0}}}},
                    {"mcp": {"aim": {"url": "http://x/"}}},
                    {"mcp": {"x": {"url": "file:/etc/passwd"}}}):
            with self.assertRaises(conf.ConfigError, msg=bad):
                cfg(**bad)

    def test_what_cima_acp_gets(self):
        a = conf.acp_cfg(cfg(), "/home/cima", {})
        c = a["screen_names"]["Claude"]
        self.assertEqual(c["run_as"], {"user": "claude", "uid": 20002, "gid": 20002,
                                       "groups": [conf.SHARE_GID]})
        self.assertEqual((c["home"], c["sockets"]), ("/home/claude", "/run/cima-acp/claude"))
        self.assertIn("ctl", c["mcp"])
        self.assertNotIn("ctl", a["screen_names"]["ChatGPT"]["mcp"])
        self.assertEqual(a["screen_names"]["Gemini"]["idle_minutes"], 5)
        self.assertEqual(a["mcp"]["artifacts"]["url"], "http://127.0.0.1:8793/mcp")
        self.assertEqual(a["web"]["public_url"], "http://cima.example/")
        self.assertTrue(a["share_tool"])
        os.environ["SHARE_GID"] = "1"
        try:
            g = conf.acp_cfg(cfg(), "/home/cima", {})["screen_names"]["Claude"]["run_as"]
            self.assertEqual(g["groups"], [1])
        finally:
            del os.environ["SHARE_GID"]

    def test_the_server_and_the_pages(self):
        e = conf.oscar_env(cfg(), "/home/cima")
        self.assertEqual(e["OSCAR_ADVERTISED_LISTENERS_PLAIN"], "LOCAL://192.0.2.10:5190")
        self.assertEqual(e["TOC_LISTENERS"], "127.0.0.1:9898")
        self.assertEqual(e["DISABLE_AUTH"], "true")
        self.assertEqual(conf.oscar_env(cfg(auth=True), "/h")["DISABLE_AUTH"], "false")
        a = conf.artifacts_cfg(cfg(), "/home/cima")
        self.assertEqual((a["http"], a["meta_dir"], a["mac_files"]),
                         ("0.0.0.0:8000", "/home/cima/artifacts", True))


class Firewall(unittest.TestCase):
    def test_rules(self):
        import ipaddress
        r = firewall.ruleset([20001, 20002, 20003], 20000,
                             [ipaddress.ip_address("127.0.0.11")])
        self.assertIn("meta skuid { 20001, 20002, 20003 } jump agents", r)
        self.assertIn("meta skuid 20000 jump server", r)
        agents = r[r.index("chain agents"):r.index("chain server")]
        self.assertLess(agents.index("ip daddr 127.0.0.11 accept"),
                        agents.index("127.0.0.0/8"))
        self.assertIn("fib daddr type local reject", agents)
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"):
            self.assertIn(net, agents)
        server = r[r.index("chain server"):]
        self.assertIn("ct state established,related accept", server)
        self.assertIn('oifname "lo" accept', server)
        self.assertNotIn("jump agents", server)
        self.assertIn('oifname "lo" accept\n\t\treject\n', server)


class Seccomp(unittest.TestCase):
    def test_uid_changes_only_to_our_users(self):
        base = {"defaultAction": "SCMP_ACT_ERRNO", "syscalls": [
            {"names": ["read", "setuid", "setresuid", "setgroups"], "action": "SCMP_ACT_ALLOW"}]}
        p = seccomp.narrowed(base, [20000, 20001])
        self.assertEqual(p["syscalls"][0]["names"], ["read", "setgroups"])
        rules = [r for r in p["syscalls"] if r["names"] == ["setresuid"]]
        self.assertEqual(len(rules), 4)
        vals = {tuple(a["valueTwo"] for a in r["args"]) for r in rules}
        self.assertIn((20001, 20001, 20001), vals)
        self.assertIn((20001, 20001, 0xFFFFFFFF), vals)
        self.assertNotIn(0, {v[0] for v in vals})
        shipped = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "conf", "seccomp.json")
        with open(shipped) as f:
            prof = json.load(f)
        allowed = {n for r in prof["syscalls"] if not r.get("args") for n in r["names"]}
        self.assertFalse(allowed & seccomp.GONE)


if __name__ == "__main__":
    unittest.main()

"""The container's one configuration file, /etc/cima/config.json, and what each
component is given from it.

    {
      "public_host": "192.0.2.10",          the address clients reach (OSCAR's BOS address)
      "auth": false,                        true: screen names need accounts and passwords
      "users": {"Eric": {"about": "AIM 4.7 on Mac OS 9"}},
      "share": {"path": "/share", "tool": true, "mac_files": true},
      "web": {"web_root": "/share/cima", "artifacts_dir": "/share/cima/artifacts",
              "public_url": "http://cima.example/", "http_port": 8000},
      "agents": {"ChatGPT": {"kind": "codex"}, "Claude": {"kind": "claude-code"},
                 "Gemini": {"kind": "antigravity"}},
      "mcp": {"NAME": {"url": "unix:/run/extra/x.sock", "token_file": "/etc/cima/x.token",
                       "ask": ["method.that.asks"], "title": "what it is", "agents": ["Claude"]}},
      "instructions": {"text": "...", "files": ["/run/extra/now.txt"]},
      "firewall": true
    }

The users inside the container are fixed (the image makes them): cima (20000) for every
server-side program, and one per kind of agent: chatgpt (codex), claude (claude-code),
gemini (antigravity), each with its home in /home. The share's group is 20100 unless
SHARE_GID (the environment) says otherwise.
"""

import copy
import json
import os

SERVER_USER = ("cima", 20000)
AGENT_USERS = {"codex": ("chatgpt", 20001), "claude-code": ("claude", 20002),
               "antigravity": ("gemini", 20003)}
SHARE_GID = 20100
HOMES = "/home"
RUN = "/run/cima"             # generated configs and tokens (cima's, 0700)
SOCKETS = "/run/cima-acp"            # one folder per agent: its MCP sockets, its rules file
CONFIG = "/etc/cima/config.json"
TOC_PORT = 9898
API_PORT = 8080
ARTIFACTS_PORT = 8793
OSCAR_PORT = 5190

DEFAULTS = {
    "public_host": None,
    "auth": False,
    "users": {},
    "share": {"path": "/share", "tool": False, "mac_files": True},
    "web": None,
    "agents": {},
    "mcp": {},
    "instructions": {"text": "", "files": []},
    "firewall": True,
    "oscar": {},
}
WEB_DEFAULTS = {"http_port": 8000, "creator": "MOSS", "max_html": 64 * 1024,
                "max_image": 256 * 1024}
AGENT_KEYS = ("kind", "model", "idle_minutes", "profile", "away", "busy", "resting",
              "waking", "budget", "turn_timeout", "permission_timeout", "on_message_during_turn",
              "command", "env", "password")


class ConfigError(ValueError):
    pass


def load(path=CONFIG):
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigError("%s: %s" % (path, e))
    return prepare(raw)


def inside(path, root):
    path, root = os.path.normpath(path), os.path.normpath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def prepare(raw):
    if not isinstance(raw, dict):
        raise ConfigError("the configuration is a JSON object")
    cfg = copy.deepcopy(DEFAULTS)
    for k, v in raw.items():
        if k not in DEFAULTS:
            raise ConfigError("unknown setting %r" % k)
        if isinstance(DEFAULTS[k], dict) and isinstance(v, dict) and k in ("share",
                                                                           "instructions"):
            cfg[k].update(v)
        else:
            cfg[k] = v
    if not cfg["public_host"]:
        raise ConfigError("public_host: the address clients reach the server at")
    share = cfg["share"]["path"]
    if not share or not os.path.isabs(share):
        raise ConfigError("share.path must be an absolute path")
    if cfg["web"] is not None:
        web = dict(WEB_DEFAULTS, **cfg["web"])
        for k in ("web_root", "artifacts_dir", "public_url"):
            if not web.get(k):
                raise ConfigError("web.%s is required" % k)
        if not inside(web["artifacts_dir"], web["web_root"]):
            raise ConfigError("web.artifacts_dir must be inside web.web_root")
        own = os.path.join(HOMES, SERVER_USER[0])
        if not (inside(web["web_root"], share) or inside(web["web_root"], own)):
            raise ConfigError("web.web_root must be on the share (or in cima's home)")
        if not web["public_url"].endswith("/"):
            web["public_url"] += "/"
        if not isinstance(web["http_port"], int) or not 1024 <= web["http_port"] < 65536:
            raise ConfigError("web.http_port: 1024 to 65535 (publish 80 from the host)")
        cfg["web"] = web
    kinds = {}
    for name, a in cfg["agents"].items():
        kind = (a or {}).get("kind")
        if kind not in AGENT_USERS:
            raise ConfigError("agents.%s.kind must be one of %s" % (name, ", ".join(AGENT_USERS)))
        if kind in kinds:
            raise ConfigError("agents.%s: %s is already %s's (one screen name per kind: each "
                              "kind has its own user)" % (name, kind, kinds[kind]))
        kinds[kind] = name
        bad = set(a) - set(AGENT_KEYS)
        if bad:
            raise ConfigError("agents.%s: unknown %s" % (name, ", ".join(sorted(bad))))
    for name, m in cfg["mcp"].items():
        if name in ("aim", "share", "artifacts"):
            raise ConfigError("mcp.%s: that name is cima' own" % name)
        if not isinstance(m, dict) or not str(m.get("url", "")).startswith(
                ("http://", "unix:")):
            raise ConfigError("mcp.%s.url: http://... or unix:/path" % name)
    return cfg


def share_gid():
    try:
        return int(os.environ.get("SHARE_GID") or SHARE_GID)
    except ValueError:
        raise ConfigError("SHARE_GID must be a number")


def oscar_env(cfg, home):
    """Open OSCAR Server's settings: OSCAR on every address (the container's), the rest on
    loopback; the BOS address it hands out is public_host."""
    env = {
        "OSCAR_LISTENERS": "LOCAL://0.0.0.0:%d" % OSCAR_PORT,
        "OSCAR_ADVERTISED_LISTENERS_PLAIN": "LOCAL://%s:%d" % (cfg["public_host"], OSCAR_PORT),
        "TOC_LISTENERS": "127.0.0.1:%d" % TOC_PORT,
        "API_LISTENER": "127.0.0.1:%d" % API_PORT,
        "WEBAPI_ENABLED": "false",
        "WEBAPI_LISTENERS": "127.0.0.1:8081",
        "ICQ_LEGACY_ENABLED": "false",
        "ICQ_LEGACY_UDP_LISTENER": "127.0.0.1:4000",
        "DISABLE_AUTH": "false" if cfg["auth"] else "true",
        "DISABLE_MULTI_LOGIN_NOTIF": "true",
        "DB_PATH": os.path.join(home, "oscar", "oscar.sqlite"),
        "LOG_LEVEL": "info",
        "ICBM_LEGACY_CHARSET": "Windows1252",
    }
    env.update({k: str(v) for k, v in (cfg.get("oscar") or {}).items()})
    return env


def artifacts_cfg(cfg, home):
    w = cfg["web"]
    return {"listen": "127.0.0.1:%d" % ARTIFACTS_PORT, "web_root": w["web_root"],
            "artifacts_dir": w["artifacts_dir"], "public_url": w["public_url"],
            "http": "0.0.0.0:%d" % w["http_port"],
            "meta_dir": os.path.join(home, "artifacts"),
            "mac_files": bool(cfg["share"].get("mac_files")) and
            inside(w["artifacts_dir"], cfg["share"]["path"]),
            "creator": w["creator"], "max_html": w["max_html"], "max_image": w["max_image"]}


def acp_cfg(cfg, home, passwords, run=RUN):
    """cima_acp's settings: one screen name per agent, each run as its kind's user."""
    gid = share_gid()
    mcp = {}
    if cfg["web"]:
        mcp["artifacts"] = {"url": "http://127.0.0.1:%d/mcp" % ARTIFACTS_PORT,
                            "token_file": os.path.join(run, "artifacts.token"),
                            "title": "web pages"}
    for n, m in cfg["mcp"].items():
        mcp[n] = {k: m[k] for k in ("url", "token_file", "ask", "title") if k in m}
    names = {}
    for name, a in cfg["agents"].items():
        user, uid = AGENT_USERS[a["kind"]]
        e = {k: v for k, v in a.items() if k in AGENT_KEYS}
        e["password"] = passwords.get(name, "agent")
        e["run_as"] = {"user": user, "uid": uid, "gid": uid, "groups": [gid]}
        e["home"] = os.path.join(HOMES, user)
        e["sockets"] = os.path.join(SOCKETS, user)
        e["mcp"] = ["aim", "share", "artifacts"] + [
            n for n, m in cfg["mcp"].items() if m.get("agents") in (None, "all") or
            name in (m.get("agents") or [])]
        names[name] = e
    return {"server": {"host": "127.0.0.1", "port": TOC_PORT},
            "state_dir": os.path.join(home, "cima-acp"),
            "users": cfg["users"], "mcp": mcp, "screen_names": names,
            "share": cfg["share"]["path"], "share_tool": bool(cfg["share"].get("tool")),
            "web": {k: cfg["web"][k] for k in ("web_root", "artifacts_dir", "public_url")}
            if cfg["web"] else None,
            "instructions": cfg["instructions"]}

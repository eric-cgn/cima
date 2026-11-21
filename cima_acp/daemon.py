"""cima_acp: AIM screen names driven by ACP agents.

One daemon, several screen names. Each has its AIM connection (cima_mcp's Aim: TOC, rooms
kept across restarts, shaping, rate limits), its own agent process (an ACP agent over
stdio: Codex, Claude Code, Antigravity, any other), and one ACP session per AIM
conversation (an IM window or a Buddy Chat room). The AIM side drives the agent: a message
becomes session/prompt, the agent's session/update text goes back to AIM as it comes, a
message arriving mid-turn cancels the turn and is prompted with what came before it.

In the cima container each agent runs as a user of its own (run_as): cima_acp, which
holds CAP_SETUID and CAP_SETGID for this alone, starts it through setpriv and
cima_acp.launch with no capabilities. An agent with no turn for idle_minutes is stopped
(its buddy shows away) and started again by the next message for it.
"""

import collections
import copy
import datetime
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
import time

from cima_core import commands, mcp, shape
from cima_core.share import Share
from cima_core.toc import normalize
from cima_mcp import daemon as aimd
from cima_acp.acp import Agent, AcpError, env_for, secret_path

log = logging.getLogger("cima-acp")

# Where the image keeps the agents (build/image/Dockerfile)
AGENTS = "/opt/agents"
NODE = "/opt/node/bin/node"
MODULES = AGENTS + "/node_modules"
RELAY = "/opt/cima/bin/mcp-relay"
SETPRIV = "/usr/bin/setpriv"
PATH = "/opt/node/bin:/usr/local/bin:/usr/bin:/bin"
KINDS = ("codex", "claude-code", "antigravity", "command")
PROVIDER_HOSTS = {
    "codex": ("chatgpt.com",),
    "claude-code": ("api.anthropic.com",),
    "antigravity": ("oauth2.googleapis.com", "cloudcode-pa.googleapis.com"),
}
PROVIDER_RETRY = 60


def provider_reachable(kind):
    """Check the provider's HTTPS endpoints without sending a request or credentials."""
    for host in PROVIDER_HOSTS.get(kind, ()):
        try:
            with socket.create_connection((host, 443), timeout=3):
                pass
        except OSError:
            return False
    return True

CLAUDE_BUILTINS = [
    "Agent", "AskUserQuestion", "Bash", "BashOutput", "EnterPlanMode", "ExitPlanMode",
    "KillShell", "LS", "LSP", "MultiEdit", "Monitor", "NotebookEdit", "SendMessage", "Skill",
    "SlashCommand", "Task", "TaskCreate", "TaskGet", "TaskList", "TaskOutput", "TaskStop",
    "TaskUpdate", "TodoWrite", "ToolSearch", "Workflow",
]
# Claude's file tools, on the share only (its working folder)
CLAUDE_FILES = ["Read", "Write", "Edit", "Glob", "Grep"]


def codex_settings(servers):
    """Codex 0.165's settings for a chat buddy: no shell, no browser, computer use, plugins
    or images; code mode left at Codex's default (turning it or its host off makes Codex warn
    "Code Mode is unavailable" in every session; cima_acp's permission rule reads inside its
    exec calls, so only the interrupting air methods ask); file edits in its
    working folder (the share); live web search; the tools of our MCP servers approved
    without asking."""
    return {
        "sandbox_mode": "workspace-write", "approval_policy": "on-request",
        "web_search": "live",
        "mcp_servers": {n: {"default_tools_approval_mode": "approve"} for n in servers},
        "features": {f: False for f in (
            "shell_tool", "unified_exec", "unified_exec_tty", "shell_snapshot", "computer_use",
            "browser_use", "browser_use_external", "in_app_browser", "apps", "plugins",
            "image_generation", "multi_agent", "hooks", "goals", "sleep_tool",
            "skill_mcp_dependency_install", "workspace_dependencies")},
    }


def toml(settings):
    """A flat settings dict with one level of tables, as TOML."""
    def value(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        return json.dumps(v)
    lines = ["# written by cima_acp at each start"]
    tables = []
    for k, v in settings.items():
        if isinstance(v, dict):
            tables.append((k, v))
        else:
            lines.append("%s = %s" % (k, value(v)))
    for name, t in tables:
        lines += ["", "[%s]" % name] + ["%s = %s" % (k, value(v)) for k, v in t.items()]
    return "\n".join(lines) + "\n"


def kind_defaults(kind, home, share="/share", servers=("aim",)):
    """The command, environment and session settings of each kind of agent (home: the
    agent's home; share: its working folder; servers: the names of its MCP servers). dirs
    and files are relative to the home."""
    servers = list(servers)
    if kind == "claude-code":
        on_share = "//%s/**" % share.strip("/")
        return {
            "command": [NODE, MODULES + "/@agentclientprotocol/claude-agent-acp/dist/index.js"],
            "dirs": [".claude"],
            "env": {"CLAUDE_CONFIG_DIR": home + "/.claude", "DISABLE_AUTOUPDATER": "1",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1"},
            # the long-lived token from `claude setup-token`, put there by cima-token
            "env_files": {"CLAUDE_CODE_OAUTH_TOKEN": ".claude-token"},
            "session_meta": {"claudeCode": {"options": {
                "tools": ["WebFetch", "WebSearch"] + CLAUDE_FILES,
                # our MCP servers' tools never ask (cima_acp asks for those on an ask list);
                # the file tools without asking on the share (cima_acp refuses them anywhere
                # else)
                "allowedTools": ["WebFetch", "WebSearch", "Glob", "Grep"] +
                                ["mcp__" + n for n in servers] +
                                ["%s(%s)" % (t, on_share) for t in ("Read", "Write", "Edit")],
                "disallowedTools": CLAUDE_BUILTINS,
                "settingSources": []}}},
        }
    if kind == "codex":
        settings = codex_settings(servers)
        return {
            "command": [NODE, MODULES + "/@agentclientprotocol/codex-acp/dist/index.js"],
            "dirs": [".codex"],
            "env": {"CODEX_HOME": home + "/.codex", "NO_BROWSER": "1",
                    "INITIAL_AGENT_MODE": "auto",
                    "CODEX_CONFIG": json.dumps(settings)},
            # the same in Codex's own config.toml, without the MCP servers (ACP gives them)
            "files": {".codex/config.toml": toml({k: v for k, v in settings.items()
                                                  if k != "mcp_servers"})},
        }
    if kind == "antigravity":
        # Google's Antigravity CLI in its own ACP mode. It keeps its Google sign-in (made
        # with `agy acp --login` as the agent's user) and settings under ~/.gemini.
        return {
            "command": [AGENTS + "/bin/agy", "acp", "--disable-telemetry"],
            "env": {"AGY_CLI_DISABLE_AUTO_UPDATE": "1"},
            # no ACP system prompt: the instructions go in its global rules file instead
            # (~/.gemini/AGENTS.md), rewritten before every new session
            "instructions_file": ".gemini/AGENTS.md",
            "dirs": [".gemini/antigravity-cli", ".gemini/config"],
            "files": {
                # no shell, no browser; file reads and writes in its workspace (the share:
                # allowNonWorkspaceAccess off), web reads and our MCP servers without
                # asking (cima_acp asks only for the methods on an ask list)
                ".gemini/antigravity-cli/settings.json": {
                    "permissions": {
                        "deny": ["command(*)", "unsandboxed(*)", "execute_url(*)",
                                 "download_url(*)"],
                        "allow": ["read_url(*)"] + ["mcp(%s/*)" % n for n in servers]},
                    "enableTerminalSandbox": True, "allowNonWorkspaceAccess": False,
                    "showTips": False, "showFeedbackSurvey": False},
                ".gemini/config/config.json": {"plugins": {"swarm": {"enabled": False}}},
            },
        }
    if kind == "command":
        return {}
    raise ValueError("kind must be one of " + ", ".join(KINDS))


def spawn_command(entry, command=None):
    """The agent's command line when it runs as a user of its own: setpriv switches to that
    user (cima_acp's CAP_SETUID and CAP_SETGID; the container's seccomp profile allows only
    the agents' ids) and drops every capability, inheritable and ambient included, so the
    agent has none; cima_acp.launch then writes its settings in its home and execs it."""
    ra = entry["run_as"]
    groups = ",".join(str(g) for g in ra.get("groups") or [])
    return [SETPRIV, "--reuid=%d" % ra["uid"], "--regid=%d" % ra["gid"],
            ("--groups=" + groups) if groups else "--clear-groups",
            "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--",
            *(command or [sys.executable, "-m", "cima_acp.launch"])]


def check_agent_provider(entry):
    """Probe with the same user and network permissions as the agent."""
    kind = entry["kind"]
    if kind not in PROVIDER_HOSTS or not entry["run_as"]:
        return provider_reachable(kind)
    argv = spawn_command(entry, [sys.executable, "-c",
                                 "import sys; from cima_acp.daemon import provider_reachable; "
                                 "sys.exit(0 if provider_reachable(sys.argv[1]) else 1)", kind])
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, cwd="/", timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def outside(tool_call, root):
    """The paths a tool call names that are not under root (the share): its locations, and
    the path arguments of the usual file tools."""
    paths = [loc.get("path") for loc in tool_call.get("locations") or []
             if isinstance(loc, dict)]
    raw = tool_call.get("rawInput")
    if isinstance(raw, dict):
        paths += [raw.get(k) for k in ("file_path", "path", "notebook_path", "AbsolutePath",
                                       "TargetFile", "absolute_path")]
    root = os.path.normpath(root)
    out = []
    for path in paths:
        if isinstance(path, str) and path:
            full = os.path.normpath(os.path.join(root, path))
            if full != root and not full.startswith(root + "/"):
                out.append(path)
    return out


def _share_handler(share):
    def call(args, ctx):
        r = share.call(args)
        if r.is_error:
            raise mcp.ToolError(r.content)
        return r.content
    return call


DEFAULTS = {
    "server": {"host": "127.0.0.1", "port": 9898},
    "state_dir": "/var/lib/cima-acp",
    "users": {},
    "mcp": {},                      # name -> {"url", "token_file", "ask", "title"}
    "screen_names": {},
    "share": None,                  # the agents' working folder (and where files may go)
    "share_tool": False,            # the built-in share tool (cima_core.share), as server "share"
    "web": None,                    # {"web_root", "artifacts_dir", "public_url"}
    "instructions": None,           # {"text", "files"}
}
NAME_DEFAULTS = {
    "kind": "command", "password": "agent", "mcp": None, "model": None,
    "away": "%s isn't here right now.", "busy": "",
    "resting": "%s is resting; send a message to wake it.", "waking": "Waking up...",
    "idle_minutes": 20, "run_as": None, "sockets": None,
    "on_message_during_turn": "cancel", "permission_timeout": 120, "turn_timeout": 600,
    "budget": {"per_day_prompts": 1000}, "session_meta": None, "profile": None,
}
HELP = ("Commands: /new [title] a room with me, /clear start over, /stop stop my reply, "
        "/model [name] show or change the model, /tools what I can use, /save save this chat "
        "to the share, /help this.")
WAKE_NOTICE = 4.0                   # seconds of waking before the user is told


def load(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    return prepare(cfg)


def server_names(cfg, entry):
    """The MCP servers a screen name's agent gets, as the agent sees their names: aim (its
    rooms), share (if on) and each configured one."""
    want = entry["mcp"]
    names = []
    if want is None or "rooms" in want or "aim" in want:
        names.append("aim")
    if cfg.get("share_tool") and cfg.get("share") and (want is None or "share" in want):
        names.append("share")
    for n in cfg["mcp"]:
        if want is None or n in want:
            names.append(n)
    return names


def prepare(cfg):
    for k, v in DEFAULTS.items():
        cfg.setdefault(k, copy.deepcopy(v))
    for name, e in cfg["screen_names"].items():
        for k, v in NAME_DEFAULTS.items():
            e.setdefault(k, copy.deepcopy(v))
        if e["kind"] not in KINDS:
            raise ValueError("%s: kind must be one of %s" % (name, ", ".join(KINDS)))
        e["home"] = e.get("home") or os.path.join(cfg["state_dir"], normalize(name), "home")
        if e["run_as"] and not e["sockets"]:
            raise ValueError("%s: run_as needs sockets" % name)
        e["servers"] = server_names(cfg, e)
        d = kind_defaults(e["kind"], e["home"], cfg.get("share") or e["home"], e["servers"])
        e.setdefault("command", d.get("command"))
        if not e["command"]:
            raise ValueError("%s: no command" % name)
        e["env"] = dict(d.get("env") or {}, **(e.get("env") or {}))
        e["env_files"] = dict(d.get("env_files") or {}, **(e.get("env_files") or {}))
        e["files"] = dict(d.get("files") or {}, **(e.get("files") or {}))
        e.setdefault("instructions_file", d.get("instructions_file"))
        e.setdefault("dirs", d.get("dirs") or [])
        e.setdefault("auth_method", d.get("auth_method"))
        if e["session_meta"] is None:
            e["session_meta"] = d.get("session_meta")
    return cfg


# ---------------------------------------------------------------------- one conversation

class Conv:
    def __init__(self, cid):
        self.id = cid
        self.queue = collections.deque()
        self.lock = threading.Lock()
        self.busy = False                   # a worker is running
        self.turn = None                    # the session id of a prompt in progress
        self.cancelled = threading.Event()
        self.stream = None
        self.refused = []
        self.permission = None              # {"event", "answer", "options"} while asking
        self.info = {}
        self.context = []
        self.config_options = None


class Buddy:
    """One screen name: its AIM connection, its agent, its sessions."""

    def __init__(self, name, entry, cfg, rooms_url_for=None):
        self.name = name
        self.norm = normalize(name)
        self.entry = entry
        self.cfg = cfg
        self.dir = os.path.join(cfg["state_dir"], self.norm)
        os.makedirs(self.dir, exist_ok=True)
        if not entry["run_as"]:
            os.makedirs(entry["home"], exist_ok=True)
        self.sessions_path = os.path.join(self.dir, "sessions.json")
        self.sessions = self._load_sessions()
        self.usage_path = os.path.join(self.dir, "usage.json")
        aim_cfg = aimd.prepare({
            "screen_name": name, "password": entry["password"], "server": cfg["server"],
            "state_dir": os.path.join(self.dir, "aim"), "users": cfg["users"],
            "agents": list(cfg["screen_names"]),
            "artifacts": "artifacts" in entry["servers"],
            "profile": entry.get("profile") and shape.render(entry["profile"]).decode("latin-1"),
            "share": cfg.get("share"),
            "share_tool": "share" in entry["servers"],
            "web": cfg.get("web"),
            "instructions": cfg.get("instructions"),
        })
        for k in ("soft_limit", "room_soft_limit", "room_max_lines", "room_lines", "max_message",
                  "room_ttl"):
            if k in cfg:
                aim_cfg[k] = cfg[k]
            if k in entry:
                aim_cfg[k] = entry[k]
        self.aim = aimd.Aim(aim_cfg, connect=cfg.get("connect", True))
        self.convs = {}
        self.by_session = {}                # session id -> Conv
        self.agent = None
        self.agent_up = threading.Event()
        self.stopping = threading.Event()
        self.wanted = threading.Event()     # a message wants the agent: start it
        self.provider_down = threading.Event()
        self.provider_retry_at = 0
        self.resting = entry["idle_minutes"] > 0    # stopped for being idle (or not yet woken)
        self.last_active = time.monotonic()
        self.ask = [m.lower() for s in cfg["mcp"].values() for m in s.get("ask") or []]
        self.loading = set()                # session ids being loaded (their replay is not sent)
        self.mcp_token = secrets.token_hex(16)
        self.mcp_httpd = None
        self.mcp_url = None
        self.relays = []                    # run_as: the MCP servers' Unix sockets
        self.sockets = entry["sockets"]
        self.own = {}
        self._presence()

    # ------------------------------------------------------------------ state

    def _load_sessions(self):
        try:
            with open(self.sessions_path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_sessions(self):
        tmp = self.sessions_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.sessions, f)
        os.replace(tmp, self.sessions_path)

    def _budget_ok(self):
        today = datetime.date.today().isoformat()
        try:
            with open(self.usage_path) as f:
                u = json.load(f)
        except (OSError, ValueError):
            u = {}
        if u.get("day") != today:
            u = {"day": today, "prompts": 0}
        if u["prompts"] >= self.entry["budget"].get("per_day_prompts", 1000):
            return False
        u["prompts"] += 1
        with open(self.usage_path, "w") as f:
            json.dump(u, f)
        return True

    # ------------------------------------------------------------------ presence

    def _presence(self):
        if self.provider_down.is_set():
            text = self.provider_away()
        elif not self.agent_up.is_set():
            text = self.entry["resting"] if self.resting else self.entry["away"]
            text = text % self.name if "%s" in text else text
        elif any(c.turn for c in self.convs.values()) and self.entry["busy"]:
            text = self.entry["busy"]
        else:
            text = None
        if text != getattr(self, "_away", "unset"):
            if self.aim.set_away(text):     # else it goes out at sign-on (aim.away)
                self._away = text

    def provider_away(self):
        return "%s can't reach its provider right now. Please try again later." % self.name

    def check_provider(self):
        if time.monotonic() < self.provider_retry_at:
            return False
        if check_agent_provider(self.entry):
            self.provider_down.clear()
            return True
        self.provider_retry_at = time.monotonic() + PROVIDER_RETRY
        self.provider_down.set()
        self._presence()
        return False

    # ------------------------------------------------------------------ the rooms tool

    def start_mcp(self):
        """Our own MCP servers for this agent, on loopback with a token of their own: aim
        (its rooms and status) and share (the share tool, when on). With run_as, every
        server the agent gets is also a Unix socket in its sockets folder (the folder's
        group is the agent's): the agent's stdio relay connects there, and cima_acp adds the
        token, so the agent never holds one."""
        tools = [t for t in aimd.tools(self.aim) if t.name in ("aim_rooms", "aim_status")]
        own = {"aim": mcp.Server("aim", aimd.VERSION, "Your AIM rooms and status, as %s."
                                 % self.name, tools)}
        if "share" in self.entry["servers"]:
            share = Share({"root": self.cfg["share"], "writable": True})
            own["share"] = mcp.Server("share", aimd.VERSION, share.description, [
                mcp.Tool("share", share.description, share.schema, _share_handler(share))])
        for n, server in own.items():
            httpd = mcp.serve_http(server, "127.0.0.1", 0, token=self.mcp_token)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.own[n] = (httpd, "http://127.0.0.1:%d/mcp" % httpd.server_address[1])
        self.mcp_httpd = self.own["aim"][0]
        self.mcp_url = self.own["aim"][1]
        if self.entry["run_as"]:
            for n, (url, tok) in self.mcp_targets().items():
                self.relays.append(mcp.UnixRelay(os.path.join(self.sockets, n + ".sock"),
                                                 url, tok, mode=0o660))

    def mcp_targets(self):
        """name -> (url, token) of the MCP servers this screen name's agent gets."""
        servers = {}
        for n in self.entry["servers"]:
            if n in self.own:
                servers[n] = (self.own[n][1], self.mcp_token)
                continue
            s = self.cfg["mcp"].get(n)
            if s:
                tok = None
                if s.get("token_file"):
                    with open(secret_path(s["token_file"])) as f:
                        tok = f.readline().strip()
                servers[n] = (s["url"], tok)
        return servers

    def mcp_servers(self):
        """The MCP servers for session/new. run_as: each a stdio relay to its Unix socket
        (cima_acp adds the token). Else HTTP if the agent takes it, else the host's stdio
        relay with the token in a private file."""
        out = []
        servers = self.mcp_targets()
        if self.entry["run_as"]:
            return [{"name": n, "command": RELAY,
                     "args": [os.path.join(self.sockets, n + ".sock")], "env": []}
                    for n in servers]
        for n, (url, tok) in servers.items():
            if self.agent.http_mcp() and url.startswith("http"):
                out.append({"type": "http", "name": n, "url": url, "headers":
                            [{"name": "Authorization", "value": "Bearer " + tok}] if tok else []})
            else:
                tf = os.path.join(self.dir, "%s.mcp-token" % n)
                fd = os.open(tf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write((tok or "") + "\n")
                out.append({"name": n, "command": sys.executable,
                            "args": ["-m", "cima_mcp", "stdio", "--url", url, "--token-file", tf],
                            "env": [{"name": "PYTHONPATH", "value": os.environ.get(
                                "PYTHONPATH", os.path.dirname(os.path.dirname(
                                    os.path.abspath(__file__))))}]})
        return out

    # ------------------------------------------------------------------ the agent process

    def run(self):
        self.start_mcp()
        threading.Thread(target=self._dispatch, daemon=True).start()
        idle = self.entry["idle_minutes"] * 60
        if not idle:
            self.wanted.set()               # always on: started now, never rests
        backoff = 2
        if idle:
            self.check_provider()
        while not self.stopping.is_set():
            while not self.wanted.wait(1):  # resting until a message wants the agent
                self._presence()            # (again: the AIM side may sign on later)
                if self.stopping.is_set():
                    return
            if not self.check_provider():
                if idle:
                    self.wanted.clear()
                else:
                    self.stopping.wait(max(0, self.provider_retry_at - time.monotonic()))
                continue
            ended = threading.Event()
            rested = False
            try:
                self.agent = Agent(*self.agent_command(), self.on_update, self.on_request,
                                   ended.set, self.norm)
                t0 = time.monotonic()
                self.agent.start()
                self.authenticate()
                self.resting = False
                self.last_active = time.monotonic()
                self.agent_up.set()
                backoff = 2
                log.info("%s: agent up (%s) in %.2f s", self.name,
                         ((self.agent.info or {}).get("agentInfo") or {}).get("name", "?"),
                         time.monotonic() - t0)
                self._presence()
                while not ended.wait(2):
                    if self.stopping.is_set():
                        break
                    if idle and self.idle_for() > idle:
                        log.info("%s: idle for %d s; resting", self.name, idle)
                        rested = True
                        break
            except (AcpError, OSError, ValueError) as e:
                log.warning("%s: agent did not start: %s", self.name, e)
                for line in (self.agent.early_stderr if self.agent else []):
                    log.warning("%s: agent stderr: %s", self.name, line)
            if rested:
                self.wanted.clear()
                self.resting = True
            self.agent_up.clear()
            if self.agent:
                self.agent.stop()
            self.by_session = {}
            for c in self.convs.values():
                c.config_options = None
                if c.turn:
                    c.cancelled.set()
            self._presence()
            if rested or self.stopping.is_set():
                continue
            if idle and not self.pending():
                # it stopped (or did not start) with nothing waiting: rest, and let the
                # next message start it again
                self.wanted.clear()
            log.info("%s: agent down; starting it again in %d s", self.name, backoff)
            self.stopping.wait(backoff)
            backoff = min(backoff * 2, 60)

    def agent_command(self):
        """(command, environment, working folder) of the agent process."""
        e = self.entry
        if not e["run_as"]:
            for d in e["dirs"]:
                os.makedirs(os.path.join(e["home"], d), mode=0o700, exist_ok=True)
            for rel, content in e["files"].items():   # ours: at each start
                path = os.path.join(e["home"], rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as f:
                    f.write(content if isinstance(content, str) else
                            json.dumps(content, indent=1))
            env = env_for(None, dict(e["env"], HOME=e["home"]), e["env_files"])
            return e["command"], env, e["home"]
        # as the agent's own user: cima_acp.launch writes the files in its home (cima_acp
        # cannot), reads its secrets there, and execs the command
        links = {}
        if e.get("instructions_file"):
            links[e["instructions_file"]] = os.path.join(
                self.sockets, os.path.basename(e["instructions_file"]))
        spec = {"command": e["command"], "dirs": e["dirs"],
                "files": {k: v if isinstance(v, str) else json.dumps(v, indent=1)
                          for k, v in e["files"].items()},
                "links": links, "env_files": e["env_files"], "oom_score_adj": 500,
                "umask": "0002", "cwd": self.cfg.get("share") or e["home"]}
        env = dict(e["env"], PATH=PATH, HOME=e["home"], USER=e["run_as"]["user"],
                   LOGNAME=e["run_as"]["user"], LANG="C.UTF-8",
                   PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   CIMA_LAUNCH=json.dumps(spec))
        return spawn_command(e), env, "/"

    def idle_for(self):
        """Seconds since the agent last had something to do; 0 while it has."""
        if any(c.turn or c.busy or c.permission for c in self.convs.values()):
            self.last_active = time.monotonic()
            return 0
        return time.monotonic() - self.last_active

    def pending(self):
        return any(c.queue or c.busy for c in self.convs.values())

    def authenticate(self):
        """Pick the configured sign-in method if the agent offers it (Gemini: the Google
        sign-in cached in its oauth_creds.json)."""
        want = self.entry.get("auth_method")
        offered = [m.get("id") for m in (self.agent.info or {}).get("authMethods") or []]
        if want and want in offered:
            self.agent.request("authenticate", {"methodId": want}, 120)

    def stop(self):
        self.stopping.set()
        if self.agent:
            self.agent.stop()
        self.aim.stopping.set()
        if self.aim.conn:
            self.aim.conn.close()
        if self.mcp_httpd:
            self.mcp_httpd.shutdown()
        for r in self.relays:
            r.close()

    # ------------------------------------------------------------------ from the agent

    def on_update(self, sid, update):
        if sid in self.loading:
            return                          # a replayed history: not sent again
        c = self.by_session.get(sid)
        if c is None or c.stream is None:
            return
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            if content.get("type") == "text" and not c.cancelled.is_set():
                for par in c.stream.feed(content.get("text", "")):
                    self.say(c, par)
        elif kind == "tool_call":
            log.info("%s: tool call (%s)", self.name, update.get("kind", "other"))
            for par in c.stream.flush():    # what came before the tool goes out first
                self.say(c, par)
        elif kind == "config_option_update":
            c.config_options = update.get("configOptions") or c.config_options

    def on_request(self, method, params):
        if method != "session/request_permission":
            raise AcpError("Not offered by this client.", -32601)
        c = self.by_session.get(params.get("sessionId"))
        options = params.get("options") or []
        if c is None:
            return {"outcome": {"outcome": "cancelled"}}
        reject = next((o for o in options if o.get("kind") == "reject_once"), None) or \
            next((o for o in options if o.get("kind", "").startswith("reject")), None)
        if self.entry["run_as"] and self.cfg.get("share"):
            off = outside(params.get("toolCall") or {}, self.cfg["share"])
            if off:
                log.info("%s: refused a tool call off the share", self.name)
                return {"outcome": {"outcome": "selected", "optionId": reject["optionId"]}} \
                    if reject else {"outcome": {"outcome": "cancelled"}}
        allow = next((o for o in options if o.get("kind") == "allow_once"), None) or \
            next((o for o in options if o.get("kind", "").startswith("allow")), None)
        if not self.interrupts(params.get("toolCall") or {}):
            pick = next((o for o in options if o.get("kind") == "allow_always"), None) or allow
            if pick is not None:
                log.info("%s: allowed without asking", self.name)
                return {"outcome": {"outcome": "selected", "optionId": pick["optionId"]}}
        title = (params.get("toolCall") or {}).get("title") or "use a tool"
        for par in c.stream.flush() if c.stream else []:
            self.say(c, par)
        ask = {"event": threading.Event(), "answer": None}
        c.permission = ask
        self.say(c, "I'd like to: %s. OK? (yes or no)" % title[:150])
        ask["event"].wait(self.entry["permission_timeout"])
        c.permission = None
        if c.cancelled.is_set():
            return {"outcome": {"outcome": "cancelled"}}
        ok = ask["answer"] is True
        pick = allow if ok else reject
        if pick is None:
            return {"outcome": {"outcome": "cancelled"}}
        if ask["answer"] is None:
            self.say(c, "(No answer, so no.)")
        return {"outcome": {"outcome": "selected", "optionId": pick["optionId"]}}

    def interrupts(self, tool_call):
        """Whether a permission request is for a method on an MCP server's ask list (an
        extra server's disruptive tools: a restart, a shutdown, a network change...). Only
        those are asked in AIM; everything else is allowed. The whole
        request is searched, so a call wrapped in code (Codex's code-mode exec) counts too."""
        blob = json.dumps(tool_call, ensure_ascii=False).lower()
        return any(m in blob for m in self.ask)

    # ------------------------------------------------------------------ to AIM

    def say(self, c, text, long=True):
        try:
            self.aim.send(c.id, text, long=long)
        except mcp.ToolError as e:
            if long:
                log.info("%s: not sent: %s", self.name, str(e)[:60])
            else:
                c.refused.append(str(e))

    # ------------------------------------------------------------------ dispatching

    def conv(self, cid):
        c = self.convs.get(cid)
        if c is None:
            c = self.convs[cid] = Conv(cid)
        return c

    def _dispatch(self):
        """AIM events in, to each conversation's worker; replies to a permission question
        and /stop act at once."""
        while not self.stopping.is_set():
            r = self.aim.wait(5)
            for g in r.get("conversations", []):
                c = self.conv(g["id"])
                c.info = {k: v for k, v in g.items() if k != "events"}
                for ev in g["events"]:
                    self.route(c, ev)

    def route(self, c, ev):
        if ev.get("type") == "message" and c.permission is not None and \
                not ev.get("from_agent"):
            text = ev.get("text", "").strip().lower()
            c.permission["answer"] = commands.is_yes(text)
            c.permission["event"].set()
            if commands.is_yes(text) or text.rstrip(".!") in ("no", "n", "nope"):
                return
        if ev.get("type") == "command" and ev.get("command") == "/stop":
            self.cancel(c)
            self.say(c, "Stopped." if c.turn else "Nothing to stop.")
            return
        speaks = ev.get("type") == "message" and not ev.get("from_agent") and \
            ev.get("addressed_to_you", True)
        wakes = speaks or ev.get("type") in ("command", "invited") or \
            (ev.get("type") == "room_created" and ev.get("requested_by"))
        if wakes:
            self.last_active = time.monotonic()
            if not self.agent_up.is_set():
                c.wakes = True
                self.wanted.set()           # a resting agent is started for it
        with c.lock:
            c.queue.append(ev)
            if c.turn and speaks and self.entry["on_message_during_turn"] == "cancel":
                self.cancel(c)
            if c.busy:
                return
            c.busy = True
        threading.Thread(target=self._work, args=(c,), daemon=True).start()

    def cancel(self, c):
        sid = c.turn
        c.cancelled.set()
        ac = self.aim.convs.get(c.id)
        if ac is not None:                  # what the cancelled turn still had queued
            with self.aim.outcond:
                ac.generation += 1
        if c.permission is not None:
            c.permission["event"].set()
        if sid and self.agent is not None:
            try:
                self.agent.notify("session/cancel", {"sessionId": sid})
            except AcpError:
                pass

    def _work(self, c):
        while True:
            # messages wait while the agent is away or waking; a user waiting on a wake
            # longer than WAKE_NOTICE is told once
            wakes = getattr(c, "wakes", False)
            if not self.provider_down.is_set() and not self.agent_up.wait(WAKE_NOTICE) and \
                    wakes and not self.provider_down.is_set() and \
                    self.entry["waking"]:
                self.say(c, self.entry["waking"])
            c.wakes = False
            while not self.agent_up.wait(1):
                if self.stopping.is_set() or (self.provider_down.is_set()
                                              and time.monotonic() < self.provider_retry_at):
                    with c.lock:
                        wakes = wakes or c.wakes
                        c.wakes = False
                        c.queue.clear()
                        c.busy = False
                    if wakes and not self.stopping.is_set():
                        self.say(c, self.provider_away())
                    return
            with c.lock:
                if not c.queue:
                    c.busy = False
                    return
                batch = list(c.queue)
                c.queue.clear()
                c.cancelled.clear()
            try:
                self.handle(c, batch)
            except AcpError as e:
                log.warning("%s: %s", self.name, e)
                if self.agent_up.is_set():
                    self.say(c, "Sorry, I hit a snag: %s" % str(e)[:100])
            except Exception:
                log.exception("%s: conversation failed", self.name)

    def handle(self, c, batch):
        lines, speak = [], False
        for ev in batch:
            t = ev.get("type")
            if t == "command":
                if self.command(c, ev):
                    continue
                lines.append("%s typed %s %s. %s" % (ev.get("from"), ev["command"],
                                                     ev.get("argument", ""), ev["hint"]))
                speak = True
            elif t == "message":
                lines.append("%s: %s" % (ev["from"], ev["text"]))
                if not ev.get("from_agent") and ev.get("addressed_to_you", True):
                    speak = True
            elif t == "invited":
                lines.append("(%s invited you to this room; you joined.)" % ev["from"])
                speak = True
            elif t == "room_created":
                lines.append("(This room was just made%s; invited: %s.)" % (
                    " for " + ev["requested_by"] if ev.get("requested_by") else " by you",
                    ", ".join(ev.get("invited") or []) or "nobody yet"))
                speak = bool(ev.get("requested_by"))
            elif t in ("member_joined", "member_left"):
                lines.append("(%s %s.)" % (ev["who"], "joined" if t == "member_joined"
                                           else "left"))
            elif t == "left":
                lines.append("(You left this room.)")
        c.context += lines
        if speak and c.context:
            text, c.context = "\n".join(c.context), []
            self.turn(c, text)

    # ------------------------------------------------------------------ sessions

    def session(self, c):
        """The conversation's session: the live one, else resumed or loaded from the id
        kept for it, else a new one."""
        for sid, cc in self.by_session.items():
            if cc is c:
                return sid
        a = self.agent
        base = {"cwd": (self.cfg.get("share") if self.entry["run_as"] else None) or
                self.entry["home"],
                "mcpServers": self.mcp_servers()}
        mode = a.system_prompt_mode()
        rules = self.entry.get("instructions_file")
        if rules and not mode:
            if self.entry["run_as"]:        # its home is not ours: launch links to this
                path = os.path.join(self.sockets, os.path.basename(rules))
            else:
                path = os.path.join(self.entry["home"], rules)
                os.makedirs(os.path.dirname(path), exist_ok=True)
            fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w") as f:
                f.write(self.aim.instructions(acp=True) + "\n")
            os.replace(path + ".new", path)
            mode = "file"
        if mode and mode != "file":
            base["systemPrompt"] = {"mode": mode, "content": [
                {"type": "text", "text": self.aim.instructions(acp=True)}]}
        if self.entry.get("session_meta"):
            base["_meta"] = self.entry["session_meta"]
        old = self.sessions.get(c.id)
        if old and (a.can_resume() or a.can_load()):
            try:
                if a.can_resume():
                    r = a.request("session/resume", dict(base, sessionId=old), 120)
                else:
                    self.loading.add(old)
                    try:
                        r = a.request("session/load", dict(base, sessionId=old), 300)
                    finally:
                        self.loading.discard(old)
                self.by_session[old] = c
                c.config_options = (r or {}).get("configOptions") or c.config_options
                c.preamble = False
                return old
            except AcpError as e:
                log.info("%s: the old session could not be resumed (%s); a new one", self.name,
                         str(e)[:80])
        r = a.request("session/new", base, 120)
        sid = r["sessionId"]
        self.by_session[sid] = c
        c.config_options = r.get("configOptions")
        c.preamble = not mode
        self.sessions[c.id] = sid
        self._save_sessions()
        want = self.sessions.get(c.id + "#model") or self.entry.get("model")
        if want:
            self.set_model(c, sid, want, quiet=True)
        return sid

    def model_option(self, c):
        for o in c.config_options or []:
            if o.get("category") == "model" or o.get("id") == "model":
                return o
        return None

    @staticmethod
    def option_values(o):
        out = []
        for v in o.get("options") or []:
            if "options" in v:              # grouped
                out += v["options"]
            else:
                out.append(v)
        return out

    def set_model(self, c, sid, want, quiet=False):
        o = self.model_option(c)
        if o is None:
            return None
        values = self.option_values(o)
        pick = next((v for v in values if v["value"] == want), None) or next(
            (v for v in values if want.lower() in (v["value"] + " " + v.get("name", "")).lower()),
            None)
        if pick is None:
            return False
        try:
            r = self.agent.request("session/set_config_option", {
                "sessionId": sid, "configId": o["id"], "value": pick["value"]}, 60)
            c.config_options = (r or {}).get("configOptions") or c.config_options
        except AcpError as e:
            if not quiet:
                raise
            log.info("%s: model not set: %s", self.name, e)
            return False
        return pick

    # ------------------------------------------------------------------ commands

    def command(self, c, ev):
        cmd, arg = ev["command"], (ev.get("argument") or "").strip()
        if cmd == "/clear":
            for sid, cc in list(self.by_session.items()):
                if cc is c:
                    self.by_session.pop(sid)
            self.sessions.pop(c.id, None)
            self._save_sessions()
            c.context = []
            self.say(c, "Cleared. We start again.")
            return True
        if cmd == "/model":
            sid = self.session(c)
            o = self.model_option(c)
            if o is None:
                self.say(c, "I can't change models here.")
                return True
            if not arg:
                cur = next((v for v in self.option_values(o)
                            if v["value"] == o.get("currentValue")), {})
                self.say(c, "Model: %s. Others: %s." % (
                    cur.get("name") or o.get("currentValue"),
                    ", ".join(v.get("name") or v["value"] for v in self.option_values(o)
                              if v["value"] != o.get("currentValue"))))
                return True
            pick = self.set_model(c, sid, arg)
            if not pick:
                self.say(c, "No model %s here." % arg)
            else:
                self.sessions[c.id + "#model"] = pick["value"]
                self._save_sessions()
                self.say(c, "Model is now %s here." % (pick.get("name") or pick["value"]))
            return True
        if cmd == "/help":
            self.say(c, HELP)
            return True
        if cmd == "/tools":
            names = {"aim": "AIM rooms", "artifacts": "web pages", "share": "the share"}
            for n, s in self.cfg["mcp"].items():
                if s.get("title"):
                    names[n] = s["title"]
            self.say(c, "Here I can use: %s, and the web." % ", ".join(
                names.get(n, n) for n in self.entry["servers"]))
            return True
        if cmd == "/new":
            return True
        if cmd == "/save":
            return False
        self.say(c, "There is no command %s. /help lists them." % cmd)
        return True

    # ------------------------------------------------------------------ a turn

    def where(self, c):
        i = c.info
        if i.get("kind") == "room":
            return "Buddy Chat room %r; in it: %s%s. %s" % (
                i.get("title"), ", ".join(i.get("members") or []) or "nobody else",
                ("; other agents: " + ", ".join(i["other_agents"])) if i.get("other_agents")
                else "", i.get("limits", ""))
        return "IM window with %s. %s" % (i.get("title") or c.id, i.get("limits", ""))

    def turn(self, c, text):
        if not self._budget_ok():
            self.say(c, "I've talked enough for today. Try again tomorrow.")
            return
        sid = self.session(c)
        message = "[%s]\n%s" % (self.where(c), text)
        if getattr(c, "preamble", False):
            message = self.aim.instructions(acp=True) + "\n\n" + message
            c.preamble = False
        for _ in range(3):
            c.stream = shape.ParagraphStream()
            c.refused = []
            c.turn = sid
            self._presence()
            try:
                r = self.agent.request("session/prompt", {"sessionId": sid, "prompt": [
                    {"type": "text", "text": message}]}, self.entry["turn_timeout"])
            except AcpError as e:
                if "in time" in str(e):
                    self.cancel(c)
                    self.say(c, "Sorry, that took too long.")
                    return
                raise
            finally:
                c.turn = None
                self._presence()
            if not c.cancelled.is_set():
                for par in c.stream.flush():
                    self.say(c, par, long=False)
            c.stream = None
            stop = (r or {}).get("stopReason")
            log.info("%s: turn ended (%s)", self.name, stop)
            if stop == "refusal":
                self.say(c, "I can't help with that one.")
            if not c.refused or c.cancelled.is_set():
                return
            message = ("[cima_acp] Not sent, too long for AIM: %s Write it again, shorter, as "
                       "a few short messages." % c.refused[-1])
        self.say(c, "(I wrote too much; ask me for the details.)")


class Daemon:
    def __init__(self, path):
        self.path = path
        self.cfg = None
        self.buddies = {}
        self.lock = threading.Lock()

    def reload(self):
        """Start screen names added to the settings, stop those removed, restart those
        changed; the rest go on untouched."""
        cfg = load(self.path)
        with self.lock:
            old = self.cfg or {"screen_names": {}}
            for name in list(self.buddies):
                if name not in cfg["screen_names"] or \
                        cfg["screen_names"][name] != old["screen_names"].get(name) or \
                        _shared(cfg) != _shared(old):
                    log.info("stopping %s", name)
                    self.buddies.pop(name).stop()
            for name, entry in cfg["screen_names"].items():
                if name not in self.buddies:
                    log.info("starting %s (%s)", name, entry["kind"])
                    b = Buddy(name, entry, cfg)
                    self.buddies[name] = b
                    threading.Thread(target=b.run, daemon=True, name="buddy-" + name).start()
            self.cfg = cfg


def _shared(cfg):
    return {k: v for k, v in cfg.items() if k != "screen_names"}

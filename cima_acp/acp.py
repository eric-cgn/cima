"""An Agent Client Protocol client: one agent process, over stdio.

ACP protocol version 1 (schema v1.33.0): JSON-RPC 2.0, one message per line. The client
calls initialize, session/new, session/load or session/resume, session/prompt,
session/set_config_option, session/set_mode; sends the session/cancel notification; and
answers the agent's session/request_permission. It gets session/update notifications.
It offers no file system or terminal (clientCapabilities all false), so the agent has
only its own tools and the MCP servers it is given.
"""

import itertools
import json
import logging
import os
import subprocess
import threading

log = logging.getLogger("cima-acp")

PROTOCOL_VERSION = 1


class AcpError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class Agent:
    """One agent process. on_update(session_id, update) for session/update;
    on_request(method, params) -> result for the agent's requests (may block: it runs in a
    thread of its own); on_exit() when the process ends."""

    def __init__(self, command, env=None, cwd=None, on_update=None, on_request=None,
                 on_exit=None, name="agent"):
        self.command, self.env, self.cwd = command, env, cwd
        self.on_update = on_update or (lambda sid, u: None)
        self.on_request = on_request or (lambda m, p: None)
        self.on_exit = on_exit or (lambda: None)
        self.name = name
        self.proc = None
        self.ids = itertools.count(1)
        self.pending = {}                   # id -> [Event, response]
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.info = {}                      # the initialize result
        self.alive = threading.Event()
        self.started = False                # initialize answered
        self.early_stderr = []              # stderr before that (podman's errors)

    # ------------------------------------------------------------------ the process

    def start(self, timeout=60):
        self.proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=self.env, cwd=self.cwd,
                                     bufsize=0)
        self.alive.set()
        threading.Thread(target=self._read, daemon=True, name="acp-" + self.name).start()
        threading.Thread(target=self._stderr, daemon=True).start()
        self.info = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                   "terminal": False},
            "clientInfo": {"name": "cima-acp", "title": "cima", "version": "1.0"},
        }, timeout)
        self.started = True
        return self.info

    def stop(self):
        p = self.proc
        if p is None:
            return
        try:                                # end of input first: an agent ends on it
            p.stdin.close()
            p.wait(5)
            return
        except Exception:
            pass
        try:
            p.terminate()
            p.wait(10)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    def _stderr(self):
        # Agent logs may carry message text: not kept, unless CIMA_ACP_AGENT_STDERR is set
        # (for debugging).
        show = bool(os.environ.get("CIMA_ACP_AGENT_STDERR"))
        for line in iter(self.proc.stderr.readline, b""):
            if not self.started:            # no conversation yet: kept for the log
                self.early_stderr = (self.early_stderr + [
                    line.decode("utf-8", "replace").rstrip()[:300]])[-5:]
            if show:
                log.info("%s stderr: %s", self.name, line.decode("utf-8", "replace").rstrip())

    def _read(self):
        try:
            for line in iter(self.proc.stdout.readline, b""):
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                self._dispatch(msg)
        finally:
            self.alive.clear()
            with self.lock:
                waiting = list(self.pending.values())
                self.pending.clear()
            for w in waiting:
                w[1] = {"error": {"code": -32000, "message": "The agent stopped."}}
                w[0].set()
            self.on_exit()

    def _dispatch(self, msg):
        if "method" in msg and "id" in msg:             # a request from the agent
            threading.Thread(target=self._answer, args=(msg,), daemon=True).start()
        elif "method" in msg:                           # a notification
            if msg["method"] == "session/update":
                p = msg.get("params") or {}
                try:
                    self.on_update(p.get("sessionId"), p.get("update") or {})
                except Exception:
                    log.exception("session/update handler failed")
        else:                                           # a response
            with self.lock:
                w = self.pending.pop(msg.get("id"), None)
            if w is not None:
                w[1] = msg
                w[0].set()

    def _answer(self, msg):
        try:
            result = self.on_request(msg["method"], msg.get("params") or {})
            out = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        except AcpError as e:
            out = {"jsonrpc": "2.0", "id": msg["id"],
                   "error": {"code": e.code or -32601, "message": str(e)}}
        except Exception as e:
            log.exception("agent request %s failed", msg.get("method"))
            out = {"jsonrpc": "2.0", "id": msg["id"],
                   "error": {"code": -32603, "message": type(e).__name__}}
        self._write(out)

    def _write(self, msg):
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with self.write_lock:
            if self.proc is None or self.proc.stdin is None:
                raise AcpError("The agent is not running.")
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError):
                raise AcpError("The agent is not running.")

    # ------------------------------------------------------------------ calls

    def request(self, method, params, timeout=None):
        if not self.alive.is_set():
            raise AcpError("The agent is not running.")
        rid = next(self.ids)
        w = [threading.Event(), None]
        with self.lock:
            self.pending[rid] = w
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        if not w[0].wait(timeout):
            with self.lock:
                self.pending.pop(rid, None)
            raise AcpError("The agent did not answer %s in time." % method)
        resp = w[1]
        if "error" in resp:
            e = resp["error"] or {}
            raise AcpError(e.get("message") or "error", e.get("code"))
        return resp.get("result")

    def notify(self, method, params):
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    # ------------------------------------------------------------------ what it can do

    @property
    def caps(self):
        return (self.info or {}).get("agentCapabilities") or {}

    def session_caps(self):
        return self.caps.get("sessionCapabilities") or {}

    def can_load(self):
        return bool(self.caps.get("loadSession"))

    def can_resume(self):
        return self.session_caps().get("resume") is not None

    def system_prompt_mode(self):
        """'override', 'append' or None (not supported: the prompt goes first in the
        conversation instead)."""
        sp = self.session_caps().get("systemPrompt")
        if sp is None:
            return None
        return "override" if (sp.get("mode") or {}).get("override") is not None else "append"

    def http_mcp(self):
        return bool((self.caps.get("mcpCapabilities") or {}).get("http"))


def secret_path(path):
    """A relative path is a systemd credential (LoadCredential=NAME:/etc/cima/...),
    read from $CREDENTIALS_DIRECTORY."""
    if path and not os.path.isabs(path) and os.environ.get("CREDENTIALS_DIRECTORY"):
        return os.path.join(os.environ["CREDENTIALS_DIRECTORY"], path)
    return path


def env_for(base_env, extra, files):
    """The agent's environment: the daemon's, without API keys a subscription login would
    lose to, plus extra and the first line of each file in files (name -> path)."""
    env = {k: v for k, v in (base_env or os.environ).items()
           if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY",
                        "CODEX_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")}
    env.update(extra or {})
    for name, path in (files or {}).items():
        with open(secret_path(path), encoding="utf-8") as f:
            env[name] = f.readline().strip()
    return env

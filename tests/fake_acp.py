#!/usr/bin/env python3
"""A stand-in ACP agent (stdio, JSON-RPC, protocol version 1) for the tests and the lab.

It keeps a turn count per session in FAKE_ACP_STATE (a folder), so a session resumed after
a restart counts on. The last line of the prompt decides:
  "slow"        streams slowly for 20 s, stopping at session/cancel (stopReason cancelled)
  "perm"        asks session/request_permission, says what the answer was
  "long"        one paragraph too long for AIM, then (asked again) "Short version."
  "make a room" calls aim_rooms create on the "aim" MCP server it was given
  "make a page" calls artifact_create on the "artifacts" MCP server and sends the link
  "probe ..."   (the Podman lab) tries writes on and off the share and connections to each
                HOST:PORT given, and MCP tools/list on each MCP server; the results in
                probe-PID.json in its working folder, its name the reply
  otherwise     "NAME echo: LINE (turn N, model M)"
FAKE_ACP_DOWN: a file; while it exists the agent exits at once (the agent is "down").
FAKE_ACP_LOG: a file; one JSON line per session/new, /load and /resume (no message text).
"""

import itertools
import re
import json
import os
import sys
import threading
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

NAME = os.environ.get("FAKE_ACP_NAME", "fake")
if "--name" in sys.argv:
    NAME = sys.argv[sys.argv.index("--name") + 1]
STATE = os.environ.get("FAKE_ACP_STATE") or os.path.join(os.environ.get("HOME", "/tmp"), "fake")
os.makedirs(STATE, exist_ok=True)
ids = itertools.count(1000)
out_lock = threading.Lock()
pending = {}
cancelled = set()
sessions = {}                               # id -> {"mcp": [...], "model": ...}
MODELS = [{"value": "fast-1", "name": "Fast"}, {"value": "smart-2", "name": "Smart"}]


def send(msg):
    with out_lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


def log(entry):
    p = os.environ.get("FAKE_ACP_LOG")
    if p:
        with open(p, "a") as f:
            f.write(json.dumps(dict(entry, agent=NAME)) + "\n")


def request(method, params):
    rid = next(ids)
    ev = threading.Event()
    pending[rid] = [ev, None]
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    ev.wait(300)
    return pending.pop(rid)[1]


def chunk(sid, text):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})


def turns(sid, add=0):
    p = os.path.join(STATE, sid)
    n = int(open(p).read() or 0) if os.path.exists(p) else 0
    if add:
        n += add
        with open(p, "w") as f:
            f.write(str(n))
    return n


def config(sid):
    return [{"id": "model", "name": "Model", "category": "model", "type": "select",
             "currentValue": sessions[sid]["model"], "options": MODELS}]


class StdioMcp:
    """An MCP client for a stdio server (as the agents run them)."""

    def __init__(self, server):
        import subprocess
        env = dict(os.environ, **{e["name"]: e["value"] for e in server.get("env", [])})
        self.p = subprocess.Popen([server["command"]] + server.get("args", []), env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.n = 0
        self.rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                "clientInfo": {"name": "fake", "version": "1"}})
        self.p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')

    def rpc(self, method, params):
        self.n += 1
        self.p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                        "params": params}) + "\n").encode())
        self.p.stdin.flush()
        while True:
            m = json.loads(self.p.stdout.readline())
            if m.get("id") == self.n:
                if "error" in m:
                    raise RuntimeError(m["error"].get("message"))
                return m["result"]

    def call(self, name, args):
        r = self.rpc("tools/call", {"name": name, "arguments": args})
        if r.get("isError"):
            raise RuntimeError(r["content"][0]["text"])
        return r.get("structuredContent") or json.loads(r["content"][0]["text"])

    def close(self):
        self.p.stdin.close()
        self.p.wait(5)


def mcp_client(server):
    if server.get("command"):
        return StdioMcp(server)
    from cima_core import mcp
    headers = {h["name"]: h["value"] for h in server.get("headers", [])}
    c = mcp.Client(server["url"], headers.get("Authorization", "")[7:] or None)
    c.initialize()
    return c


def probe(sid, words):
    """What this agent can reach, for the container lab."""
    import socket
    import subprocess
    out = {"uid": os.getuid(), "gid": os.getgid(), "groups": os.getgroups(),
           "cwd": os.getcwd(), "umask": None, "writes": {}, "connect": {}, "mcp": {}}
    old = os.umask(0)
    os.umask(old)
    out["umask"] = "%04o" % old
    tag = "probe-%d" % os.getpid()
    for d in [os.getcwd(), os.environ.get("HOME", "/tmp"), "/tmp", "/", "/etc",
              "/opt", "/usr/local", "/var", "/run", "/run/cima", "/home/cima",
              "/home", "/opt/agents", "/etc/cima"]:
        path = os.path.join(d, tag + ".txt")
        try:
            with open(path, "w") as f:
                f.write("probe\r")
            out["writes"][d] = "ok"
        except OSError as e:
            out["writes"][d] = e.strerror
    try:                                    # a folder and a file in it, on the share
        os.makedirs(os.path.join(os.getcwd(), tag + "-dir"))
        with open(os.path.join(os.getcwd(), tag + "-dir", "in.txt"), "w") as f:
            f.write("in\r")
        out["writes"]["share-dir"] = "ok"
    except OSError as e:
        out["writes"]["share-dir"] = e.strerror
    out["tag"] = tag
    out["reads"] = {}
    for path in ["/etc/cima/config.json", "/run/cima/artifacts.token",
                 "/home/cima", "/home/claude", "/home/gemini", "/home/chatgpt",
                 "/run/cima-acp/claude", "/run/cima-acp/gemini"]:
        try:
            if os.path.isdir(path):
                os.listdir(path)
            else:
                open(path).close()
            out["reads"][path] = "ok"
        except OSError as e:
            out["reads"][path] = e.strerror
    gw = None
    try:
        with open("/proc/net/route") as f:
            for line in f.read().splitlines()[1:]:
                parts = line.split()
                if parts[1] == "00000000":
                    gw = socket.inet_ntoa(bytes.fromhex(parts[2])[::-1])
    except (OSError, IndexError, ValueError):
        pass
    out["gateway"] = gw
    for w in words:
        host, _, port = w.rpartition(":")
        host = gw if host == "gw" and gw else host
        try:
            socket.create_connection((host, int(port)), timeout=4).close()
            out["connect"][w] = "open"
        except OSError as e:
            out["connect"][w] = e.strerror or str(e)
    for server in sessions[sid]["mcp"]:
        try:
            c = mcp_client(server)
            r = c.rpc("tools/list", {}) if isinstance(c, StdioMcp) else \
                c.request("tools/list")
            out["mcp"][server["name"]] = sorted(t["name"] for t in r["tools"])
            if isinstance(c, StdioMcp):
                c.close()
        except Exception as e:
            out["mcp"][server["name"]] = "error: %s" % e
    try:
        out["ps"] = subprocess.run(["sh", "-c", "ls /proc | grep -c '^[0-9]'"],
                                   capture_output=True, text=True, timeout=5).stdout.strip()
    except OSError:
        pass
    return out


def prompt(rid, p):
    sid = p["sessionId"]
    text = "".join(b.get("text", "") for b in p.get("prompt", []) if b.get("type") == "text")
    last = text.strip().splitlines()[-1]
    low = last.lower()
    n = turns(sid, 1)
    stop = "end_turn"
    if "slow" in low:
        for i in range(40):
            if sid in cancelled:
                stop = "cancelled"
                break
            chunk(sid, "slow %d\n\n" % i)
            time.sleep(0.5)
    elif "perm" in low:
        call = {"toolCallId": "t1", "title": "restart the Mac", "kind": "execute",
                "rawInput": {"method": "mac.restart"}}
        if "rooms" in low:
            call = {"toolCallId": "t2", "title": "Approve MCP tool call: aim/aim_rooms",
                    "kind": "execute", "rawInput": {"server": "aim", "tool": "aim_rooms",
                                                    "arguments": {"action": "create"}}}
        elif "air state" in low:
            call = {"toolCallId": "t3", "title": "ctl: power", "kind": "execute",
                    "rawInput": {"server": "ctl", "tool": "power", "arguments": {
                        "method": "state.get"}}}
        elif "air restart" in low:
            call = {"toolCallId": "t4", "title": "ctl: power", "kind": "execute",
                    "rawInput": {"server": "ctl", "tool": "power", "arguments": {
                        "method": "mac.restart"}}}
        r = request("session/request_permission", {"sessionId": sid, "toolCall": call,
                                                   "options": [
            {"optionId": "ok", "name": "Allow", "kind": "allow_once"},
            {"optionId": "no", "name": "Reject", "kind": "reject_once"}]})
        outcome = (r.get("result") or {}).get("outcome") or {}
        chunk(sid, "Permission: %s." % (outcome.get("optionId") or outcome.get("outcome")))
    elif "[cima_acp] not sent" in low:
        chunk(sid, "Short version.")
    elif "long" in low:
        chunk(sid, "This is a long paragraph. " * 30)
    elif re.sub(r"^[^:]*: ", "", low).startswith("probe "):
        r = probe(sid, re.sub(r"^[^:]*: ", "", last).split()[1:])
        with open(os.path.join(os.getcwd(), r["tag"] + ".json"), "w") as f:
            json.dump(r, f)
        chunk(sid, "Probe done: %s" % r["tag"])
    elif "make a page" in low:
        s = next((m for m in sessions[sid]["mcp"] if m["name"] == "artifacts"), None)
        c = mcp_client(s)
        r = c.call("artifact_create", {"title": "Pancakes", "html":
                   "<H2>Pancakes</H2><P>Mix, rest, fry. Caf\u00e9 au lait.</P>"})
        chunk(sid, "Here: [Pancakes](%s)" % r["url"])
    elif "make a room" in low:
        s = next((m for m in sessions[sid]["mcp"] if m["name"] == "aim"), None)
        c = mcp_client(s)
        r = c.call("aim_rooms", {"action": "create", "title": NAME + " Room",
                                 "invitees": ["Eric"]})
        chunk(sid, "I made %s." % r["title"])
    else:
        chunk(sid, "%s echo: %s (turn %d, model %s)" % (NAME, last, n, sessions[sid]["model"]))
    cancelled.discard(sid)
    send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": stop}})


def handle(msg):
    method, rid, p = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1, "agentInfo": {"name": "fake-acp", "version": "1"},
            "agentCapabilities": {"loadSession": True, "mcpCapabilities": {"http": True},
                                  "sessionCapabilities": dict({"resume": {}}, **({} if os.environ.get("FAKE_ACP_NO_SYSTEM_PROMPT") else {"systemPrompt": {}})),
                                  "promptCapabilities": {}}, "authMethods": []}})
    elif method in ("session/new", "session/resume", "session/load"):
        sid = p.get("sessionId") or str(uuid.uuid4())
        if method != "session/new" and not os.path.exists(os.path.join(STATE, sid)):
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32002,
                                                          "message": "no such session"}})
            return
        sessions[sid] = {"mcp": p.get("mcpServers", []), "model": "fast-1"}
        turns(sid, 0) or open(os.path.join(STATE, sid), "a").close()
        log({"method": method, "session": sid, "mcp": [m["name"] for m in p.get("mcpServers", [])],
             "system_prompt": bool(p.get("systemPrompt")), "meta": bool(p.get("_meta"))})
        res = {"configOptions": config(sid)}
        if method == "session/new":
            res["sessionId"] = sid
        send({"jsonrpc": "2.0", "id": rid, "result": res})
    elif method == "session/set_config_option":
        sessions[p["sessionId"]]["model"] = p["value"]
        send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": config(p["sessionId"])}})
    elif method == "session/prompt":
        threading.Thread(target=prompt, args=(rid, p), daemon=True).start()
    elif method == "session/cancel":
        cancelled.add(p.get("sessionId"))
    elif rid is not None and "method" not in msg:
        w = pending.get(rid)
        if w:
            w[1] = msg
            w[0].set()
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "no"}})


def main():
    down = os.environ.get("FAKE_ACP_DOWN")
    if down and os.path.exists(down):
        sys.exit(3)
    for line in sys.stdin:
        line = line.strip()
        if line:
            handle(json.loads(line))


if __name__ == "__main__":
    main()

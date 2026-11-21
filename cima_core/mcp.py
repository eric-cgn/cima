"""A small Model Context Protocol server and client, standard library only.

Protocol revision 2025-11-25 (also accepts 2025-06-18 and 2025-03-26): JSON-RPC 2.0;
initialize (with the server's instructions), notifications/initialized, ping, tools/list,
tools/call, notifications/cancelled. Tools only: no resources, prompts or sampling.

Transport: Streamable HTTP, one endpoint (POST /mcp; GET answers 405, DELETE ends the
session), each response a single JSON body; Mcp-Session-Id issued at initialize. Meant for
loopback: requests with an Origin that is not localhost are refused (DNS rebinding), and a
bearer token can be required. stdio_shim() relays a stdio client to such a server.

A tool is Tool(name, description, input_schema, handler); handler(args, ctx) returns text
or a dict (sent as JSON text and as structuredContent), or raises ToolError for an error
result. ctx.cancelled is a threading.Event set by notifications/cancelled.
"""

import hmac
import http.client
import io
import itertools
import json
import logging
import os
import secrets
import socket
import socketserver
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

log = logging.getLogger("cima.mcp")

LATEST = "2025-11-25"
SUPPORTED = (LATEST, "2025-06-18", "2025-03-26")
MAX_BODY = 4 * 1024 * 1024
DEBUG = bool(__import__("os").environ.get("MCP_DEBUG"))

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL = \
    -32700, -32600, -32601, -32602, -32603


class ToolError(Exception):
    """Reported to the model as an error result of the tool (isError)."""


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Tool:
    def __init__(self, name, description, input_schema, handler, annotations=None):
        self.name, self.description = name, description
        self.input_schema, self.handler = input_schema, handler
        self.annotations = annotations

    def spec(self):
        d = {"name": self.name, "description": self.description,
             "inputSchema": self.input_schema}
        if self.annotations:
            d["annotations"] = self.annotations
        return d


class Context:
    def __init__(self, session, request_id):
        self.session = session
        self.request_id = request_id
        self.cancelled = threading.Event()


class Server:
    """The protocol, independent of the transport: handle(message, session) -> response
    dict or None (for a notification)."""

    def __init__(self, name, version, instructions, tools):
        self.name, self.version = name, version
        self.instructions = instructions        # str, or a callable returning one
        self.tools = {t.name: t for t in tools}
        self.sessions = {}                      # session id -> {"version", "running": {}}
        self.lock = threading.Lock()

    def new_session(self):
        sid = secrets.token_hex(16)
        with self.lock:
            self.sessions[sid] = {"version": LATEST, "running": {}}
        return sid

    def end_session(self, sid):
        with self.lock:
            s = self.sessions.pop(sid, None)
        if s:
            for ctx in list(s["running"].values()):
                ctx.cancelled.set()

    def handle(self, msg, sid):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            if isinstance(msg, dict) and ("result" in msg or "error" in msg):
                return None                     # a response to us: we send no requests
            return error(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST,
                         "Not a JSON-RPC 2.0 request.")
        method, rid = msg["method"], msg.get("id")
        params = msg.get("params") or {}
        if "id" not in msg:                     # a notification
            if method == "notifications/cancelled":
                s = self.sessions.get(sid) or {}
                ctx = s.get("running", {}).get(params.get("requestId"))
                if ctx:
                    ctx.cancelled.set()
            return None
        try:
            return {"jsonrpc": "2.0", "id": rid, "result": self.dispatch(method, params, sid,
                                                                         rid)}
        except RpcError as e:
            return error(rid, e.code, str(e))
        except Exception:
            log.exception("mcp %s failed", method)
            return error(rid, INTERNAL, "Internal error.")

    def dispatch(self, method, params, sid, rid):
        if method == "initialize":
            asked = params.get("protocolVersion")
            version = asked if asked in SUPPORTED else LATEST
            if sid in self.sessions:
                self.sessions[sid]["version"] = version
            instr = self.instructions() if callable(self.instructions) else self.instructions
            return {"protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                    "instructions": instr}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [t.spec() for t in self.tools.values()]}
        if method == "tools/call":
            name = params.get("name")
            tool = self.tools.get(name)
            if tool is None:
                raise RpcError(INVALID_PARAMS, "Unknown tool: %s" % name)
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                raise RpcError(INVALID_PARAMS, "arguments must be an object.")
            ctx = Context(sid, rid)
            s = self.sessions.get(sid)
            if s is not None:
                s["running"][rid] = ctx
            try:
                out = tool.handler(args, ctx)
            except ToolError as e:
                return {"content": [{"type": "text", "text": str(e)}], "isError": True}
            finally:
                if s is not None:
                    s["running"].pop(rid, None)
            if isinstance(out, dict):
                return {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False,
                                                                        indent=1)}],
                        "structuredContent": out}
            return {"content": [{"type": "text", "text": str(out)}]}
        raise RpcError(METHOD_NOT_FOUND, "Method not found: %s" % method)


def error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _local_origin(origin):
    if not origin:
        return True
    host = urlsplit(origin).hostname or ""
    return host in ("localhost", "127.0.0.1", "::1")


def serve_http(server, host, port, token=None, path="/mcp", unix=None, mode=0o600):
    """Serve on HOST:PORT in threads, or on the Unix socket `unix` (created with `mode`);
    returns the server (serve_forever it)."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            if DEBUG:
                log.info("mcp http: " + fmt, *args)

        def _reply(self, code, body=None, headers=None):
            data = b"" if body is None else json.dumps(body).encode("utf-8")
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _check(self):
            if urlsplit(self.path).path != path:
                self._reply(404, error(None, INVALID_REQUEST, "Not found."))
                return False
            if not _local_origin(self.headers.get("Origin")):
                self._reply(403, error(None, INVALID_REQUEST, "Origin not allowed."))
                return False
            if token:
                got = self.headers.get("Authorization", "")
                if not hmac.compare_digest(got.encode(), ("Bearer " + token).encode()):
                    self._reply(401, error(None, INVALID_REQUEST, "Unauthorized."),
                                {"WWW-Authenticate": "Bearer"})
                    return False
            return True

        def do_GET(self):
            if self._check():
                self._reply(405, None, {"Allow": "POST, DELETE"})

        def do_DELETE(self):
            if self._check():
                sid = self.headers.get("Mcp-Session-Id")
                if sid in server.sessions:
                    server.end_session(sid)
                    self._reply(200)
                else:
                    self._reply(404)

        def do_POST(self):
            if not self._check():
                return
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_BODY:
                self._reply(413 if n > MAX_BODY else 400,
                            error(None, INVALID_REQUEST, "Bad body length."))
                return
            try:
                msg = json.loads(self.rfile.read(n).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._reply(400, error(None, PARSE_ERROR, "Parse error."))
                return
            if isinstance(msg, list):
                self._reply(400, error(None, INVALID_REQUEST, "Batches are not supported."))
                return
            sid = self.headers.get("Mcp-Session-Id")
            headers = {}
            if isinstance(msg, dict) and msg.get("method") == "initialize":
                sid = server.new_session()
                headers["Mcp-Session-Id"] = sid
            elif sid is None or sid not in server.sessions:
                code = 400 if sid is None else 404
                self._reply(code, error(msg.get("id") if isinstance(msg, dict) else None,
                                        INVALID_REQUEST, "No such session."))
                return
            resp = server.handle(msg, sid)
            if resp is None:
                self._reply(202, None, headers)
            else:
                self._reply(200, resp, headers)

    class Quiet(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):
            err = sys.exc_info()[1]
            if not isinstance(err, (ConnectionError, TimeoutError)):
                log.exception("mcp http: request failed")

    if unix is None:
        return Quiet((host, port), Handler)

    class QuietUnix(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True

        def server_bind(self):
            try:
                os.unlink(self.server_address)
            except FileNotFoundError:
                pass
            old = os.umask(0o777 & ~mode)
            try:
                super().server_bind()
            finally:
                os.umask(old)

        def handle_error(self, request, client_address):
            err = sys.exc_info()[1]
            if not isinstance(err, (ConnectionError, TimeoutError)):
                log.exception("mcp http: request failed")

    class UnixHandler(Handler):
        def address_string(self):
            return "unix"

        def setup(self):
            self.client_address = ("unix", 0)
            super().setup()

    return QuietUnix(unix, UnixHandler)


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def split_unix(url):
    """'unix:/run/x.sock' or 'unix:/run/x.sock:/mcp' -> (socket path, HTTP path)."""
    rest = url[len("unix:"):]
    if ":" in rest:
        sock, _, path = rest.partition(":")
    else:
        sock, path = rest, "/mcp"
    return sock, path or "/mcp"


class Client:
    """A Streamable HTTP client: initialize, then call tools (thread-safe)."""

    def __init__(self, url, token=None, timeout=120, name="cima"):
        self.url, self.token, self.timeout, self.name = url, token, timeout, name
        self.sid = None
        self.ids = itertools.count(1)
        self.instructions = None
        self.version = None

    def post(self, msg, timeout=None):
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if self.sid:
            headers["Mcp-Session-Id"] = self.sid
        if self.version:
            headers["MCP-Protocol-Version"] = self.version
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = json.dumps(msg).encode()
        if self.url.startswith("unix:"):
            sock, path = split_unix(self.url)
            conn = _UnixConnection(sock, timeout or self.timeout)
            try:
                conn.request("POST", path, body=data, headers=headers)
                r = conn.getresponse()
                body = r.read()
                if r.status >= 400:
                    raise urllib.error.HTTPError(self.url, r.status, r.reason, r.headers,
                                                 io.BytesIO(body))
                if r.getheader("Mcp-Session-Id"):
                    self.sid = r.getheader("Mcp-Session-Id")
            finally:
                conn.close()
            return json.loads(body) if body else None
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
            if r.headers.get("Mcp-Session-Id"):
                self.sid = r.headers["Mcp-Session-Id"]
            body = r.read()
        return json.loads(body) if body else None

    def request(self, method, params=None, timeout=None):
        resp = self.post({"jsonrpc": "2.0", "id": next(self.ids), "method": method,
                          "params": params or {}}, timeout)
        if "error" in resp:
            raise RpcError(resp["error"].get("code"), resp["error"].get("message"))
        return resp["result"]

    def initialize(self):
        res = self.request("initialize", {"protocolVersion": LATEST, "capabilities": {},
                                          "clientInfo": {"name": self.name, "version": "1"}})
        self.version = res.get("protocolVersion")
        self.instructions = res.get("instructions")
        self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return res

    def call(self, name, args=None, timeout=None):
        """A tool's result: structuredContent if any, else the text; ToolError if isError."""
        res = self.request("tools/call", {"name": name, "arguments": args or {}}, timeout)
        text = "".join(c.get("text", "") for c in res.get("content", []))
        if res.get("isError"):
            raise ToolError(text)
        return res.get("structuredContent", text)


def stdio_shim(url, token=None, inp=None, out=None):
    """Relay newline-delimited JSON-RPC on stdin/stdout (or the text streams inp and out)
    to a Streamable HTTP server, each request in its own thread (so one long aim_wait does
    not hold up the rest)."""
    client = Client(url, token)
    out_lock = threading.Lock()
    inp = inp or sys.stdin
    out = out or sys.stdout

    def write(msg):
        with out_lock:
            try:
                out.write(json.dumps(msg) + "\n")
                out.flush()
            except (OSError, ValueError):
                pass                            # the other end went away

    def relay(msg):
        try:
            resp = client.post(msg, timeout=3600)
        except urllib.error.HTTPError as e:
            try:
                resp = json.loads(e.read() or b"null")
            except ValueError:
                resp = None
            if resp is None and isinstance(msg, dict) and "id" in msg:
                resp = error(msg.get("id"), INTERNAL, "HTTP %d from the server." % e.code)
        except (OSError, ValueError) as e:
            resp = error(msg.get("id") if isinstance(msg, dict) else None, INTERNAL,
                         "The server could not be reached: %s" % e)
            if not (isinstance(msg, dict) and "id" in msg):
                resp = None
        if resp is not None:
            write(resp)

    threads = []
    for line in inp:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            write(error(None, PARSE_ERROR, "Parse error."))
            continue
        if isinstance(msg, dict) and msg.get("method") == "initialize":
            relay(msg)                          # first, so the session id is known
        else:
            t = threading.Thread(target=relay, args=(msg,), daemon=True)
            t.start()
            threads.append(t)
    for t in threads:                           # stdin closed: let the answers out
        t.join(60)


class UnixRelay:
    """stdio_shim on a Unix socket: each connection is one MCP client (in cima_acp, the
    relay inside an agent's container) relayed to the HTTP server at url, the bearer token
    added here, so the client never holds it."""

    def __init__(self, path, url, token=None, mode=0o600):
        self.path = path
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o777 & ~mode)
        try:
            self.sock.bind(path)
        finally:
            os.umask(old)
        self.sock.listen(16)
        self.url, self.token = url, token
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            with conn, conn.makefile("r", encoding="utf-8") as inp, \
                    conn.makefile("w", encoding="utf-8") as out:
                stdio_shim(self.url, self.token, inp, out)
        except (OSError, ValueError):
            pass

    def close(self):
        try:
            self.sock.close()
            os.unlink(self.path)
        except OSError:
            pass

"""cima_mcp: an AIM screen name as an MCP server.

  python3 -m cima_mcp serve -c CONFIG [--token-file FILE]
        the daemon: MCP over Streamable HTTP at http://LISTEN/mcp
  python3 -m cima_mcp stdio --url URL [--token-file FILE]
        a stdio MCP server that relays to the daemon, for harnesses that only do stdio

The bearer token is read from --token-file, else from the systemd credential "token"
($CREDENTIALS_DIRECTORY/token), else the config's token_file; without one, no token is
required (loopback only).
"""

import argparse
import logging
import os
import signal
import sys
import threading

from cima_core import mcp


def read_token(path):
    if not path:
        cred = os.environ.get("CREDENTIALS_DIRECTORY")
        if cred and os.path.exists(os.path.join(cred, "token")):
            path = os.path.join(cred, "token")
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        return f.readline().strip() or None


def hostport(text):
    host, _, port = text.rpartition(":")
    return host.strip("[]"), int(port)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cima_mcp")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("-c", "--config", required=True)
    s.add_argument("--token-file")
    s.add_argument("--listen")
    r = sub.add_parser("stdio")
    r.add_argument("--url", default="http://127.0.0.1:8790/mcp")
    r.add_argument("--token-file")
    args = ap.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(levelname)s %(message)s")
    if args.cmd == "stdio":
        mcp.stdio_shim(args.url, read_token(args.token_file))
        return 0
    from cima_mcp import daemon
    cfg = daemon.load(args.config)
    token = read_token(args.token_file or cfg.get("token_file"))
    if token is None:
        logging.warning("no token: any local process can use this screen name")
    aim = daemon.Aim(cfg)
    host, port = hostport(args.listen or cfg["listen"])
    httpd = mcp.serve_http(daemon.server(aim), host, port, token)
    logging.info("cima_mcp for %s on http://%s:%d/mcp", aim.name, host, port)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    stop.wait()
    httpd.shutdown()
    aim.stopping.set()
    if aim.conn:
        aim.conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

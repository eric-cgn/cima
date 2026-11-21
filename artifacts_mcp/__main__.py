"""artifacts_mcp: pages for the classic Macs' browsers, as an MCP server, and the web server
for the web root.

  python3 -m artifacts_mcp serve -c CONFIG [--token-file FILE]
  python3 -m artifacts_mcp stdio --url URL [--token-file FILE]

CONFIG (JSON): {"listen": "127.0.0.1:8793", "web_root": "/share/cima",
"artifacts_dir": "/share/cima/artifacts", "public_url": "http://cima.example/",
"http": "0.0.0.0:8000" (or null: no web server), "meta_dir": "/home/cima/artifacts",
"mac_files": true (pages as Mac files, for a share the Macs mount), "creator": "MOSS"
("MiLL" for Mill), "max_html": 65536, "max_image": 262144}
"""

import argparse
import json
import logging
import signal
import sys
import threading

from cima_core import mcp
from cima_mcp.__main__ import hostport, read_token


def main(argv=None):
    ap = argparse.ArgumentParser(prog="artifacts_mcp")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("-c", "--config", required=True)
    s.add_argument("--token-file")
    r = sub.add_parser("stdio")
    r.add_argument("--url", default="http://127.0.0.1:8793/mcp")
    r.add_argument("--token-file")
    args = ap.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(levelname)s %(message)s")
    if args.cmd == "stdio":
        mcp.stdio_shim(args.url, read_token(args.token_file))
        return 0
    from artifacts_mcp import server
    with open(args.config, encoding="utf-8") as f:
        cfg = server.prepare(json.load(f))
    store = server.Store(cfg)
    token = read_token(args.token_file or cfg.get("token_file"))
    host, port = hostport(cfg["listen"])
    httpd = mcp.serve_http(server.server(store), host, port, token)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    logging.info("artifacts_mcp on http://%s:%d/mcp", host, port)
    if cfg.get("http"):
        h, p = hostport(cfg["http"])
        w = server.http_server(cfg["web_root"], h, p)
        threading.Thread(target=w.serve_forever, daemon=True).start()
        logging.info("the web root on http://%s:%d/", h, p)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    stop.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())

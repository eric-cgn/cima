"""cima_acp: AIM screen names driven by ACP agents.

  python3 -m cima_acp [-c /etc/cima/cima-acp.json]

SIGHUP reads the settings again: screen names added are started, removed ones stopped,
changed ones restarted; the others go on.
"""

import argparse
import logging
import signal
import sys
import threading

from cima_acp.daemon import Daemon


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cima_acp")
    ap.add_argument("-c", "--config", default="/etc/cima/cima-acp.json")
    args = ap.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(levelname)s %(message)s")
    d = Daemon(args.config)
    d.reload()
    stop = threading.Event()
    hup = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGHUP, lambda *_: hup.set())
    while not stop.wait(1):
        if hup.is_set():
            hup.clear()
            logging.info("reloading %s", args.config)
            try:
                d.reload()
            except Exception as e:
                logging.error("reload failed: %s", e)
    for b in list(d.buddies.values()):
        b.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())

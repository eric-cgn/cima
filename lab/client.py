"""What the lab's TOC user needs: a connection's events, waiting for them, checks, paced
IMs, and the proxy checks. lab/user.py is the user."""

import os
import queue
import re
import socket
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cima_core import shape, toc  # noqa: E402

HOST = os.environ.get("CIMA_HOST", "cima")
PORT = int(os.environ.get("CIMA_TOC_PORT", "9898"))

events = queue.Queue()
conn = None
failures = []


def text_of(ev):
    return shape.html_to_text(shape.decode_client(ev.get("text", "")))


def expect(pred, timeout, what):
    """Events until pred(ev) is true; the matching event, or None after timeout."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            ev = events.get(timeout=max(0.05, end - time.monotonic()))
        except queue.Empty:
            break
        if pred(ev):
            return ev
    return None


def collect(pred, seconds):
    out = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            ev = events.get(timeout=max(0.05, end - time.monotonic()))
        except queue.Empty:
            break
        if pred(ev):
            out.append(ev)
    return out


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what, flush=True)
    if not ok:
        failures.append(what)


def mac(text):
    """Text as a Mac sends it: Mac Roman bytes."""
    return shape.to_mac_roman(text).decode("latin-1")


PACE = shape.im_rate(min_gap=0.5)


def im(to, text):
    """An IM, paced as a person types: the server limits clients too (ERROR 903)."""
    time.sleep(PACE.delay())
    PACE.record()
    conn.send("toc_send_im %s %s" % (toc.normalize(to), toc.quote(mac(text))))


def im_from(name, contains=None):
    def p(ev):
        return ev["type"] == "im" and toc.normalize(ev["from"]) == toc.normalize(name) and \
            (contains is None or contains.lower() in text_of(ev).lower())
    return p


def chat_from(room, name, contains=None):
    def p(ev):
        return ev["type"] == "chat_in" and ev["room"] == room and \
            toc.normalize(ev["from"]) == toc.normalize(name) and \
            (contains is None or contains.lower() in text_of(ev).lower())
    return p

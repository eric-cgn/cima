"""Text through the real server: two TOC users, Ann and Bob. Ann sends Bob IMs and room
messages holding straight quotes and every character TOC escapes, raw and as the bridge
shapes them; Bob checks each arrives whole. Run by lab/run.sh (and on its own:
python3 lab/specials.py HOST PORT)."""

import os
import queue
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cima_core import shape, toc  # noqa: E402

RAW = [
    'plain words',
    'He said "hello" to me',
    '"quoted at the start" and end"',
    'cost $5 and $HOME',
    'braces {a} and [b] and (c)',
    'back\\slash and \\\\ two',
    'all: $ { } [ ] ( ) \\ " end',
    'tail backslash \\',
]
MARKDOWN = [
    'Use `ls -l "My File"` here.',
    '```\nprint("hi")\nx = {"a": [1, 2]}\n```',
    '**Bold "quoted"** and *it (x)* and $3.',
]


def run(host, port):
    failures = []
    got = queue.Queue()
    bob = toc.Connection(host, port, "Bob Specials", "pw", got.put)
    ann = toc.Connection(host, port, "Ann Specials", "pw", lambda e: None)
    bob.connect()
    ann.connect()
    pace = shape.im_rate(min_gap=0.5)

    def send(cmd):
        time.sleep(pace.delay())
        pace.record()
        ann.send(cmd)

    def wait(kind, room=None, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                ev = got.get(timeout=0.5)
            except queue.Empty:
                continue
            if ev["type"] == kind and (room is None or ev.get("room") == room):
                return ev
        return None

    def check(ok, what, detail=""):
        print(("PASS " if ok else "FAIL ") + what + (("  " + detail) if not ok else ""),
              flush=True)
        if not ok:
            failures.append(what)

    # IMs, raw text exactly as given (escaped for TOC only)
    for text in RAW:
        wire = shape.to_mac_roman(text).decode("latin-1")
        send("toc_send_im bobspecials " + toc.quote(wire))
        ev = wait("im")
        got_text = ev and shape.decode_client(ev["text"])
        # The server's own behaviour, for the record: not something the bridge sends.
        print("INFO raw %r -> %s" % (text, "whole" if got_text == text else "got %r" % (
            got_text,)), flush=True)

    # IMs as the bridge sends them: shaped, then rendered
    for md in RAW + MARKDOWN:
        body = shape.render(md).decode("latin-1")
        send("toc_send_im bobspecials " + toc.quote(body))
        ev = wait("im")
        arrived = ev and ev["text"]
        check(arrived == body, "shaped IM arrives whole: %r" % md, "got %r want %r" % (
            arrived, body))
        check(arrived is not None and shape.balanced(arrived),
              "shaped IM has balanced tags: %r" % md)

    # A room: the same through toc_chat_send
    ann.send("toc_chat_join 4 " + toc.quote("Specials Room"))
    time.sleep(1)
    ann_room = None
    # Ann's own CHAT_JOIN is not seen here; Bob joins the same room by name
    bob.send("toc_chat_join 4 " + toc.quote("Specials Room"))
    j = wait("chat_join")
    check(j is not None, "room joined")
    if j:
        # Ann's chat id: rooms are numbered per connection from 0
        ann_room = 0
        for md in RAW + MARKDOWN[:1]:
            body = shape.render(md).decode("latin-1")
            send("toc_chat_send %d %s" % (ann_room, toc.quote(body)))
            ev = wait("chat_in", j["room"])
            while ev and toc.normalize(ev["from"]) != "annspecials":
                ev = wait("chat_in", j["room"])
            check(ev is not None and ev["text"] == body, "room message arrives whole: %r" % md,
                  "got %r" % (ev and ev["text"],))
    ann.close()
    bob.close()
    return failures


if __name__ == "__main__":
    host = sys.argv[1] if len(sys.argv) > 1 else "cima-server"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 9898
    f = run(host, port)
    print("RESULT %s" % ("PASS" if not f else "FAIL"), flush=True)
    sys.exit(1 if f else 0)

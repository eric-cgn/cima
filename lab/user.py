"""The lab's user: Eric, over TOC, talking to ChatGPT, Claude and Gemini, the screen names
cima_acp drives in the cima container, each with tests/fake_acp.py as its ACP agent
(as its own user). Run by lab/run.sh in the container cima-client; exits 0 when every check
passed. Agents down, cima_acp restarted and idle agents: lab/inside.py."""

import os
import queue
import re
import socket
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import client as base  # noqa: E402
from cima_core import toc  # noqa: E402
from client import (check, chat_from, collect, expect, im, im_from,  # noqa: E402
                    text_of)

def say_room(room, text):
    base.conn.send("toc_chat_send %d %s" % (room, toc.quote(base.mac(text))))


def turn_of(ev):
    m = re.search(r"turn (\d+)", text_of(ev)) if ev else None
    return int(m.group(1)) if m else 0


def presence(name, away, timeout):
    """Wait for an UPDATE_BUDDY saying name is (away) or is not (available)."""
    return expect(lambda e: e["type"] == "update_buddy" and toc.normalize(e["name"]) ==
                  toc.normalize(name) and e["online"] and e["away"] == away, timeout, "p")


def joined(room, who, timeout=30):
    return expect(lambda e: e["type"] == "chat_members" and e["room"] == room and e["inside"]
                  and toc.normalize(who) in [toc.normalize(u) for u in e["users"]], timeout, "j")


def main():
    base.conn = toc.Connection(base.HOST, base.PORT, "Eric", "anything", base.events.put)
    for _ in range(30):
        try:
            base.conn.connect()
            break
        except (OSError, toc.SignonError) as e:
            print("waiting for the server:", e, flush=True)
            time.sleep(1)
    else:
        print("FAIL could not sign on", flush=True)
        return 1
    base.conn.send("toc_add_buddy claude chatgpt gemini")

    online = set()
    end = time.monotonic() + 90
    while time.monotonic() < end and online != {"claude", "chatgpt", "gemini"}:
        for a in ("Claude", "ChatGPT", "Gemini"):
            if toc.normalize(a) not in online:
                im(a, "ping")
                if expect(im_from(a, "%s echo: Eric: ping" % a), 5, "echo"):
                    online.add(toc.normalize(a))
    check(online == {"claude", "chatgpt", "gemini"},
          "three screen names (codex, claude-code, antigravity kinds), each answers")

    # One ACP session per conversation: turns count on; /clear starts a new session
    im("ChatGPT", "hello there")
    ev = expect(im_from("ChatGPT", "hello there (turn"), 20, "t")
    n = turn_of(ev)
    im("ChatGPT", "and again")
    check(expect(im_from("ChatGPT", "and again (turn %d" % (n + 1)), 20, "t") is not None,
          "the conversation's session carries on")
    im("ChatGPT", "/clear")
    check(expect(im_from("ChatGPT", "Cleared."), 20, "c") is not None, "/clear")
    im("ChatGPT", "fresh")
    check(expect(im_from("ChatGPT", "fresh (turn 1"), 20, "t") is not None,
          "/clear gives a new session")
    im("ChatGPT", "/model smart")
    check(expect(im_from("ChatGPT", "Model is now Smart"), 20, "m") is not None,
          "/model through the session's model option")

    # A message mid-turn cancels the turn; /stop stops one
    im("ChatGPT", "be slow")
    expect(im_from("ChatGPT", "slow 0"), 20, "s")
    im("ChatGPT", "never mind, hi")
    ev = expect(im_from("ChatGPT", "never mind, hi"), 20, "c")
    late = [e for e in collect(im_from("ChatGPT"), 4)
            if re.search(r"slow (\d+)", text_of(e)) and
            int(re.search(r"slow (\d+)", text_of(e)).group(1)) >= 6]
    check(ev is not None and not late, "a new message cancels the turn and is answered")
    im("ChatGPT", "be slow again")
    expect(im_from("ChatGPT", "slow 0"), 20, "s")
    im("ChatGPT", "/stop")
    check(expect(im_from("ChatGPT", "Stopped."), 20, "st") is not None, "/stop")

    # Permission over AIM
    im("ChatGPT", "perm please")
    check(expect(im_from("ChatGPT", "OK? (yes or no)"), 20, "p") is not None,
          "the agent's permission request is asked in AIM")
    im("ChatGPT", "yes")
    check(expect(im_from("ChatGPT", "Permission: ok."), 20, "p") is not None,
          "the user's yes answers it")

    # Too long: not sent, written again shorter
    im("Claude", "something long")
    check(expect(im_from("Claude", "Short version."), 20, "l") is not None,
          "a reply too long for AIM is written again shorter")

    # A page with artifacts_mcp, its link, the page
    im("Claude", "make a page")
    ev = expect(im_from("Claude", "Here:"), 30, "page")
    m = re.search(r'<A HREF="([^"]+)">Pancakes</A>', ev["text"]) if ev else None
    ok = False
    if m:
        with urllib.request.urlopen(m.group(1), timeout=10) as r:
            ok = r.headers.get("Content-Type") == "text/html; charset=x-mac-roman" and \
                b"<H2>Pancakes</H2>" in r.read()
    check(ok, "artifacts: the agent's page link arrives and the page is served")

    # Rooms: Claude makes one; ChatGPT is not there until invited
    im("Claude", "make a room")
    inv = expect(lambda e: e["type"] == "chat_invite" and e["name"] == "Claude Room", 30, "i")
    check(inv is not None, "Claude made a room and invited me")
    room = None
    if inv:
        base.conn.send("toc_chat_accept %d" % inv["room"])
        j = expect(lambda e: e["type"] == "chat_join", 10, "j")
        room = j and j["room"]
    if room is not None:
        time.sleep(1)
        say_room(room, "hello room")
        ev = expect(chat_from(room, "Claude", "hello room (turn"), 20, "r")
        check(ev is not None, "Claude answers in his room")
        n = turn_of(ev)
        others = collect(lambda e: e["type"] == "chat_members" and e["room"] == room and
                         "chatgpt" in [toc.normalize(u) for u in e["users"]], 3)
        check(not others, "ChatGPT is not in Claude's room uninvited")
        base.conn.send("toc_chat_invite %d %s chatgpt" % (room, toc.quote("join us")))
        check(joined(room, "ChatGPT") is not None, "ChatGPT joins when invited")
        time.sleep(1)
        say_room(room, "ChatGPT: your turn")
        said = collect(lambda e: e["type"] == "chat_in" and e["room"] == room and
                       toc.normalize(e["from"]) in ("claude", "chatgpt"), 8)
        check(said and all(toc.normalize(e["from"]) == "chatgpt" for e in said) and
              any("your turn" in text_of(e) for e in said),
              "two agents in a room: only the one named answers")

    print("RESULT %s" % ("PASS" if not base.failures else "FAIL: " + "; ".join(base.failures)),
          flush=True)
    base.conn.close()
    return 0 if not base.failures else 1


if __name__ == "__main__":
    sys.exit(main())

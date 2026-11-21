"""Inside the cima container (docker exec, as container root), with the lab's
configuration: what the agents can and cannot do, their capabilities, the seccomp limit,
an agent down and back, cima_acp restarted, and an idle agent resting and woken. Signs on
over TOC (loopback) as Tester. Exits 0 when every check passed."""

import grp
import json
import os
import re
import stat
import subprocess
import sys
import time

os.environ.setdefault("CIMA_HOST", "127.0.0.1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client as base  # noqa: E402
from cima_core import toc  # noqa: E402
from client import check, collect, expect, im, im_from, text_of  # noqa: E402

SHARE = "/share"
AGENT_UIDS = {"chatgpt": 20001, "claude": 20002, "gemini": 20003}
HOST_TARGETS = ["127.0.0.1:9898", "127.0.0.1:8080", "127.0.0.1:8793", "127.0.0.1:5190",
                "%s:5190", "%s:8000", "gw:80", "gw:5190", "169.254.1.2:9898",
                "192.168.0.1:80", "10.0.0.1:80"]


def pids_of(uid):
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open("/proc/%s/status" % p) as f:
                    st = f.read()
            except OSError:
                continue
            if re.search(r"^Uid:\s+%d\s" % uid, st, re.M):
                out.append((int(p), st))
    return out


def cima_acp_pid():
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open("/proc/%s/cmdline" % p, "rb") as f:
                    if b"cima_acp\0-c" in f.read():
                        return int(p)
            except OSError:
                pass
    return None


def presence(name, away, timeout):
    def p(ev):
        return ev["type"] == "update_buddy" and toc.normalize(ev["name"]) == \
            toc.normalize(name) and ev.get("online") and bool(ev.get("away")) == away
    return expect(p, timeout, "presence")


def mode(path):
    st = os.lstat(path)
    return st.st_uid, grp.getgrgid(st.st_gid).gr_name, stat.S_IMODE(st.st_mode)


def main():
    me = subprocess.run(["hostname", "-i"], capture_output=True, text=True).stdout.split()[0]
    base.conn = toc.Connection(base.HOST, base.PORT, "Tester", "anything", base.events.put)
    for _ in range(30):
        try:
            base.conn.connect()
            break
        except (OSError, toc.SignonError):
            time.sleep(1)
    base.conn.send("toc_add_buddy chatgpt claude gemini")

    # 0. Gemini rests when idle (idle_minutes 0.1) and wakes for a message
    check(presence("Gemini", True, 30) is not None, "Gemini rests (away) until wanted")
    t0 = time.monotonic()
    im("Gemini", "wake up")
    ev = expect(im_from("Gemini", "wake up (turn"), 60, "w")
    check(ev is not None, "a message wakes Gemini and is answered (%.2f s from the IM)"
          % (time.monotonic() - t0))
    check(presence("Gemini", True, 60) is not None, "Gemini rests again when idle")
    im("Gemini", "and again")
    check(expect(im_from("Gemini", "and again (turn 2"), 60, "w") is not None,
          "woken again, its session resumed (turn 2)")

    # 1. what an agent can reach (ChatGPT's fake agent: probe)
    targets = [t % me if "%s" in t else t for t in HOST_TARGETS] + ["1.1.1.1:443"]
    im("ChatGPT", "probe " + " ".join(targets))
    ev = expect(im_from("ChatGPT", "Probe done"), 60, "probe")
    m = re.search(r"(probe-\d+)", text_of(ev) if ev else "")
    check(bool(m), "the agent answers a probe")
    if m:
        with open(os.path.join(SHARE, m.group(1) + ".json")) as f:
            r = json.load(f)
        print("  probe:", json.dumps({k: r[k] for k in ("uid", "gid", "groups", "cwd",
                                                         "umask", "gateway")}))
        print("  writes:", json.dumps(r["writes"]))
        print("  reads:", json.dumps(r["reads"]))
        print("  connect:", json.dumps(r["connect"]))
        print("  mcp:", json.dumps(r["mcp"]))
        w = r["writes"]
        check(r["uid"] == 20001 and r["cwd"] == SHARE and r["umask"] == "0002",
              "it runs as chatgpt in /share with umask 0002")
        check(w.get(SHARE) == "ok" and w.get("share-dir") == "ok" and
              w.get("/home/chatgpt") == "ok" and w.get("/tmp") == "ok",
              "it writes on the share, in its home and /tmp")
        bad = [d for d, v in w.items() if v == "ok" and d not in (SHARE, "share-dir",
                                                                  "/home/chatgpt", "/tmp",
                                                                  "/run")]
        check(not bad, "nowhere else: %s" % (bad or "nothing else written"))
        readable = [p for p, v in r["reads"].items() if v == "ok"
                    and p != "/home/chatgpt"]
        check(not readable, "it cannot read the configuration, the tokens, cima's home or "
              "the other agents' homes and sockets: %s" % (readable or "none readable"))
        f = os.path.join(SHARE, r["tag"] + ".txt")
        d = os.path.join(SHARE, r["tag"] + "-dir")
        print("  on the share:", mode(f), mode(d), mode(os.path.join(d, "in.txt")))
        check(mode(f)[1:] == ("share", 0o664) and mode(d)[1:] == ("share", 0o2775) and
              mode(os.path.join(d, "in.txt"))[1:] == ("share", 0o664),
              "share files: group share, group-writable; folders set-group-ID")
        opened = [t for t in targets[:-1] if r["connect"].get(t) == "open"]
        check(not opened, "no loopback, container, host or LAN address: %s"
              % (opened or "none reachable"))
        if r["connect"].get("1.1.1.1:443") == "open":
            check(True, "the internet is reachable")
        else:
            print("NOTE the internet test did not connect (%s)" % r["connect"].get(
                "1.1.1.1:443"))
        tools = r["mcp"]
        check("aim_rooms" in (tools.get("aim") or []) and
              "share" in (tools.get("share") or []) and
              "artifact_create" in (tools.get("artifacts") or []),
              "its MCP servers through its sockets: aim, share, artifacts")

    # 2. capabilities and the seccomp limit
    for user, uid in AGENT_UIDS.items():
        for pid, st in pids_of(uid):
            caps = {k: re.search(r"^%s:\s+(\w+)" % k, st, re.M).group(1)
                    for k in ("CapEff", "CapPrm", "CapAmb", "CapInh")}
            nnp = re.search(r"^NoNewPrivs:\s+(\d)", st, re.M).group(1)
            check(set(caps.values()) == {"0000000000000000"} and nnp == "1",
                  "%s's process %d: no capabilities, no new privileges" % (user, pid))
    for target, ok in (("1234", False), ("0", False), ("20002", True)):
        p = subprocess.run(["setpriv", "--reuid=" + target, "--regid=" + target,
                            "--clear-groups", "true"], capture_output=True, text=True)
        check((p.returncode == 0) == ok, "seccomp: becoming uid %s is %s" % (
            target, "allowed" if ok else "refused"))

    # the Claude token, as a person gives it (cima token, as claude)
    p = subprocess.run(["setpriv", "--reuid=20002", "--regid=20002", "--clear-groups", "env",
                        "HOME=/home/claude", "cima", "token"], input="lab-token-x\n",
                       capture_output=True, text=True)
    st = os.stat("/home/claude/.claude-token") if p.returncode == 0 else None
    check(st is not None and st.st_uid == 20002 and stat.S_IMODE(st.st_mode) == 0o600,
          "cima token: the Claude token saved in claude's home, 0600")

    # 3. an agent down and back: away, a message waits, then is answered
    open("/tmp/down-ChatGPT", "w").close()
    for pid, _ in pids_of(AGENT_UIDS["chatgpt"]):
        os.kill(pid, 15)
    check(presence("ChatGPT", True, 30) is not None, "ChatGPT shows as away while down")
    im("ChatGPT", "are you back")
    time.sleep(3)
    os.unlink("/tmp/down-ChatGPT")
    check(expect(im_from("ChatGPT", "are you back"), 90, "q") is not None,
          "the message that waited is answered")

    # 4. cima_acp restarted by cima-start; the session carries on
    im("ChatGPT", "count me")
    ev = expect(im_from("ChatGPT", "count me (turn"), 30, "t")
    n = int(re.search(r"turn (\d+)", text_of(ev)).group(1)) if ev else 0
    pid = cima_acp_pid()
    os.kill(pid, 9)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 60 and cima_acp_pid() in (None, pid):
        time.sleep(0.5)
    check(cima_acp_pid() not in (None, pid), "cima-start started cima_acp again")
    time.sleep(8)
    im("ChatGPT", "still counting")
    check(expect(im_from("ChatGPT", "still counting (turn %d" % (n + 1)), 60, "a")
          is not None, "...and the conversation's session resumed")

    print("RESULT %s" % ("PASS" if not base.failures else "FAIL: " + "; ".join(base.failures)),
          flush=True)
    base.conn.close()
    return 0 if not base.failures else 1


if __name__ == "__main__":
    sys.exit(main())

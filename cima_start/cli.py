"""cima: small jobs inside the running container (podman exec / docker exec).

  cima token                 as claude: the long-lived Claude token (from
                                   `claude setup-token`) on stdin, to ~/.claude-token
  cima account NAME          the server's account for a screen name (auth on): its
                                   password on stdin (made, or changed)
  cima status                the components and the agents' state
"""

import json
import os
import sys
import urllib.error
import urllib.request

from cima_start import config as conf


def token():
    value = sys.stdin.readline().strip()
    if not value:
        print("Give the token on standard input.", file=sys.stderr)
        return 1
    home = os.path.expanduser("~")
    path = os.path.join(home, ".claude-token")
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    os.replace(path + ".new", path)
    print("Saved in %s; the next start of the agent uses it." % path)
    return 0


def account(name):
    pw = sys.stdin.readline().rstrip("\n")
    if not pw:
        print("Give the password on standard input.", file=sys.stderr)
        return 1
    body = json.dumps({"screen_name": name, "password": pw}).encode()
    base = "http://127.0.0.1:%d" % conf.API_PORT
    for method, path in (("POST", "/user"), ("PUT", "/user/password")):
        req = urllib.request.Request(base + path, data=body, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).close()
            print("%s: %s." % (name, "made" if method == "POST" else "password changed"))
            return 0
        except urllib.error.HTTPError as e:
            if e.code != 409:
                print("%s: %s" % (name, e.read().decode(errors="replace").strip()),
                      file=sys.stderr)
                return 1
    return 1


def status():
    out = []
    for path in sorted(os.listdir("/proc")):
        if not path.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % path, "rb") as f:
                cmd = f.read().split(b"\0")
            with open("/proc/%s/status" % path) as f:
                uid = next(int(l.split()[1]) for l in f if l.startswith("Uid:"))
        except (OSError, StopIteration):
            continue
        out.append("%6s %6d %s" % (path, uid, b" ".join(cmd).decode(errors="replace")[:100]))
    print("\n".join(out))
    return 0


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if argv[:1] == ["token"]:
        return token()
    if argv[:1] == ["account"] and len(argv) == 2:
        return account(argv[1])
    if argv[:1] == ["status"]:
        return status()
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

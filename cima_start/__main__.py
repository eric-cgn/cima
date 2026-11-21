"""cima-start: the container's start, run by tini as container root.

  python3 -m cima_start [-c /etc/cima/config.json]

It prepares the homes (each its user's, 0700), cima's folders, the per-agent socket folders
(cima's, the agent's group, set-group-ID), the web root on the share; makes the internal MCP
token; writes each component's settings in /run/cima; loads the firewall; and starts
the server-side programs as cima with setpriv: Open OSCAR Server and artifacts_mcp with no
capabilities, cima_acp with CAP_SETUID, CAP_SETGID and CAP_KILL only (to start and stop the
agents as their users). With auth on it makes the agents' accounts. The configuration
folder (/etc/cima) may be root's alone: the extra MCP servers' tokens are copied for
cima into /run/cima. Then it keeps only what restarting needs (CAP_SETUID, CAP_SETGID,
CAP_SETPCAP to start a program as cima again, CAP_KILL to stop one) and waits: a program
that exits is started again after a pause (2 s, doubling to 60 s), so a crash of cima_acp
does not drop the Macs' connections to the server. SIGTERM stops them all.
"""

import argparse
import ctypes
import json
import logging
import os
import secrets
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

from cima_start import config as conf
from cima_start import firewall

log = logging.getLogger("cima")

SETPRIV = "/usr/bin/setpriv"
NFT = "/usr/sbin/nft"
OSCAR = "/opt/open-oscar-server/open_oscar_server"
PY = sys.executable
CODE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACP_CAPS = "+setuid,+setgid,+kill"


def setpriv(uid, gid, groups, caps=None):
    """The setpriv prefix for a server-side program: cima's ids and the share's group; with
    caps, those capabilities as inheritable, ambient and bounding (all else dropped), else
    none at all."""
    cmd = [SETPRIV, "--reuid=%d" % uid, "--regid=%d" % gid,
           "--groups=" + ",".join(str(g) for g in groups)]
    if caps:
        return cmd + ["--inh-caps=-all," + caps, "--ambient-caps=-all," + caps,
                      "--bounding-set=-all," + caps, "--"]
    return cmd + ["--inh-caps=-all", "--ambient-caps=-all", "--bounding-set=-all",
                  "--no-new-privs", "--"]


def own(path, uid, gid, mode):
    os.makedirs(path, exist_ok=True)
    st = os.stat(path)
    if (st.st_uid, st.st_gid) != (uid, gid):
        os.chown(path, uid, gid)
    if (st.st_mode & 0o7777) != mode:
        os.chmod(path, mode)


def write_private(path, text, uid, gid, mode=0o600):
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chown(path + ".new", uid, gid)
    os.replace(path + ".new", path)


def prepare(cfg, homes=conf.HOMES, run=conf.RUN, sockets=conf.SOCKETS):
    """Folders, ownership, tokens and settings. Returns {name: path} of the settings."""
    user, auid = conf.SERVER_USER
    gid = conf.share_gid()
    home = os.path.join(homes, user)
    own(home, auid, auid, 0o700)
    for sub in ("oscar", "cima-acp", "artifacts"):
        own(os.path.join(home, sub), auid, auid, 0o700)
    for user, uid in conf.AGENT_USERS.values():
        own(os.path.join(homes, user), uid, uid, 0o700)
    own(run, auid, auid, 0o700)
    own(sockets, 0, 0, 0o755)
    for user, uid in conf.AGENT_USERS.values():
        own(os.path.join(sockets, user), auid, uid, 0o2750)
    share = cfg["share"]["path"]
    if not os.path.isdir(share):
        raise conf.ConfigError("the share %s is not mounted" % share)
    if cfg["web"]:
        # made as cima (in the share's group), so a set-group-ID share passes its group on
        dirs = [cfg["web"]["web_root"], cfg["web"]["artifacts_dir"]]
        r = subprocess.run(setpriv(auid, auid, [gid]) + ["/bin/mkdir", "-p", "-m", "2775"]
                           + dirs, capture_output=True, text=True)
        if r.returncode:
            raise conf.ConfigError("the web root could not be made on the share: %s"
                                   % r.stderr.strip())
    out = {}
    for n, m in cfg["mcp"].items():     # their tokens, readable by cima
        if m.get("token_file"):
            with open(m["token_file"], encoding="utf-8") as f:
                tok = f.readline().strip()
            m["token_file"] = os.path.join(run, "mcp-%s.token" % n)
            write_private(m["token_file"], tok + "\n", auid, auid)
    token = secrets.token_hex(24)
    write_private(os.path.join(run, "artifacts.token"), token + "\n", auid, auid)
    passwords = {}
    if cfg["auth"]:
        pw_path = os.path.join(home, "passwords.json")
        try:
            with open(pw_path) as f:
                passwords = json.load(f)
        except (OSError, ValueError):
            passwords = {}
        for name in cfg["agents"]:
            passwords.setdefault(name, secrets.token_urlsafe(9)[:12])
        write_private(pw_path, json.dumps(passwords), auid, auid)
    if cfg["web"]:
        out["artifacts"] = os.path.join(run, "artifacts.json")
        write_private(out["artifacts"], json.dumps(conf.artifacts_cfg(cfg, home), indent=1),
                      auid, auid)
    out["acp"] = os.path.join(run, "cima-acp.json")
    write_private(out["acp"], json.dumps(conf.acp_cfg(cfg, home, passwords, run), indent=1),
                  auid, auid)
    out["passwords"] = passwords
    return out


def load_firewall(cfg):
    if not cfg["firewall"]:
        log.warning("the firewall is off (firewall false): the agents can reach loopback, "
                    "the host and the local networks")
        return
    rules = firewall.ruleset([u for _, u in conf.AGENT_USERS.values()], conf.SERVER_USER[1],
                             firewall.resolvers())
    r = subprocess.run([NFT, "-f", "-"], input=rules, capture_output=True, text=True)
    if r.returncode:
        raise conf.ConfigError("the firewall could not be loaded (the container needs "
                               "NET_ADMIN; or set firewall false): %s" % r.stderr.strip())


def make_accounts(passwords, timeout=60):
    """With auth on: the agents' accounts, through the server's management API."""
    end = time.monotonic() + timeout
    base = "http://127.0.0.1:%d" % conf.API_PORT
    for name, pw in passwords.items():
        body = json.dumps({"screen_name": name, "password": pw}).encode()
        while True:
            try:
                req = urllib.request.Request(base + "/user", data=body, method="POST",
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=5).close()
                break
            except urllib.error.HTTPError as e:
                if e.code == 409:            # there already: its password set to ours
                    req = urllib.request.Request(base + "/user/password", data=body,
                                                 method="PUT",
                                                 headers={"Content-Type": "application/json"})
                    urllib.request.urlopen(req, timeout=5).close()
                    break
                raise
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.5)
        log.info("account %s ready", name)


CAP_KILL, CAP_SETGID, CAP_SETUID, CAP_SETPCAP = 5, 6, 7, 8
KEEP = (CAP_KILL, CAP_SETGID, CAP_SETUID, CAP_SETPCAP)


def drop_capabilities(keep=KEEP):
    """Every capability of this process but keep: effective, permitted, inheritable
    (capset), and the bounding set."""
    libc = ctypes.CDLL(None, use_errno=True)
    for cap in range(64):
        if cap not in keep:
            libc.prctl(24, cap, 0, 0, 0)             # PR_CAPBSET_DROP
    mask = sum(1 << c for c in keep)
    header = (ctypes.c_uint32 * 2)(0x20080522, 0)   # _LINUX_CAPABILITY_VERSION_3, this pid
    data = (ctypes.c_uint32 * 6)(mask, mask, 0, 0, 0, 0)
    if libc.capset(header, data) != 0:
        log.warning("capabilities not dropped: errno %d", ctypes.get_errno())


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cima-start")
    ap.add_argument("-c", "--config", default=conf.CONFIG)
    args = ap.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(levelname)s %(message)s")
    os.umask(0o002)
    try:
        cfg = conf.load(args.config)
        paths = prepare(cfg)
        load_firewall(cfg)
    except (conf.ConfigError, OSError) as e:
        log.error("%s", e)
        return 2
    user, auid = conf.SERVER_USER
    gid = conf.share_gid()
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
           "HOME": os.path.join(conf.HOMES, user), "USER": user, "LOGNAME": user,
           "PYTHONPATH": CODE, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
    plain = setpriv(auid, auid, [gid])
    specs = {"oscar": (plain + [OSCAR], dict(env, **conf.oscar_env(cfg, env["HOME"])))}
    if paths.get("artifacts"):
        specs["artifacts"] = (plain + [PY, "-m", "artifacts_mcp", "serve", "-c",
                                       paths["artifacts"], "--token-file",
                                       os.path.join(conf.RUN, "artifacts.token")], env)
    specs["cima-acp"] = (setpriv(auid, auid, [gid], ACP_CAPS) +
                        [PY, "-m", "cima_acp", "-c", paths["acp"]], env)
    procs = {}

    def launch(name):
        cmd, e = specs[name]
        procs[name] = subprocess.Popen(cmd, cwd="/", env=e)

    launch("oscar")
    if "artifacts" in specs:
        launch("artifacts")
    if cfg["auth"] and paths["passwords"]:
        try:
            make_accounts(paths["passwords"])
        except (OSError, ValueError) as e:
            log.error("the agents' accounts could not be made: %s", e)
    launch("cima-acp")
    drop_capabilities()
    log.info("started: %s", ", ".join("%s (%d)" % (n, p.pid) for n, p in procs.items()))
    stopping = []

    def stop(*_):
        stopping.append(True)
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    delay = {n: 2.0 for n in specs}
    started = {n: time.monotonic() for n in specs}
    due = {}                                # name -> when to start it again
    while not stopping or any(p.poll() is None for p in procs.values()):
        if not stopping:
            for name, when in list(due.items()):
                if time.monotonic() >= when:
                    del due[name]
                    log.info("starting %s again", name)
                    launch(name)
                    started[name] = time.monotonic()
        try:
            pid, code = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            if stopping:
                break
            pid = 0
        if pid == 0:
            time.sleep(0.5)
            continue
        name = next((n for n, p in procs.items() if p.pid == pid), None)
        if name is None:
            continue                    # an orphan handed to us
        procs[name].returncode = os.waitstatus_to_exitcode(code)
        if stopping:
            continue
        if time.monotonic() - started[name] > 120:
            delay[name] = 2.0
        log.error("%s exited (%s); starting it again in %d s", name,
                  procs[name].returncode, delay[name])
        due[name] = time.monotonic() + delay[name]
        delay[name] = min(delay[name] * 2, 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())

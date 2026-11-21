"""cima_acp.launch: the start of an agent, as its own user.

cima_acp runs this through setpriv (the agent's user and groups, no capabilities). It reads
CIMA_LAUNCH (JSON) from its environment: it sets the umask and the out-of-memory score, makes
the folders and writes the files cima_acp keeps for the agent in its home (its settings),
links the rules file to the copy cima_acp writes in the agent's sockets folder, puts the
first line of each env_files file (in the home) into the environment, and execs the
agent's command in its working folder. cima_acp cannot write in an agent's home; this is
the agent doing it.
"""

import json
import os
import sys


def prepare(spec, env, home):
    os.umask(int(spec.get("umask") or "0077", 8))
    adj = spec.get("oom_score_adj")
    if adj is not None:
        try:                                # raising one's own score needs no privilege
            with open("/proc/self/oom_score_adj", "w") as f:
                f.write(str(int(adj)))
        except OSError:
            pass
    for d in spec.get("dirs") or []:
        os.makedirs(os.path.join(home, d), mode=0o700, exist_ok=True)
    for rel, content in (spec.get("files") or {}).items():
        path = os.path.join(home, rel)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(path + ".new", "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(path + ".new", path)
    for rel, target in (spec.get("links") or {}).items():
        path = os.path.join(home, rel)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        if os.path.islink(path) and os.readlink(path) == target:
            continue
        tmp = path + ".link"
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        os.symlink(target, tmp)
        os.replace(tmp, path)
    for name, rel in (spec.get("env_files") or {}).items():
        try:
            with open(os.path.join(home, rel), encoding="utf-8") as f:
                value = f.readline().strip()
        except OSError:
            continue
        if value:
            env[name] = value
    return env


def main():
    env = dict(os.environ)
    spec = json.loads(env.pop("CIMA_LAUNCH"))
    home = env.get("HOME") or os.path.expanduser("~")
    env = prepare(spec, env, home)
    os.chdir(spec.get("cwd") or home)
    cmd = spec["command"]
    os.execvpe(cmd[0], cmd, env)


if __name__ == "__main__":
    sys.exit(main())

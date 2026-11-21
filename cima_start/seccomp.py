"""The container's seccomp profile: Docker's default (moby's profiles/seccomp/default.json,
Apache-2.0, pinned in build/seccomp.sh) with the identity changes narrowed. setuid, setgid,
setreuid, setregid, setfsuid and setfsgid go; setresuid and setresgid stay only for the
container's own users (the server user and the agents'), so no process in the container,
cima_acp included, can become any other user (root among them). setgroups stays (its
argument is a pointer, which seccomp cannot read).

  python3 -m cima_start.seccomp BASE.json > conf/seccomp.json
"""

import copy
import json
import sys

from cima_start import config as conf

GONE = {"setuid", "setuid32", "setgid", "setgid32", "setreuid", "setreuid32", "setregid",
        "setregid32", "setfsuid", "setfsuid32", "setfsgid", "setfsgid32", "setresuid",
        "setresuid32", "setresgid", "setresgid32"}
UNCHANGED = 0xFFFFFFFF                  # (uid_t) -1: leave that id as it is
MASK = 0xFFFFFFFF


def arg(index, value):
    # masked: a 32-bit id in a 64-bit register, whatever its upper half holds
    return {"index": index, "value": MASK, "valueTwo": value, "op": "SCMP_CMP_MASKED_EQ"}


def narrowed(base, ids):
    prof = copy.deepcopy(base)
    for rule in prof["syscalls"]:
        rule["names"] = [n for n in rule["names"] if n not in GONE]
    prof["syscalls"] = [r for r in prof["syscalls"] if r["names"]]
    for name in ("setresuid", "setresgid"):
        for i in ids:
            for saved in (i, UNCHANGED):
                prof["syscalls"].append({
                    "names": [name], "action": "SCMP_ACT_ALLOW",
                    "args": [arg(0, i), arg(1, i), arg(2, saved)],
                    "comment": "cima: only to the container's own users"})
    return prof


def ids():
    return [conf.SERVER_USER[1]] + sorted(u for _, u in conf.AGENT_USERS.values())


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    with open(argv[0]) as f:
        base = json.load(f)
    json.dump(narrowed(base, ids()), sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

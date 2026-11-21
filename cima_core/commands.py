"""Commands typed as a message (/new, /clear...), and how a room message addresses an
agent."""

import re

NAMES = ("new", "clear", "stop", "model", "tools", "save", "help")

def parse(text):
    """(name, argument) for a command, ("unknown", word) for a word after '/' that is not
    one, None for an ordinary message."""
    m = re.match(r"^\s*/([A-Za-z]+)(?:\s+(.*))?$", text, re.S)
    if not m:
        return None
    name = m.group(1).lower()
    arg = (m.group(2) or "").strip()
    if name in NAMES:
        return name, arg
    return "unknown", name


def addressed(text, name):
    """(True, rest) when text begins by naming the agent ("Claude: ...", "Claude, ...",
    "@Claude ...") or mentions @Claude anywhere; else (False, text)."""
    n = re.escape(name.strip())
    m = re.match(r"^\s*@?%s\b\s*[:,;.!-]?\s*(.*)$" % n, text, re.I | re.S)
    if m:
        return True, m.group(1)
    if re.search(r"(^|\s)@%s\b" % n, text, re.I):
        return True, text
    return False, text


YES = {"yes", "y", "yes please", "yes, please", "yep", "yeah"}


def is_yes(text):
    t = re.sub(r"[.!\s]+$", "", text.strip().lower())
    return t in YES

"""Shaping text for the Mac clients: what arrives (AIM HTML in the client's charset) becomes
plain text; what goes out (Markdown from the model) becomes AIM's HTML subset in Mac Roman,
split into messages the client shows whole, and paced under the server's rate limits."""

import html
import re
import time
import unicodedata
from html.parser import HTMLParser

DEFAULT_MAX = 1000

# ----------------------------------------------------------------------------- incoming


class _Text(HTMLParser):
    BREAKS = {"br", "p", "div"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BREAKS:
            self.out.append("\n")

    def handle_data(self, data):
        self.out.append(data)


def html_to_text(text):
    """An AIM message (HTML or plain) as plain text."""
    if "<" not in text and "&" not in text:
        return text.strip()
    p = _Text()
    p.feed(text)
    p.close()
    out = "".join(p.out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def decode_client(text, charset="mac_roman"):
    """TOC text (code points are the bytes the Mac sent) as Unicode."""
    raw = text.encode("latin-1", "replace")
    try:
        return raw.decode(charset)
    except (UnicodeDecodeError, LookupError):
        return raw.decode("latin-1")


# ----------------------------------------------------------------------------- Mac Roman

_NEAREST = {
    "→": "->", "←": "<-", "↔": "<->", "⇒": "=>", "←": "<-",
    "−": "-", "‐": "-", "‑": "-", "‒": "-", "―": "—",
    "•": "•", "●": "•", "▪": "•", "◦": "•",
    "‣": "•", "⁃": "-", "✓": "v", "✔": "v", "✗": "x",
    "✘": "x", "×": "x", "′": "'", "″": '"', "‛": "‘",
    "‟": "“", "‹": "‹", " ": " ", " ": " ", " ": " ",
    " ": " ", " ": " ", " ": " ", "​": "", "‍": "", "﻿": "",
    "≤": "≤", "≥": "≥", "…": "…", "¼": "1/4",
    "½": "1/2", "¾": "3/4", "⅓": "1/3", "⅔": "2/3", "²": "2",
    "³": "3", "¹": "1", "⁰": "0", "⁴": "4", "₀": "0", "₁": "1",
    "₂": "2", "€": "EUR", "¦": "|", "│": "|", "─": "-",
    "┌": "+", "┐": "+", "└": "+", "┘": "+", "┼": "+",
    "├": "+", "┤": "+", "┬": "+", "┴": "+", "═": "=",
    "║": "|", "­": "", "№": "No.", "℃": "C", "℉": "F",
}


def to_mac_roman(text):
    """Text as Mac Roman bytes: characters Mac Roman has stay, others become their nearest
    equivalent (a decomposed letter without its accent, an arrow as ->), else '?'. Emoji and
    other pictographs are dropped."""
    out = bytearray()
    for ch in text:
        if ch == "\n":
            out += b"\n"
            continue
        try:
            out += ch.encode("mac_roman")
            continue
        except UnicodeEncodeError:
            pass
        sub = _NEAREST.get(ch)
        if sub is None:
            base = "".join(c for c in unicodedata.normalize("NFKD", ch)
                           if not unicodedata.combining(c))
            try:
                sub = base.encode("mac_roman").decode("mac_roman") if base and base != ch \
                    else None
            except UnicodeEncodeError:
                sub = None
        if sub is None:
            cat = unicodedata.category(ch)
            sub = "" if cat in ("So", "Sk", "Cs", "Co", "Cn", "Cf", "Mn", "Me") else "?"
        out += sub.encode("mac_roman", "replace")
    return bytes(out)


def mac_text(text):
    """Text as it will look on the Mac (Unicode, but only what Mac Roman holds)."""
    return to_mac_roman(text).decode("mac_roman")


# ----------------------------------------------------------------------------- Markdown

MONACO = '<FONT FACE="Monaco">'


def _inline(text):
    """One line of Markdown (already HTML-escaped) with its inline markup as AIM HTML."""
    parts = re.split(r"(`[^`]+`)", text)
    out = []
    for p in parts:
        if len(p) > 1 and p.startswith("`") and p.endswith("`"):
            out.append(MONACO + p[1:-1] + "</FONT>")
            continue
        keep = []
        p = _links(p, keep)
        p = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: "<B>%s</B>" % (m.group(1) or m.group(2)), p)
        p = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<I>\1</I>", p)
        p = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"<I>\1</I>", p)
        p = re.sub(r"~~(.+?)~~", r"\1", p)
        p = re.sub(r"&lt;u&gt;(.+?)&lt;/u&gt;", r"<U>\1</U>", p, flags=re.I)
        p = re.sub("\x01(\\d+)\x01", lambda m: keep[int(m.group(1))], p)
        out.append(p)
    return "".join(out)


_URL = re.compile(r"(?<![\w\"=/])((?:https?|ftp)://[^\s<>\"\]\[()]+[^\s<>\"\]\[().,;:!?'])")


def _href(url):
    """A URL for HREF: no character that could end the attribute or the tag."""
    return url.replace('"', "%22").replace("<", "%3C").replace(">", "%3E")


def _links(text, keep):
    """Markdown links [text](url) and bare http, https and ftp URLs as <A HREF> links, which
    AIM 4 shows and opens (in already HTML-escaped text). What must not be formatted (the
    tags, a bare URL) is put in keep and left as a \x01N\x01 placeholder."""
    def hold(s):
        keep.append(s)
        return "\x01%d\x01" % (len(keep) - 1)

    def bare(t):
        return _URL.sub(lambda u: hold('<A HREF="%s">%s</A>' % (_href(u.group(1)),
                                                                 u.group(1))), t)
    out, pos = [], 0
    for m in re.finditer(r"!?\[([^\]]+)\]\(([^)\s]+)\)", text):
        out.append(bare(text[pos:m.start()]))
        out.append(hold('<A HREF="%s">' % _href(m.group(2))) + m.group(1) + hold("</A>"))
        pos = m.end()
    out.append(bare(text[pos:]))
    return "".join(out)


def _table_row(line):
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return cells


def _curly_quotes(text):
    """Straight double quotes as typographic ones (Mac Roman has both). Open OSCAR Server's TOC
    parser ends a message at an escaped double quote, so none may reach it; on the Mac the
    typographic quotes are also what a Mac user would type."""
    out, opening = [], True
    for i, c in enumerate(text):
        if c == '"':
            prev = text[i - 1] if i else " "
            opening = prev.isspace() or prev in "([{"
            out.append("\u201c" if opening else "\u201d")
        else:
            out.append(c)
    return "".join(out)


curly_quotes = _curly_quotes


def markdown_to_aim(md):
    """Markdown as AIM HTML: bold, italic, underline; code in Monaco; headings bold; lists
    as lines with bullets; tables as lines with cells separated by ' | '. Lines end <BR>."""
    lines = _curly_quotes(md).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    in_code = False
    for line in lines:
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        esc = html.escape(line, quote=False)
        if in_code:
            out.append(MONACO + esc.replace("  ", " &nbsp;") + "</FONT>")
            continue
        s = esc.strip()
        if re.match(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$", s):
            continue                            # a table's separator row
        if s.startswith("|") and s.count("|") >= 2:
            out.append(" | ".join(_inline(c) for c in _table_row(s)))
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            out.append("<B>" + _inline(m.group(2)) + "</B>")
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", s):
            out.append("")
            continue
        m = re.match(r"^(\s*)[-*+]\s+(.*)$", esc)
        if m:
            indent = "&nbsp;&nbsp;" * (len(m.group(1)) // 2)
            out.append(indent + "• " + _inline(m.group(2)))
            continue
        m = re.match(r"^&gt;\s?(.*)$", s)
        if m:
            out.append("<I>" + _inline(m.group(1)) + "</I>")
            continue
        out.append(_inline(s))
    while out and out[-1] == "":
        out.pop()
    while out and out[0] == "":
        out.pop(0)
    return "<BR>".join(out)


_TAG = re.compile(r"<(/?)([A-Za-z]+)[^>]*>")
PAIRED = {"B", "I", "U", "FONT", "A"}


def balanced(html_text):
    """Whether every B, I, U and FONT opened is closed, innermost first."""
    stack = []
    for m in _TAG.finditer(html_text):
        name = m.group(2).upper()
        if name not in PAIRED:
            continue
        if not m.group(1):
            stack.append(name)
        elif not stack or stack.pop() != name:
            return False
    return not stack


def balance(html_text):
    """The HTML with every B, I, U and FONT it opens closed at the end (innermost first) and
    any closing tag without its opening one left out, so no formatting carries over into
    the next message on the Mac."""
    out, stack, pos = [], [], 0
    for m in _TAG.finditer(html_text):
        name = m.group(2).upper()
        out.append(html_text[pos:m.start()])
        pos = m.end()
        if name not in PAIRED:
            out.append(m.group(0))
        elif not m.group(1):
            stack.append(name)
            out.append(m.group(0))
        elif name in stack:
            while stack:                    # close what was opened inside it, then it
                top = stack.pop()
                out.append("</%s>" % top)
                if top == name:
                    break
        # else: a stray closing tag, dropped
    out.append(html_text[pos:])
    out.extend("</%s>" % t for t in reversed(stack))
    return "".join(out)


def toc_text(text):
    """Plain text for a TOC command (a room name, an invitation): Mac Roman, and no
    straight double quote, which Open OSCAR Server's TOC parser takes as the end of the
    argument when a space follows it."""
    return to_mac_roman(_curly_quotes(text)).decode("latin-1")


def render(md):
    """Markdown as the bytes of one AIM message: HTML in Mac Roman, every tag it opens
    closed. Its only straight double quotes are those of tag attributes, never followed by
    a space (Open OSCAR Server's TOC parser ends a message at an escaped quote and space)."""
    return to_mac_roman(balance(markdown_to_aim(md)))


# ----------------------------------------------------------------------------- splitting

def paragraphs(md):
    """Markdown split at blank lines, keeping a fenced code block whole."""
    out, cur, in_code = [], [], False
    for line in md.replace("\r\n", "\n").split("\n"):
        if line.strip().startswith("```"):
            in_code = not in_code
        if not in_code and not line.strip():
            if cur:
                out.append("\n".join(cur))
                cur = []
            continue
        cur.append(line)
    if cur:
        out.append("\n".join(cur))
    return out


_SENTENCE = re.compile(r"(?<=[.!?…])[\"')\]”’]*\s+(?=\S)")


def _pieces(par, fits):
    """A paragraph too long for one message, in pieces that fit: at lines, then sentences,
    then words, then characters. A code block's pieces stay code blocks."""
    lines = par.split("\n")
    fence = lines[0].strip().startswith("```")
    if fence:
        body = [l for l in lines[1:] if not l.strip().startswith("```")]
        wrap = lambda ls: "```\n" + "\n".join(ls) + "\n```"
        return _pack(body, wrap, fits)
    if len(lines) > 1:
        return _pack(lines, "\n".join, fits)
    sentences = _SENTENCE.split(par)
    if len(sentences) > 1:
        return _pack(sentences, " ".join, fits)
    words = par.split(" ")
    if len(words) > 1:
        return _pack(words, " ".join, fits)
    out, cur = [], ""
    for ch in par:
        if cur and not fits(cur + ch):
            out.append(cur)
            cur = ""
        cur += ch
    return out + ([cur] if cur else [])


def _pack(units, join, fits):
    out, cur = [], []
    for u in units:
        if cur and fits(join(cur + [u])):
            cur.append(u)
            continue
        if cur:
            out.append(join(cur))
        if fits(join([u])):
            cur = [u]
        else:
            out.extend(_pieces(u, fits))
            cur = []
    if cur:
        out.append(join(cur))
    return out


def fitter(limit):
    """fits(md): whether md renders to at most limit bytes, and stays inside one TOC command
    once escaped."""
    def fits(md):
        b = render(md)
        escaped = len(b) + sum(b.count(c) for c in b'\\$"(){}[]')
        return len(b) <= limit and escaped <= 1900
    return fits


def split(md, limit=DEFAULT_MAX):
    """Markdown as a list of Markdown messages, each rendering to at most limit bytes:
    paragraphs packed together, a long one split at sentences."""
    fits = fitter(limit)
    return _pack(paragraphs(md), "\n\n".join, fits) if md.strip() else []


class ParagraphStream:
    """Text in as it streams; finished paragraphs out (not inside an open code block)."""

    def __init__(self):
        self.buf = ""

    def feed(self, text):
        self.buf += text
        out = []
        while True:
            i = self._boundary()
            if i < 0:
                return out
            par, self.buf = self.buf[:i], self.buf[i:].lstrip("\n")
            if par.strip():
                out.append(par.strip("\n"))

    def _boundary(self):
        pos = 0
        in_code = False
        for m in re.finditer(r"```|\n[ \t]*\n", self.buf):
            if m.group(0) == "```":
                in_code = not in_code
            elif not in_code:
                return m.start()
            pos = m.end()
        return -1

    def flush(self):
        rest, self.buf = self.buf.strip("\n"), ""
        return [rest] if rest.strip() else []


# ----------------------------------------------------------------------------- pacing

class RateClass:
    """The server's rate limit for one class, simulated: a moving average of the time
    between events over a window. Open OSCAR Server limits a client once the average falls
    below LimitLevel (ms); wait() keeps it above floor."""

    def __init__(self, window, limit, max_level, margin=400, min_gap=0.5, clock=time.monotonic):
        self.window, self.max_level = window, max_level
        self.floor = limit + margin
        self.min_gap = min_gap
        self.clock = clock
        self.level = max_level
        self.last = None

    def delay(self, now=None):
        """Seconds to wait before the next event."""
        now = self.clock() if now is None else now
        if self.last is None:
            return 0.0
        elapsed = (now - self.last) * 1000.0
        need = self.floor * self.window - self.level * (self.window - 1)
        return max(0.0, (need - elapsed) / 1000.0, self.min_gap - elapsed / 1000.0)

    def record(self, now=None):
        now = self.clock() if now is None else now
        if self.last is not None:
            elapsed = (now - self.last) * 1000.0
            self.level = min(self.max_level,
                             (self.level * (self.window - 1) + elapsed) / self.window)
        self.last = now


def im_rate(**kw):
    """IMs and invitations (Open OSCAR Server's class 3: window 20, limit 4000 ms)."""
    return RateClass(20, 4000, 6000, **kw)


def chat_rate(**kw):
    """Messages in a room (class 2: window 80, limit 1500 ms)."""
    return RateClass(80, 1500, 6000, **kw)

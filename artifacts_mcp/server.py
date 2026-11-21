"""artifacts_mcp: pages for the classic Macs' browsers, as an MCP server.

An agent makes a page (HTML 3.2 with the Netscape 2-4 extensions, GIF and JPEG images),
and the Macs open it in Mill or Netscape. Pages are folders in artifacts_dir, inside the
web root the built-in HTTP server serves (and nothing else: http_server, web_path); the
link is public_url plus the page's path in the web root. The server checks every page
against what those browsers knew and refuses anything else, saying what to change.
"""

import base64
import datetime
import html
import json
import logging
import os
import re
import secrets
import threading
import unicodedata
import urllib.parse
from html.entities import name2codepoint
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cima_core import mcp
from cima_core.shape import to_mac_roman
from cima_core.share import Share

log = logging.getLogger("artifacts-mcp")
VERSION = "1.0"

# Tag -> the attributes it may have: HTML 3.2 and the Netscape 2-4 extensions.
_ALIGN = {"align"}
ALLOWED = {
    "html": set(), "head": set(), "title": set(),
    "body": {"bgcolor", "text", "link", "vlink", "alink", "background"},
    "h1": _ALIGN, "h2": _ALIGN, "h3": _ALIGN, "h4": _ALIGN, "h5": _ALIGN, "h6": _ALIGN,
    "p": _ALIGN, "div": _ALIGN, "center": set(), "blink": set(), "address": set(),
    "br": {"clear"}, "hr": {"size", "width", "noshade", "align"},
    "font": {"size", "color", "face"}, "basefont": {"size"},
    "b": set(), "i": set(), "u": set(), "tt": set(), "em": set(), "strong": set(),
    "code": set(), "kbd": set(), "samp": set(), "var": set(), "cite": set(), "dfn": set(),
    "big": set(), "small": set(), "sub": set(), "sup": set(), "strike": set(), "s": set(),
    "pre": {"width"}, "blockquote": set(), "xmp": set(), "listing": set(),
    "ul": {"type", "compact"}, "ol": {"type", "start", "compact"}, "li": {"type", "value"},
    "dl": {"compact"}, "dt": set(), "dd": set(), "menu": {"compact"}, "dir": {"compact"},
    "a": {"href", "name"},
    "img": {"src", "alt", "align", "width", "height", "border", "hspace", "vspace"},
    "table": {"border", "cellpadding", "cellspacing", "width", "bgcolor", "align"},
    "caption": _ALIGN, "tr": {"align", "valign", "bgcolor"},
    "td": {"align", "valign", "bgcolor", "width", "height", "colspan", "rowspan", "nowrap"},
    "th": {"align", "valign", "bgcolor", "width", "height", "colspan", "rowspan", "nowrap"},
}
VOID = {"br", "hr", "img", "basefont"}
WHY = {
    "script": "no scripts: the browsers of the period run none of today's",
    "style": "no CSS: use FONT, CENTER, TABLE attributes and BGCOLOR instead",
    "form": "no forms: there is nothing to send them to",
    "input": "no forms: there is nothing to send them to",
    "select": "no forms", "textarea": "no forms", "button": "no forms",
    "iframe": "no frames", "frame": "no frames", "frameset": "no frames",
    "meta": "leave META out: the server declares the character set",
    "link": "no LINK: no style sheets or icons",
    "span": "no SPAN: use FONT, B or I",
}
HTML5 = {"article", "section", "nav", "header", "footer", "main", "aside", "figure",
         "figcaption", "video", "audio", "canvas", "svg", "picture", "source", "template",
         "details", "summary", "mark", "time", "output", "progress", "meter", "dialog"}
IMAGE_TYPES = {".gif": ("image/gif", b"GIFf"), ".jpg": ("image/jpeg", b"JPEG"),
               ".jpeg": ("image/jpeg", b"JPEG")}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,30}$")
LATIN1_ENTITIES = {n for n, c in name2codepoint.items() if c < 256}

TARGET = (
    "The pages are for 1990s browsers (Mill, Netscape 2 to 4) on classic Macs with screens "
    "of 512x342 to 864x540, in greys or 256 colours. Keep pages simple and narrow (under "
    "480 pixels: TABLE WIDTH=460 at most), readable in greys (dark text on light), small "
    "GIF or JPEG images. HTML 3.2 and the Netscape 2-4 extensions only: FONT (SIZE, COLOR, "
    "FACE), CENTER, BLINK, TABLE/TR/TD/TH (BGCOLOR, WIDTH, CELLPADDING, CELLSPACING, "
    "BORDER), BODY (BGCOLOR, TEXT, LINK, BACKGROUND), IMG (ALIGN, WIDTH, HEIGHT, ALT), HR "
    "(SIZE, WIDTH, NOSHADE), lists, PRE, BLOCKQUOTE, A (HREF, NAME), BR CLEAR, P and DIV "
    "ALIGN, headings, B, I, U, TT. No CSS, scripts, event handlers, forms, frames or HTML5 "
    "elements; text in Mac Roman (accented letters and typographic quotes are fine, emoji "
    "are not). Anything else is refused, with what to change.")


class Invalid(Exception):
    pass


class Checker(HTMLParser):
    """Collects every problem with a page, so one answer can name them all."""

    def __init__(self, images):
        super().__init__(convert_charrefs=False)
        self.images = images
        self.problems = []

    def bad(self, msg):
        if msg not in self.problems and len(self.problems) < 20:
            self.problems.append(msg)

    def handle_starttag(self, tag, attrs):
        self._tag(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        self._tag(tag, attrs)

    def _tag(self, tag, attrs):
        if tag not in ALLOWED:
            why = WHY.get(tag) or ("an HTML5 element; HTML 3.2 has none" if tag in HTML5
                                   else "not in HTML 3.2 or Netscape 2-4")
            self.bad("<%s>: %s." % (tag.upper(), why))
            return
        for name, value in attrs:
            if name.startswith("on"):
                self.bad("%s on <%s>: no event handlers (no scripts)." % (name.upper(),
                                                                           tag.upper()))
            elif name == "style":
                self.bad("STYLE on <%s>: no CSS; use FONT, ALIGN, BGCOLOR and the like."
                         % tag.upper())
            elif name not in ALLOWED[tag]:
                self.bad("%s on <%s>: not an attribute it may have here (it may have: %s)." % (
                    name.upper(), tag.upper(), ", ".join(sorted(a.upper() for a in ALLOWED[tag]))
                    or "none"))
            elif name in ("href", "src", "background") and value:
                v = value.strip().lower()
                if v.startswith(("javascript:", "vbscript:", "data:")):
                    self.bad("%s=%r: no script or data URLs." % (name.upper(), value[:40]))
                elif name in ("src", "background") and "://" not in v and \
                        value not in self.images:
                    self.bad("%s=%r on <%s>: no such image; send it in images, or use an "
                             "http URL." % (name.upper(), value, tag.upper()))

    def handle_entityref(self, name):
        if name not in LATIN1_ENTITIES:
            self.bad("&%s;: not a Latin-1 entity; old browsers show it as is." % name)

    def handle_charref(self, name):
        try:
            cp = int(name[1:], 16) if name[:1] in "xX" else int(name)
        except ValueError:
            self.bad("&#%s;: not a character reference." % name)
            return
        if cp > 255:
            self.bad("&#%s;: above 255; write the character itself (it is turned into Mac "
                     "Roman) or leave it out." % name)

    def handle_decl(self, decl):
        pass


def check(page, images):
    """Raise Invalid with every problem, or return None."""
    c = Checker(images)
    c.feed(page)
    c.close()
    if c.problems:
        raise Invalid("The page is not for the Macs' browsers. Change: " +
                      " ".join(c.problems))


def mac_roman(text, what="The page"):
    """Text as Mac Roman bytes; characters with no near equivalent are refused, not lost."""
    out = to_mac_roman(text)
    lost = sorted({ch for ch in text if ord(ch) > 127 and to_mac_roman(ch) in (b"", b"?")
                   and unicodedata.category(ch)[0] != "Z"})
    if lost:
        raise Invalid("%s has characters Mac Roman cannot show: %s. Leave them out or use "
                      "plain letters." % (what, " ".join(lost[:12])))
    return out


def with_charset(page, title):
    """The page with a charset META (and a TITLE if there is no HEAD)."""
    meta = '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=x-mac-roman">'
    m = re.search(r"<head[^>]*>", page, re.I)
    if m:
        return page[:m.end()] + meta + page[m.end():]
    head = "<HEAD><TITLE>%s</TITLE>%s</HEAD>" % (html.escape(title), meta)
    m = re.search(r"<html[^>]*>", page, re.I)
    if m:
        return page[:m.end()] + head + page[m.end():]
    return "<HTML>" + head + page + "</HTML>"


def slug(title):
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:24].strip("-")
    return s or "page"


def mac_name(title):
    name = re.sub(r"[:\x00-\x1f]", "-", title).strip().lstrip(".") or "Page"
    while len(to_mac_roman(name)) > 31:
        name = name[:-1]
    return name.strip() or "Page"


class Store:
    """The pages: each a folder in artifacts_dir (index.html and its images), which is
    inside the web root, so the web server serves it at public_url plus its path. Their
    details (title, dates, images) are kept apart, in meta_dir, so the folder holds only
    what the Macs and browsers should see. With mac_files the files are written as Mac
    files (cima_core.share: type and creator, for a share the Macs mount)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.root = cfg["artifacts_dir"]
        self.web_root = cfg["web_root"]
        self.meta_dir = cfg["meta_dir"]
        check_paths(self.web_root, self.root)
        os.makedirs(self.root, exist_ok=True)
        os.makedirs(self.meta_dir, exist_ok=True)
        self.lock = threading.Lock()
        self.share = None
        if cfg.get("mac_files"):
            self.share = Share({"root": self.root, "writable": True, "max_read": 1,
                                "max_write": max(cfg["max_html"], cfg["max_image"], 1 << 20)})

    def ids(self):
        return sorted(n[:-5] for n in os.listdir(self.meta_dir)
                      if n.endswith(".json") and not n.startswith("."))

    def meta(self, aid):
        if not isinstance(aid, str) or not re.match(r"^[a-z0-9-]{1,40}$", aid):
            raise Invalid("No artifact %r." % aid)
        try:
            with open(os.path.join(self.meta_dir, aid + ".json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            raise Invalid("No artifact %r." % aid)

    def read(self, aid, name):
        with open(os.path.join(self.root, aid, name), "rb") as f:
            return f.read()

    def url(self, aid):
        return link(self.cfg["public_url"], self.web_root, os.path.join(self.root, aid)) + "/"

    def index_url(self):
        return link(self.cfg["public_url"], self.web_root, self.root) + "/"

    def _images(self, images, existing):
        out = {}
        for im in images or []:
            if not isinstance(im, dict) or not isinstance(im.get("name"), str):
                raise Invalid("Each image is {\"name\": \"x.gif\", \"data\": base64}.")
            name = im["name"]
            ext = os.path.splitext(name)[1].lower()
            if not _NAME.match(name) or ext not in IMAGE_TYPES or name.lower() == "index.html":
                raise Invalid("Image name %r: letters, digits, '.', '-' or '_', up to 31 "
                              "characters, ending .gif, .jpg or .jpeg." % name)
            try:
                data = base64.b64decode(im.get("data") or "", validate=True)
            except ValueError:
                raise Invalid("Image %s: data is not base64." % name)
            if len(data) > self.cfg["max_image"]:
                raise Invalid("Image %s is %d bytes; at most %d. Make it smaller (fewer "
                              "colours, smaller size)." % (name, len(data),
                                                           self.cfg["max_image"]))
            if ext == ".gif" and not data.startswith((b"GIF87a", b"GIF89a")):
                raise Invalid("Image %s is not a GIF." % name)
            if ext != ".gif" and not data.startswith(b"\xff\xd8\xff"):
                raise Invalid("Image %s is not a JPEG." % name)
            out[name] = data
        return out

    def _write(self, rel, data, ftype):
        """One file under artifacts_dir: as a Mac file (TEXT or the image's type, the
        browser's creator) when mac_files, else as it is."""
        if self.share is not None:
            r = self.share.call({"action": "write", "path": rel,
                                 "content": base64.b64encode(data).decode(),
                                 "encoding": "base64", "type": ftype,
                                 "creator": self.cfg.get("creator", "MOSS")})
            if r.is_error:
                raise Invalid("The page could not be written: %s" % r.content)
            return
        path = os.path.join(self.root, rel)
        with open(path + ".new", "wb") as f:
            f.write(data)
        os.replace(path + ".new", path)

    def _mkdir(self, aid):
        d = os.path.join(self.root, aid)
        if not os.path.isdir(d):
            # 0775 and no explicit set-group-ID: a set-group-ID folder passes its group and
            # the bit on to new folders by itself
            os.makedirs(d, mode=0o775, exist_ok=True)
        return d

    def save(self, aid, title, page, images, created=None):
        old = {}
        if created is not None:
            old = {n: None for n in self.meta(aid).get("images", [])}
        new = self._images(images, old)
        names = set(old) | set(new)
        if not isinstance(page, str) or not page.strip():
            raise Invalid("Give the page's HTML.")
        check(page, names)
        body = mac_roman(with_charset(page, title))
        if len(body) > self.cfg["max_html"]:
            raise Invalid("The page is %d bytes; at most %d. Shorten it or split it in two "
                          "pages that link to each other." % (len(body), self.cfg["max_html"]))
        with self.lock:
            self._mkdir(aid)
            self._write(aid + "/index.html", body, "TEXT")
            for n, data in new.items():
                self._write(aid + "/" + n, data,
                            IMAGE_TYPES[os.path.splitext(n)[1].lower()][1].decode())
            now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            meta = {"id": aid, "title": title, "created": created or now, "updated": now,
                    "images": sorted(names)}
            self._save_meta(meta)
            self._index()
        meta["file"] = os.path.join(self.root, aid, "index.html")
        return meta

    def _save_meta(self, meta):
        path = os.path.join(self.meta_dir, meta["id"] + ".json")
        with open(path + ".new", "w") as f:
            json.dump(meta, f)
        os.replace(path + ".new", path)

    def _index(self):
        """artifacts_dir/index.html: the pages, newest first (the folder's own page; the web
        server lists no folders)."""
        self._write("index.html", index_page(self), "TEXT")

    def create(self, title, page, images):
        if not isinstance(title, str) or not title.strip():
            raise Invalid("Give the page a title.")
        title = " ".join(title.split())[:80]
        base = slug(title)
        aid = base
        while os.path.exists(os.path.join(self.root, aid)) or \
                os.path.exists(os.path.join(self.meta_dir, aid + ".json")):
            aid = "%s-%s" % (base, secrets.token_hex(2))
        try:
            return self.save(aid, title, page, images)
        except Invalid:
            d = os.path.join(self.root, aid)
            if os.path.isdir(d) and not os.path.exists(os.path.join(self.meta_dir,
                                                                    aid + ".json")):
                try:
                    os.rmdir(d)
                except OSError:
                    pass
            raise


def check_paths(web_root, artifacts_dir):
    """artifacts_dir must be web_root or inside it."""
    root = os.path.realpath(web_root)
    adir = os.path.realpath(artifacts_dir)
    if adir != root and not adir.startswith(root + os.sep):
        raise ValueError("artifacts_dir (%s) must be inside web_root (%s)"
                         % (artifacts_dir, web_root))


def link(public_url, web_root, path):
    """The link to a file or folder under web_root: public_url plus its path, encoded."""
    rel = os.path.relpath(path, web_root)
    rel = "" if rel == "." else rel
    return public_url + urllib.parse.quote(rel.replace(os.sep, "/"))


def tools(store):
    def answer(meta):
        return {"id": meta["id"], "title": meta["title"], "url": store.url(meta["id"]),
                "file": meta.get("file"), "images": meta["images"],
                "updated": meta["updated"]}

    def create(args, ctx):
        try:
            return answer(store.create(args.get("title"), args.get("html"),
                                       args.get("images")))
        except Invalid as e:
            raise mcp.ToolError(str(e))

    def update(args, ctx):
        try:
            m = store.meta(args.get("id"))
            return answer(store.save(m["id"], args.get("title") or m["title"],
                                     args.get("html"), args.get("images"), m["created"]))
        except Invalid as e:
            raise mcp.ToolError(str(e))

    def listing(args, ctx):
        items = [store.meta(i) for i in store.ids()]
        items.sort(key=lambda m: m["updated"], reverse=True)
        return {"artifacts": [{"id": m["id"], "title": m["title"], "url": store.url(m["id"]),
                               "updated": m["updated"]} for m in items],
                "index": store.index_url()}

    def read(args, ctx):
        try:
            m = store.meta(args.get("id"))
        except Invalid as e:
            raise mcp.ToolError(str(e))
        page = store.read(m["id"], "index.html").decode("mac_roman")
        return dict(answer(m), html=page)

    images = {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string", "description": "x.gif or x.jpg, used in the HTML as SRC"},
        "data": {"type": "string", "description": "the file, base64"}},
        "required": ["name", "data"]}}
    return [
        mcp.Tool("artifact_create", "Make a page for the Macs' browsers. Returns its id, "
                 "its URL (send that link to the user) and its file. " + TARGET,
                 {"type": "object", "properties": {
                     "title": {"type": "string"},
                     "html": {"type": "string", "description": "HTML 3.2 (+ Netscape 2-4)"},
                     "images": images},
                  "required": ["title", "html"]}, create),
        mcp.Tool("artifact_update", "Replace a page's HTML (and add or replace images). Same "
                 "rules as artifact_create.",
                 {"type": "object", "properties": {
                     "id": {"type": "string"}, "html": {"type": "string"},
                     "title": {"type": "string"}, "images": images},
                  "required": ["id", "html"]}, update),
        mcp.Tool("artifact_list", "The pages made so far, newest first, with their URLs.",
                 {"type": "object", "properties": {}}, listing),
        mcp.Tool("artifact_read", "A page's HTML and details.",
                 {"type": "object", "properties": {"id": {"type": "string"}},
                  "required": ["id"]}, read),
    ]


def server(store):
    return mcp.Server("artifacts", VERSION, "Pages for the classic Macs' browsers. " + TARGET +
                      " Make one for anything longer than a few lines, and send its link "
                      "in chat instead.", tools(store))


# ---------------------------------------------------------------------- the web server

def index_page(store):
    items = [store.meta(i) for i in store.ids()]
    items.sort(key=lambda m: m["updated"], reverse=True)
    rows = "".join('<LI><A HREF="%s/">%s</A> <FONT SIZE=2>%s</FONT>\n' % (
        m["id"], html.escape(m["title"]), m["updated"][:16].replace("T", " ")) for m in items)
    page = ('<HTML><HEAD><TITLE>Pages</TITLE><META HTTP-EQUIV="Content-Type" '
            'CONTENT="text/html; charset=x-mac-roman"></HEAD><BODY BGCOLOR="#FFFFFF">'
            '<H2>Pages</H2>\n<UL>\n%s</UL>\n%s</BODY></HTML>' % (
                rows, "" if items else "<P>None yet.</P>"))
    return to_mac_roman(page)


TYPES = {".html": "text/html", ".htm": "text/html", ".txt": "text/plain",
         ".text": "text/plain", ".gif": "image/gif", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf",
         ".sit": "application/x-stuffit", ".hqx": "application/mac-binhex40",
         ".bin": "application/macbinary", ".zip": "application/zip",
         ".mp3": "audio/mpeg", ".aif": "audio/x-aiff", ".aiff": "audio/x-aiff",
         ".wav": "audio/x-wav", ".mov": "video/quicktime", ".css": "text/css"}


def web_path(web_root, url_path):
    """The file a request path names under web_root, or None: percent-decoded once; no
    empty, '.' or '..' segments, none starting with '.' (dotfiles and the share's .rsrc and
    .finf), no NUL or backslash; after symbolic links it must still be inside web_root; a
    folder is its index.html (no listings); only regular files."""
    path = url_path.split("?", 1)[0].split("#", 1)[0]
    try:
        path = urllib.parse.unquote(path, errors="strict")
    except UnicodeDecodeError:
        return None
    if not path.startswith("/") or "\0" in path or "\\" in path:
        return None
    parts = path.split("/")[1:]
    trailing = parts and parts[-1] == ""
    if trailing:
        parts = parts[:-1]
    if any(p == "" or p.startswith(".") for p in parts):
        return None
    root = os.path.realpath(web_root)
    full = os.path.realpath(os.path.join(root, *parts)) if parts else root
    if full != root and not full.startswith(root + os.sep):
        return None
    if os.path.isdir(full):
        full = os.path.join(full, "index.html")
        if os.path.islink(full):
            full = os.path.realpath(full)
            if not full.startswith(root + os.sep):
                return None
    if not os.path.isfile(full):
        return None
    return full


def http_server(web_root, host, port):
    """The web server: GET and HEAD for files under web_root (web_path), nothing else."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        server_version = "cima"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype, head=False):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _get(self, head):
            full = web_path(web_root, self.path)
            if full is None:
                return self._send(404, to_mac_roman(
                    "<HTML><BODY><H2>Not found</H2></BODY></HTML>"),
                    "text/html; charset=x-mac-roman", head)
            # a folder asked for without its slash: send the browser to it, so relative
            # links (the page's images) resolve
            plain = self.path.split("?", 1)[0]
            if os.path.basename(full) == "index.html" and not plain.endswith("/") and \
                    not plain.endswith("index.html"):
                self.send_response(301)
                self.send_header("Location", plain + "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            ctype = TYPES.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
            try:
                with open(full, "rb") as f:
                    body = f.read()
            except OSError:
                return self._send(404, b"", "text/plain", head)
            if ctype == "text/html" and b"charset=x-mac-roman" in body[:600].lower():
                ctype += "; charset=x-mac-roman"
            self._send(200, body, ctype, head)

        def do_GET(self):
            self._get(False)

        def do_HEAD(self):
            self._get(True)

        def _no(self):
            self.send_response(405)
            self.send_header("Allow", "GET, HEAD")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _no

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd


DEFAULTS = {"listen": "127.0.0.1:8793", "web_root": None, "artifacts_dir": None,
            "public_url": None, "http": "0.0.0.0:8000", "meta_dir": None,
            "mac_files": False, "creator": "MOSS",
            "max_html": 64 * 1024, "max_image": 256 * 1024}


def prepare(cfg):
    for k, v in DEFAULTS.items():
        cfg.setdefault(k, v)
    for k in ("web_root", "artifacts_dir", "public_url", "meta_dir"):
        if not cfg.get(k):
            raise ValueError("artifacts_mcp: %s is required" % k)
    if not cfg["public_url"].endswith("/"):
        cfg["public_url"] += "/"
    check_paths(cfg["web_root"], cfg["artifacts_dir"])
    return cfg

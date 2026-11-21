"""share: the folder shared with the Macs, in Basilisk II's layout (as ulat-afpd serves it).

In a folder, a file NAME has its data fork in NAME, its resource fork in .rsrc/NAME and its
Finder info (32 bytes: FInfo then FXInfo) in .finf/NAME; a folder's Finder info is in its
parent's .finf too. Names are Mac names: Mac Roman, at most 31 bytes, no ':'; a ':' on the
host is '/' on the Mac. Nothing leaves the root: names that climb or start with '.' are
refused, and no symbolic link is followed out of it.
"""

import base64
import errno
import os
import stat
import struct

from cima_core.tool import Result, Tool, ToolError
from cima_core.shape import to_mac_roman

RSRC, FINF = ".rsrc", ".finf"
FINF_SIZE = 32
MAX_NAME = 31

# Type and creator for text and a few common extensions, for files written without them.
BY_EXTENSION = {
    ".txt": (b"TEXT", b"ttxt"), ".text": (b"TEXT", b"ttxt"), ".md": (b"TEXT", b"ttxt"),
    ".html": (b"TEXT", b"MOSS"), ".htm": (b"TEXT", b"MOSS"), ".csv": (b"TEXT", b"ttxt"),
    ".gif": (b"GIFf", b"ttxt"), ".jpg": (b"JPEG", b"ttxt"), ".jpeg": (b"JPEG", b"ttxt"),
    ".png": (b"PNGf", b"ttxt"), ".pdf": (b"PDF ", b"CARO"), ".sit": (b"SIT!", b"SITx"),
    ".hqx": (b"TEXT", b"SITx"), ".bin": (b"BINA", b"SITx"),
}


def _code(text, what):
    """A four-character type or creator code as bytes (Mac Roman)."""
    if not isinstance(text, str):
        raise ToolError("%s must be four characters." % what)
    b = to_mac_roman(text)
    if len(b) != 4:
        raise ToolError("%s must be exactly four characters, as 'TEXT' or 'ttxt'." % what)
    return b


def _show(code):
    return code.decode("mac_roman")


class Share(Tool):
    name = "share"
    summary = "lists, reads, writes, renames and deletes files and folders in the share"

    def __init__(self, cfg):
        self.root = os.path.realpath(cfg["root"])
        self.writable = cfg.get("writable", True)
        self.max_read = cfg.get("max_read", 64 * 1024)
        self.max_write = cfg.get("max_write", 256 * 1024)
        self.description = (
            "The folder shared with the Macs (the share), as Mac files: with resource forks "
            "and type and creator, in the layout the Macs' file server reads. Paths are "
            "relative to the share, "
            "with '/' between folder names (\"\" or \"/\" is the top). Mac names: at most 31 "
            "characters, no ':'. Actions: list (a folder: names, kinds, sizes, type and "
            "creator), read (a file's data fork as text; encoding base64 for binary; fork "
            "resource for the resource fork), info, write (creates or replaces a file; text is "
            "saved for the Mac in Mac Roman with Mac line endings and type TEXT unless type and "
            "creator say otherwise), mkdir, rename (path to new_path, also to move), delete "
            "(a file with its forks; a folder only when empty), set_type (type and creator)."
            + ("" if self.writable else " The share is read-only here."))
        self.schema = {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "read", "info", "write", "mkdir",
                                                      "rename", "delete", "set_type"]},
                "path": {"type": "string", "description": "file or folder, relative to the share"},
                "new_path": {"type": "string", "description": "rename: the new path"},
                "content": {"type": "string", "description": "write: the file's contents"},
                "encoding": {"type": "string", "enum": ["text", "base64"],
                             "description": "read/write: text (default) or base64"},
                "fork": {"type": "string", "enum": ["data", "resource"],
                         "description": "read/write: data (default) or resource (base64)"},
                "type": {"type": "string", "description": "four-character file type, as TEXT"},
                "creator": {"type": "string", "description": "four-character creator, as ttxt"},
            },
            "required": ["action", "path"],
        }

    # --- paths

    def resolve(self, path):
        """(folder, name) on the host for a share path; name is "" for the root. Refuses
        anything that would leave the root."""
        if not isinstance(path, str) or "\0" in path:
            raise ToolError("Not a valid path.")
        parts = [p for p in path.replace("\\", "/").split("/") if p not in ("",)]
        for p in parts:
            if p in (".", "..") or p.startswith("."):
                raise ToolError("Not a valid name: %s." % p)
        folder = self.root
        for p in parts[:-1]:
            folder = os.path.join(folder, p)
            self._inside(folder)
        name = parts[-1] if parts else ""
        if name:
            self._inside(os.path.join(folder, name), final=True)
        return folder, name

    def _inside(self, path, final=False):
        """Refuse a path whose real location is outside the root (a symbolic link out)."""
        real = os.path.realpath(path)
        if real != self.root and not real.startswith(self.root + os.sep):
            raise ToolError("That path leads outside the share.")
        if final and os.path.islink(path):
            raise ToolError("That is a link; the share tool does not follow links.")

    @staticmethod
    def _check_name(name):
        b = to_mac_roman(name)
        if not name or len(b) > MAX_NAME:
            raise ToolError("A Mac name is 1 to 31 characters: %s." % name)
        if ":" in name:
            raise ToolError("A Mac name cannot hold ':'.")
        return name

    def _rel(self, folder, name=""):
        rel = os.path.relpath(os.path.join(folder, name), self.root)
        return "/" if rel == "." else "/" + rel

    # --- Finder info

    def finder_info(self, folder, name):
        try:
            with open(os.path.join(folder, FINF, name), "rb") as f:
                data = f.read(FINF_SIZE)
        except OSError:
            data = b""
        return data.ljust(FINF_SIZE, b"\0")[:FINF_SIZE]

    def set_finder_info(self, folder, name, ftype=None, creator=None):
        info = bytearray(self.finder_info(folder, name))
        if ftype is not None:
            info[0:4] = ftype
        if creator is not None:
            info[4:8] = creator
        d = os.path.join(folder, FINF)
        os.makedirs(d, exist_ok=True)
        self._write_file(os.path.join(d, name), bytes(info))

    @staticmethod
    def _write_file(path, data):
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o664)
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    # --- actions

    def run(self, args, ctx=None):
        action = args.get("action")
        fn = getattr(self, "do_" + str(action), None)
        if fn is None:
            raise ToolError("No action %s." % action)
        if action in ("write", "mkdir", "rename", "delete", "set_type") and not self.writable:
            raise ToolError("The share is read-only here.")
        try:
            return fn(args)
        except OSError as e:
            raise ToolError(_oserror(e))

    def do_list(self, args):
        folder, name = self.resolve(args["path"])
        target = os.path.join(folder, name) if name else folder
        if not os.path.isdir(target):
            raise ToolError("No folder %s." % self._rel(folder, name))
        rows = []
        for entry in sorted(os.listdir(target), key=str.lower):
            if entry.startswith("."):
                continue
            p = os.path.join(target, entry)
            if os.path.islink(p):
                continue
            info = self.finder_info(target, entry)
            if os.path.isdir(p):
                rows.append("%s/  (folder)" % entry)
            else:
                rsrc = os.path.join(target, RSRC, entry)
                rsize = os.path.getsize(rsrc) if os.path.isfile(rsrc) else 0
                tc = ""
                if info[:8] != b"\0" * 8:
                    tc = "  %s/%s" % (_show(info[0:4]), _show(info[4:8]))
                rows.append("%s  %d bytes%s%s" % (entry, os.path.getsize(p),
                                                   " + %d resource" % rsize if rsize else "", tc))
        head = "%s: %d item%s" % (self._rel(target), len(rows), "" if len(rows) == 1 else "s")
        return Result("\n".join([head] + rows))

    def _file(self, args):
        folder, name = self.resolve(args["path"])
        if not name:
            raise ToolError("That is the share's top folder, not a file.")
        p = os.path.join(folder, name)
        if not os.path.isfile(p):
            raise ToolError("No file %s." % self._rel(folder, name))
        return folder, name, p

    def do_info(self, args):
        folder, name = self.resolve(args["path"])
        p = os.path.join(folder, name) if name else folder
        if not os.path.exists(p):
            raise ToolError("Nothing at %s." % self._rel(folder, name))
        if os.path.isdir(p):
            return Result("%s: a folder, %d items." % (self._rel(folder, name), len(
                [e for e in os.listdir(p) if not e.startswith(".")])))
        info = self.finder_info(folder, name)
        rsrc = os.path.join(folder, RSRC, name)
        return Result("%s: data fork %d bytes, resource fork %d bytes, type %s, creator %s." % (
            self._rel(folder, name), os.path.getsize(p),
            os.path.getsize(rsrc) if os.path.isfile(rsrc) else 0,
            repr(_show(info[0:4])), repr(_show(info[4:8]))))

    def do_read(self, args):
        folder, name, p = self._file(args)
        if args.get("fork") == "resource":
            p = os.path.join(folder, RSRC, name)
            if not os.path.isfile(p):
                return Result("%s has no resource fork." % self._rel(folder, name))
        size = os.path.getsize(p)
        with open(p, "rb") as f:
            data = f.read(self.max_read)
        more = "" if size <= self.max_read else "\n[first %d of %d bytes]" % (self.max_read, size)
        if args.get("encoding") == "base64" or args.get("fork") == "resource":
            return Result(base64.b64encode(data).decode("ascii") + more)
        if b"\0" in data[:4096]:
            raise ToolError("That file is not text; read it with encoding base64.")
        text = data.decode("mac_roman").replace("\r\n", "\n").replace("\r", "\n")
        return Result(text + more)

    def do_write(self, args):
        folder, name = self.resolve(args["path"])
        if not name:
            raise ToolError("Give a file name.")
        self._check_name(name)
        if not os.path.isdir(folder):
            raise ToolError("No folder %s." % self._rel(folder))
        content = args.get("content", "")
        if not isinstance(content, str):
            raise ToolError("content must be a string.")
        ftype = _code(args["type"], "type") if args.get("type") else None
        creator = _code(args["creator"], "creator") if args.get("creator") else None
        resource = args.get("fork") == "resource"
        if args.get("encoding") == "base64" or resource:
            try:
                data = base64.b64decode(content, validate=True)
            except ValueError:
                raise ToolError("content is not valid base64.")
            text = False
        else:
            data = to_mac_roman(content.replace("\r\n", "\n")).replace(b"\n", b"\r")
            text = True
        if len(data) > self.max_write:
            raise ToolError("That is more than %d bytes." % self.max_write)
        p = os.path.join(folder, name)
        if os.path.isdir(p):
            raise ToolError("%s is a folder." % self._rel(folder, name))
        if resource:
            if not os.path.isfile(p):
                self._write_file(p, b"")
            d = os.path.join(folder, RSRC)
            os.makedirs(d, exist_ok=True)
            self._write_file(os.path.join(d, name), data)
        else:
            self._write_file(p, data)
        info = self.finder_info(folder, name)
        if ftype is None and creator is None and info[:8] == b"\0" * 8:
            ext = os.path.splitext(name)[1].lower()
            ftype, creator = BY_EXTENSION.get(ext, (b"TEXT", b"ttxt") if text else (None, None))
        if ftype is not None or creator is not None:
            self.set_finder_info(folder, name, ftype, creator)
        info = self.finder_info(folder, name)
        return Result("Wrote %s (%d bytes%s), type %s, creator %s." % (
            self._rel(folder, name), len(data), ", resource fork" if resource else "",
            repr(_show(info[0:4])), repr(_show(info[4:8]))))

    def do_mkdir(self, args):
        folder, name = self.resolve(args["path"])
        if not name:
            raise ToolError("Give a folder name.")
        self._check_name(name)
        # 0775: the set-group-ID bit comes from the parent folder; asking for it is refused
        # under a sandbox that forbids it (systemd's RestrictSUIDSGID)
        os.mkdir(os.path.join(folder, name), 0o775)
        return Result("Made the folder %s." % self._rel(folder, name))

    def do_set_type(self, args):
        folder, name, _ = self._file(args)
        ftype = _code(args["type"], "type") if args.get("type") else None
        creator = _code(args["creator"], "creator") if args.get("creator") else None
        if ftype is None and creator is None:
            raise ToolError("Give a type, a creator or both.")
        self.set_finder_info(folder, name, ftype, creator)
        info = self.finder_info(folder, name)
        return Result("%s is now type %s, creator %s." % (
            self._rel(folder, name), repr(_show(info[0:4])), repr(_show(info[4:8]))))

    def do_rename(self, args):
        folder, name = self.resolve(args["path"])
        if not name:
            raise ToolError("The share's top folder cannot be renamed.")
        if "new_path" not in args:
            raise ToolError("Missing new_path.")
        nfolder, nname = self.resolve(args["new_path"])
        if not nname:
            raise ToolError("Give the new name.")
        self._check_name(nname)
        src, dst = os.path.join(folder, name), os.path.join(nfolder, nname)
        if not os.path.lexists(src):
            raise ToolError("Nothing at %s." % self._rel(folder, name))
        if os.path.lexists(dst) and os.path.normcase(src) != os.path.normcase(dst):
            raise ToolError("%s already exists." % self._rel(nfolder, nname))
        if not os.path.isdir(nfolder):
            raise ToolError("No folder %s." % self._rel(nfolder))
        if os.path.isdir(src) and (dst + os.sep).startswith(src + os.sep):
            raise ToolError("A folder cannot move into itself.")
        os.rename(src, dst)
        for side in (RSRC, FINF):
            s = os.path.join(folder, side, name)
            if os.path.isfile(s) and not os.path.islink(s):
                os.makedirs(os.path.join(nfolder, side), exist_ok=True)
                os.rename(s, os.path.join(nfolder, side, nname))
        return Result("Renamed %s to %s." % (self._rel(folder, name), self._rel(nfolder, nname)))

    def do_delete(self, args):
        folder, name = self.resolve(args["path"])
        if not name:
            raise ToolError("The share's top folder cannot be deleted.")
        p = os.path.join(folder, name)
        if os.path.islink(p) or not os.path.lexists(p):
            raise ToolError("Nothing at %s." % self._rel(folder, name))
        if os.path.isdir(p):
            entries = os.listdir(p)
            if any(not e.startswith(".") for e in entries):
                raise ToolError("%s is not empty." % self._rel(folder, name))
            for side in (RSRC, FINF):
                d = os.path.join(p, side)
                if os.path.isdir(d) and not os.path.islink(d):
                    if os.listdir(d):
                        raise ToolError("%s is not empty." % self._rel(folder, name))
                    os.rmdir(d)
            os.rmdir(p)
        else:
            os.unlink(p)
        for side in (RSRC, FINF):
            s = os.path.join(folder, side, name)
            if os.path.isfile(s) and not os.path.islink(s):
                os.unlink(s)
        return Result("Deleted %s." % self._rel(folder, name))

    # --- for /save

    def save_text(self, rel_folder, name, text):
        """Write a text file for the Mac in rel_folder (made if missing); returns its path.
        A name already taken gets a number."""
        folder, sub = self.resolve(rel_folder)
        folder = os.path.join(folder, sub) if sub else folder
        os.makedirs(folder, 0o775, exist_ok=True)
        self._inside(folder)
        base = name
        n = 2
        while True:
            self._check_name(name)
            if not os.path.lexists(os.path.join(folder, name)):
                break
            stem = base[:MAX_NAME - 3 - len(str(n))]
            name = "%s %d" % (stem.rstrip(), n)
            n += 1
        data = to_mac_roman(text).replace(b"\n", b"\r")
        self._write_file(os.path.join(folder, name), data)
        self.set_finder_info(folder, name, b"TEXT", b"ttxt")
        return self._rel(folder, name)


def _oserror(e):
    reasons = {errno.ENOENT: "it is not there", errno.EEXIST: "it already exists",
               errno.EACCES: "permission denied", errno.EPERM: "permission denied",
               errno.ENOTEMPTY: "the folder is not empty", errno.ENOSPC: "the disk is full",
               errno.ELOOP: "it is a link", errno.EROFS: "the share is read-only"}
    return "It did not work: %s." % reasons.get(e.errno, e.strerror or "error")

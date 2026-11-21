import base64
import http.client
import os
import shutil
import tempfile
import threading
import unittest

from cima_core import mcp
from artifacts_mcp import server as art

GIF = base64.b64encode(b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
                       b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D"
                       b"\x01\x00;").decode()
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\0" * 20 + b"\xff\xd9").decode()

RECIPE = """<HTML><HEAD><TITLE>Pancakes</TITLE></HEAD>
<BODY BGCOLOR="#FFFFFF" TEXT="#000000"><CENTER><H2>Pancakes</H2></CENTER>
<IMG SRC="pan.gif" ALT="a pan" ALIGN=LEFT WIDTH=32 HEIGHT=32>
<TABLE WIDTH=460 BORDER=1 CELLPADDING=4><TR><TH>Flour</TH><TD BGCOLOR="#DDDDDD">200 g</TD></TR>
</TABLE><P ALIGN=CENTER><FONT SIZE=2 FACE="Geneva">Café “style” &amp; &eacute;</FONT></P>
<HR SIZE=1 NOSHADE><UL><LI>Mix<LI>Fry</UL><PRE>  step  1</PRE><BR CLEAR=ALL>
<A HREF="http://cima.example:8000/">all pages</A> <BLINK>hot</BLINK></BODY></HTML>"""


class Validator(unittest.TestCase):
    def test_period_page_passes(self):
        art.check(RECIPE, {"pan.gif"})

    def rejected(self, page, *words, images=()):
        with self.assertRaises(art.Invalid) as cm:
            art.check(page, set(images))
        for w in words:
            self.assertIn(w, str(cm.exception))
        return str(cm.exception)

    def test_rejected(self):
        self.rejected('<P STYLE="color:red">x</P>', "STYLE on <P>", "no CSS")
        self.rejected("<STYLE>p{}</STYLE>", "<STYLE>", "no CSS")
        self.rejected("<SCRIPT>x()</SCRIPT>", "<SCRIPT>", "no scripts")
        self.rejected('<A HREF="#" ONCLICK="x()">a</A>', "ONCLICK on <A>", "event handlers")
        self.rejected("<FORM><INPUT></FORM>", "<FORM>", "no forms")
        self.rejected('<IFRAME SRC="x"></IFRAME>', "<IFRAME>", "no frames")
        self.rejected("<SECTION>x</SECTION>", "<SECTION>", "HTML5")
        self.rejected("<P>&hearts;</P>", "&hearts;", "Latin-1")
        self.rejected("<P>&#8364;</P>", "&#8364;", "above 255")
        self.rejected('<IMG SRC="missing.gif">', "no such image")
        self.rejected('<A HREF="javascript:x()">a</A>', "no script or data URLs")
        self.rejected('<TABLE CLASS="x"><TR><TD>a</TD></TR></TABLE>', "CLASS on <TABLE>",
                      "BGCOLOR")
        msg = self.rejected('<P STYLE="a">x</P><SCRIPT></SCRIPT>', "STYLE", "SCRIPT")
        self.assertTrue(msg.startswith("The page is not for the Macs' browsers. Change:"))

    def test_mac_roman(self):
        self.assertEqual(art.mac_roman("Café “x”"), "Café “x”"
                         .encode("mac_roman"))
        with self.assertRaises(art.Invalid) as cm:
            art.mac_roman("Hot \U0001F525 dog")
        self.assertIn("\U0001F525", str(cm.exception))
        with self.assertRaises(art.Invalid):
            art.mac_roman("中文")


class StoreAndWeb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.share = os.path.join(self.tmp, "share")
        os.makedirs(self.share)
        self.cfg = art.prepare({"web_root": self.share + "/www",
                                "artifacts_dir": self.share + "/www/pages",
                                "public_url": "http://chat.example:8000/",
                                "meta_dir": os.path.join(self.tmp, "meta"), "mac_files": True,
                                "max_html": 4096, "max_image": 2048})
        self.store = art.Store(self.cfg)
        self.tools = {t.name: t for t in art.tools(self.store)}
        self.ctx = mcp.Context("s", 1)
        self.web = art.http_server(self.cfg["web_root"], "127.0.0.1", 0)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.port = self.web.server_address[1]

    def tearDown(self):
        self.web.shutdown()
        self.web.server_close()
        shutil.rmtree(self.tmp)

    def call(self, name, **args):
        return self.tools[name].handler(args, self.ctx)

    def get(self, path, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path)
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, r.getheader("Content-Type"), body

    def test_create_serve_as_mac_files(self):
        a = self.call("artifact_create", title="Pancakes à la Mac", html=RECIPE,
                      images=[{"name": "pan.gif", "data": GIF}])
        self.assertEqual(a["id"], "pancakes-a-la-mac")
        self.assertEqual(a["url"], "http://chat.example:8000/pages/pancakes-a-la-mac/")
        folder = os.path.join(self.share, "www", "pages", "pancakes-a-la-mac")
        self.assertEqual(a["file"], os.path.join(folder, "index.html"))
        st, ct, body = self.get("/pages/pancakes-a-la-mac/")
        self.assertEqual((st, ct), (200, "text/html; charset=x-mac-roman"))
        self.assertIn("Café".encode("mac_roman"), body)
        st, ct, body = self.get("/pages/pancakes-a-la-mac/pan.gif")
        self.assertEqual((st, ct), (200, "image/gif"))
        self.assertTrue(body.startswith(b"GIF89a"))
        st, ct, body = self.get("/pages/pancakes-a-la-mac/pan.gif", "HEAD")
        self.assertEqual((st, body), (200, b""))
        self.assertEqual(self.get("/pages/pancakes-a-la-mac")[0], 301)
        # Mac files: Basilisk II layout, Finder info TEXT/MOSS and GIFf/MOSS
        with open(os.path.join(folder, ".finf", "index.html"), "rb") as f:
            self.assertEqual(f.read()[:8], b"TEXTMOSS")
        with open(os.path.join(folder, ".finf", "pan.gif"), "rb") as f:
            self.assertEqual(f.read()[:8], b"GIFfMOSS")
        # its details are not in the web root
        self.assertFalse([n for n in os.listdir(folder) if n.endswith(".json")])

    def test_index_newest_first_and_list(self):
        self.call("artifact_create", title="First", html="<P>one</P>")
        import time
        time.sleep(1.1)
        self.call("artifact_create", title="Second", html="<P>two</P>")
        st, ct, body = self.get("/pages/")
        self.assertEqual(st, 200)
        self.assertLess(body.index(b"Second"), body.index(b"First"))
        lst = self.call("artifact_list")
        self.assertEqual([x["title"] for x in lst["artifacts"]], ["Second", "First"])
        self.assertEqual(lst["index"], "http://chat.example:8000/pages/")
        self.assertEqual(self.call("artifact_read", id="first")["html"].count("<P>one</P>"), 1)

    def test_update(self):
        self.call("artifact_create", title="Note", html="<P>v1</P>")
        a = self.call("artifact_update", id="note", html='<P>v2</P><IMG SRC="p.jpg">',
                      images=[{"name": "p.jpg", "data": JPEG}])
        self.assertEqual(a["images"], ["p.jpg"])
        self.assertIn(b"v2", self.get("/pages/note/")[2])
        self.assertEqual(self.get("/pages/note/p.jpg")[1], "image/jpeg")
        with self.assertRaises(mcp.ToolError):
            self.call("artifact_update", id="nope", html="<P>x</P>")

    def test_refusals(self):
        with self.assertRaises(mcp.ToolError) as cm:
            self.call("artifact_create", title="Bad", html='<P STYLE="x">a</P>')
        self.assertIn("no CSS", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.cfg["artifacts_dir"], "bad")))
        with self.assertRaises(mcp.ToolError) as cm:
            self.call("artifact_create", title="Big", html="<P>%s</P>" % ("x" * 5000))
        self.assertIn("at most 4096", str(cm.exception))
        for im, why in (({"name": "x.gif", "data": JPEG}, "not a GIF"),
                        ({"name": "../x.gif", "data": GIF}, "Image name"),
                        ({"name": "x.png", "data": GIF}, "Image name"),
                        ({"name": "x.gif", "data": base64.b64encode(b"GIF89a" + b"\0" * 3000)
                          .decode()}, "at most 2048")):
            with self.assertRaises(mcp.ToolError) as cm:
                self.call("artifact_create", title="Img", html='<IMG SRC="x.gif">',
                          images=[im])
            self.assertIn(why, str(cm.exception))

    def test_web_root_refusals(self):
        self.call("artifact_create", title="Safe", html="<P>s</P>")
        root = self.cfg["web_root"]
        with open(os.path.join(root, "hello.txt"), "w") as f:
            f.write("hi")
        with open(os.path.join(root, ".hidden"), "w") as f:
            f.write("no")
        with open(os.path.join(self.share, "outside.txt"), "w") as f:
            f.write("no")
        os.symlink(os.path.join(self.share, "outside.txt"), os.path.join(root, "link.txt"))
        os.symlink(self.tmp, os.path.join(root, "up"))
        os.makedirs(os.path.join(root, "nofolderindex"))
        self.assertEqual(self.get("/hello.txt")[:2], (200, "text/plain"))
        for p in ("/../outside.txt", "/%2e%2e/outside.txt", "/pages/%2e%2e/%2e%2e/outside.txt",
                  "/.hidden", "/%2ehidden", "/pages/safe/.finf/index.html",
                  "/pages/safe/.finf", "/link.txt", "/up/meta/safe.json", "/nofolderindex/",
                  "/pages//safe/", "/pages/./safe/", "/x%00.txt", "/pages\\safe",
                  "/nothing.html", "/" if not os.path.exists(root + "/index.html") else "/z"):
            self.assertEqual(self.get(p)[0], 404, p)
        self.assertEqual(self.get("/pages/safe/", "POST")[0], 405)
        self.assertEqual(self.get("/pages/safe/", "DELETE")[0], 405)

    def test_artifacts_dir_inside_web_root(self):
        with self.assertRaises(ValueError):
            art.prepare({"web_root": self.share + "/www", "artifacts_dir": self.share + "/p",
                         "public_url": "http://x/", "meta_dir": self.tmp})
        with self.assertRaises(ValueError):
            art.prepare({"web_root": self.share + "/www",
                         "artifacts_dir": self.share + "/www/../p",
                         "public_url": "http://x/", "meta_dir": self.tmp})
        cfg = art.prepare({"web_root": self.share, "artifacts_dir": self.share,
                           "public_url": "http://x", "meta_dir": self.tmp})
        self.assertEqual(cfg["public_url"], "http://x/")

    def test_mill_creator(self):
        cfg = art.prepare({"web_root": self.share, "artifacts_dir": self.share + "/a2",
                           "public_url": "http://cima.example/", "meta_dir": self.tmp + "/m2",
                           "mac_files": True, "creator": "MiLL"})
        store = art.Store(cfg)
        store.create("Soup", "<P>soup</P>", None)
        self.assertEqual(store.url("soup"), "http://cima.example/a2/soup/")
        with open(os.path.join(self.share, "a2", "soup", ".finf", "index.html"), "rb") as f:
            self.assertEqual(f.read()[:8], b"TEXTMiLL")


if __name__ == "__main__":
    unittest.main()

import base64
import os
import shutil
import tempfile
import unittest

from cima_core.share import Share


class ShareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "share")
        os.mkdir(self.root)
        self.outside = os.path.join(self.tmp, "outside")
        os.mkdir(self.outside)
        with open(os.path.join(self.outside, "secret"), "w") as f:
            f.write("no")
        self.share = Share({"root": self.root, "writable": True})

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def call(self, **args):
        return self.share.call(args)

    def finf(self, folder, name):
        with open(os.path.join(self.root, folder, ".finf", name), "rb") as f:
            return f.read()

    # --- paths

    def test_refuses_climbing_and_dot_names(self):
        for p in ("../outside/secret", "a/../../outside", ".rsrc/x", "x/.finf/y", ".hidden",
                  "a\0b"):
            r = self.call(action="read", path=p)
            self.assertTrue(r.is_error, p)
        r = self.call(action="write", path="../escape.txt", content="x")
        self.assertTrue(r.is_error)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape.txt")))

    def test_refuses_symlinks_out(self):
        os.symlink(self.outside, os.path.join(self.root, "link"))
        os.symlink(os.path.join(self.outside, "secret"), os.path.join(self.root, "file"))
        self.assertTrue(self.call(action="read", path="link/secret").is_error)
        self.assertTrue(self.call(action="list", path="link").is_error)
        self.assertTrue(self.call(action="read", path="file").is_error)
        self.assertTrue(self.call(action="write", path="link/new", content="x").is_error)
        self.assertTrue(self.call(action="delete", path="file").is_error)
        self.assertTrue(os.path.exists(os.path.join(self.outside, "secret")))
        self.assertNotIn("link", self.call(action="list", path="").content)

    def test_name_rules(self):
        self.assertTrue(self.call(action="write", path="x" * 32, content="a").is_error)
        self.assertFalse(self.call(action="write", path="x" * 31, content="a").is_error)
        self.assertTrue(self.call(action="write", path="a:b", content="a").is_error)

    # --- layout

    def test_write_text_for_the_mac(self):
        r = self.call(action="write", path="Notes.txt", content="café\nline two\n")
        self.assertFalse(r.is_error, r.content)
        with open(os.path.join(self.root, "Notes.txt"), "rb") as f:
            self.assertEqual(f.read(), "café\rline two\r".encode("mac_roman"))
        info = self.finf("", "Notes.txt")
        self.assertEqual(len(info), 32)
        self.assertEqual(info[:8], b"TEXTttxt")
        self.assertEqual(self.call(action="read", path="Notes.txt").content,
                         "café\nline two\n")

    def test_type_creator_and_forks(self):
        self.call(action="mkdir", path="Stuff")
        rsrc = base64.b64encode(b"\0\0\1\0resource").decode()
        r = self.call(action="write", path="Stuff/App", content=base64.b64encode(b"DATA").decode(),
                      encoding="base64", type="APPL", creator="Wxyz")
        self.assertFalse(r.is_error, r.content)
        r = self.call(action="write", path="Stuff/App", content=rsrc, fork="resource")
        self.assertFalse(r.is_error, r.content)
        self.assertEqual(self.finf("Stuff", "App")[:8], b"APPLWxyz")
        with open(os.path.join(self.root, "Stuff", ".rsrc", "App"), "rb") as f:
            self.assertEqual(f.read(), b"\0\0\1\0resource")
        self.assertEqual(self.call(action="read", path="Stuff/App", fork="resource").content,
                         rsrc)
        listing = self.call(action="list", path="Stuff").content
        self.assertIn("App  4 bytes + 12 resource  APPL/Wxyz", listing)
        r = self.call(action="set_type", path="Stuff/App", type="TEXT")
        self.assertEqual(self.finf("Stuff", "App")[:8], b"TEXTWxyz")
        self.assertTrue(self.call(action="set_type", path="Stuff/App", type="TOOLONG").is_error)

    def test_existing_finder_info_kept(self):
        os.mkdir(os.path.join(self.root, ".finf"))
        info = b"SIT!SITx" + bytes(range(24))
        with open(os.path.join(self.root, ".finf", "a.sit"), "wb") as f:
            f.write(info)
        self.call(action="write", path="a.sit", content="AA==", encoding="base64")
        self.assertEqual(self.finf("", "a.sit"), info)
        self.call(action="set_type", path="a.sit", creator="ABCD")
        self.assertEqual(self.finf("", "a.sit"), b"SIT!ABCD" + bytes(range(24)))

    def test_rename_moves_forks(self):
        self.call(action="write", path="A", content="x", type="TEXT", creator="ttxt")
        self.call(action="write", path="A", content="AAAA", fork="resource")
        self.call(action="mkdir", path="Dir")
        r = self.call(action="rename", path="A", new_path="Dir/B")
        self.assertFalse(r.is_error, r.content)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "Dir", "B")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "Dir", ".rsrc", "B")))
        self.assertEqual(self.finf("Dir", "B")[:8], b"TEXTttxt")
        self.assertFalse(os.path.exists(os.path.join(self.root, ".rsrc", "A")))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".finf", "A")))
        self.assertTrue(self.call(action="rename", path="Dir", new_path="Dir/Inner").is_error)

    def test_delete(self):
        self.call(action="mkdir", path="D")
        self.call(action="write", path="D/F", content="x")
        self.call(action="write", path="D/F", content="AAAA", fork="resource")
        self.assertTrue(self.call(action="delete", path="D").is_error)     # not empty
        self.assertFalse(self.call(action="delete", path="D/F").is_error)
        self.assertEqual(os.listdir(os.path.join(self.root, "D", ".rsrc")), [])
        self.assertEqual(os.listdir(os.path.join(self.root, "D", ".finf")), [])
        self.assertFalse(self.call(action="delete", path="D").is_error)
        self.assertFalse(os.path.exists(os.path.join(self.root, "D")))
        self.assertTrue(self.call(action="delete", path="").is_error)

    def test_read_only(self):
        ro = Share({"root": self.root, "writable": False})
        self.assertTrue(ro.call({"action": "write", "path": "x", "content": "y"}).is_error)
        self.assertFalse(ro.call({"action": "list", "path": "/"}).is_error)

    def test_save_text(self):
        p1 = self.share.save_text("Agents", "Claude eric 11-19.txt", "hello\n")
        p2 = self.share.save_text("Agents", "Claude eric 11-19.txt", "again\n")
        self.assertEqual(p1, "/Agents/Claude eric 11-19.txt")
        self.assertNotEqual(p1, p2)
        self.assertEqual(self.finf("Agents", "Claude eric 11-19.txt")[:8], b"TEXTttxt")


if __name__ == "__main__":
    unittest.main()

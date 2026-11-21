import unittest

from cima_core import commands, shape


class Commands(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(commands.parse("/new"), ("new", ""))
        self.assertEqual(commands.parse("  /NEW  Late night  "), ("new", "Late night"))
        self.assertEqual(commands.parse("/model claude-opus-5-5"), ("model", "claude-opus-5-5"))
        self.assertEqual(commands.parse("/frob"), ("unknown", "frob"))
        self.assertIsNone(commands.parse("hello /new"))
        self.assertIsNone(commands.parse("a/b"))
        for c in ("clear", "stop", "tools", "save", "help"):
            self.assertEqual(commands.parse("/" + c), (c, ""))

    def test_addressed(self):
        self.assertEqual(commands.addressed("Claude: hi", "Claude"), (True, "hi"))
        self.assertEqual(commands.addressed("claude, what now", "Claude"), (True, "what now"))
        self.assertEqual(commands.addressed("@Claude /clear", "Claude"), (True, "/clear"))
        self.assertTrue(commands.addressed("and you @claude?", "Claude")[0])
        self.assertFalse(commands.addressed("Claudette: hi", "Claude")[0])
        self.assertFalse(commands.addressed("I like Claude", "Claude")[0])

    def test_yes(self):
        for t in ("yes", "Yes.", "YES!", " y ", "yes please"):
            self.assertTrue(commands.is_yes(t), t)
        for t in ("no", "yes but later", "ok", ""):
            self.assertFalse(commands.is_yes(t), t)


class MacRoman(unittest.TestCase):
    def test_kept(self):
        self.assertEqual(shape.to_mac_roman("café “q” — • ™"),
                         "café “q” — • ™".encode("mac_roman"))

    def test_nearest(self):
        self.assertEqual(shape.to_mac_roman("a → b"), b"a -> b")
        self.assertEqual(shape.to_mac_roman("āč"), b"ac")       # accents dropped
        self.assertEqual(shape.to_mac_roman("ok \U0001F600!"), b"ok !")   # emoji gone
        self.assertEqual(shape.to_mac_roman("中"), b"?")
        self.assertEqual(shape.to_mac_roman("½"), b"1/2")

    def test_incoming(self):
        raw = "café".encode("mac_roman").decode("latin-1")
        self.assertEqual(shape.decode_client(raw), "café")
        self.assertEqual(shape.html_to_text(
            '<HTML><BODY BGCOLOR="#ffffff"><FONT FACE="Geneva">a &amp; b<BR>c</FONT>'
            '</BODY></HTML>'), "a & b\nc")
        self.assertEqual(shape.html_to_text("plain"), "plain")


class Markdown(unittest.TestCase):
    def test_inline(self):
        self.assertEqual(shape.markdown_to_aim("**b** *i* _j_ `c` <u>u</u> [t](http://x)"),
                         '<B>b</B> <I>i</I> <I>j</I> <FONT FACE="Monaco">c</FONT> <U>u</U> '
                         '<A HREF="http://x">t</A>')

    def test_links(self):
        self.assertEqual(shape.markdown_to_aim("see [the *recipe*](http://h:8000/a_b_c/) now"),
                         'see <A HREF="http://h:8000/a_b_c/">the <I>recipe</I></A> now')
        self.assertEqual(shape.markdown_to_aim("at http://h/x_y_z/. Or *not*"),
                         'at <A HREF="http://h/x_y_z/">http://h/x_y_z/</A>. Or <I>not</I>')
        body = shape.render('[a](http://h/"x" y)').decode("mac_roman")
        self.assertTrue(shape.balanced(body))

    def test_escapes_html(self):
        self.assertEqual(shape.markdown_to_aim("a < b & c"), "a &lt; b &amp; c")

    def test_blocks(self):
        md = "# Head\n\n- one\n- two\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```\nx\n```"
        self.assertEqual(shape.markdown_to_aim(md),
                         "<B>Head</B><BR><BR>• one<BR>• two<BR><BR>a | b<BR>1 | 2"
                         '<BR><BR><FONT FACE="Monaco">x</FONT>')

    def test_snake_case_not_italic(self):
        self.assertEqual(shape.markdown_to_aim("a_b_c"), "a_b_c")


SAMPLES = [
    "plain", "**bold** and *it* and `code`", "`/new \"My Room\"` makes a room",
    'He said "hello" to me', "```\nprint(\"hi\")\n\n  x = {1: [2]}\n```",
    "**unclosed bold and `code", "# Head\n\n- a `b`\n- **c**", "<u>u</u> and <b>raw</b>",
    "| a | `b` |\n|---|---|\n| **1** | 2 |", "> quoted *it*", "$ { } [ ] ( ) \\ \" end",
    "Commands: /new [title] a room with me, /clear start over.", "My tools here:\n\n- **share**: lists files\n- **air**: reads",
]


def wire_safe(body):
    """No straight double quote followed by white space: Open OSCAR Server's TOC parser
    would end the message there."""
    import re as _re
    return not _re.search(r'"\s', body)


class Balance(unittest.TestCase):
    def test_balance(self):
        self.assertEqual(shape.balance("<B>a<I>b"), "<B>a<I>b</I></B>")
        self.assertEqual(shape.balance("a</FONT>b"), "ab")
        self.assertEqual(shape.balance('<FONT FACE="Monaco">x<B>y</FONT>z'),
                         '<FONT FACE="Monaco">x<B>y</B></FONT>z')
        self.assertEqual(shape.balance("<BR>a&lt;b"), "<BR>a&lt;b")
        self.assertTrue(shape.balanced("<B>x</B><BR>"))
        self.assertFalse(shape.balanced("<B>x"))
        self.assertFalse(shape.balanced("<B><I>x</B></I>"))

    def test_every_message_balanced_and_wire_safe(self):
        for md in SAMPLES:
            for limit in (1000, 60, 25):
                for part in shape.split(md, limit) or [md]:
                    body = shape.render(part).decode("mac_roman")
                    self.assertTrue(shape.balanced(body), (md, limit, body))
                    self.assertTrue(wire_safe(body), (md, limit, body))

    def test_toc_text(self):
        self.assertEqual(shape.toc_text('A "b" c'), "A \u201cb\u201d c".encode(
            "mac_roman").decode("latin-1"))


class Splitting(unittest.TestCase):
    def test_short_is_one(self):
        self.assertEqual(shape.split("Hello.\n\nThere.", 1000), ["Hello.\n\nThere."])

    def test_paragraphs_then_sentences(self):
        par = " ".join("Sentence number %d is here." % i for i in range(60))
        md = "Intro.\n\n" + par + "\n\nOutro."
        parts = shape.split(md, 300)
        self.assertGreater(len(parts), 3)
        for p in parts:
            self.assertLessEqual(len(shape.render(p)), 300)
            self.assertTrue(p.rstrip().endswith((".", "Outro.")), p)
        self.assertEqual(" ".join(" ".join(parts).split()), " ".join(md.split()))

    def test_word_and_char_fallback(self):
        parts = shape.split("x" * 2500, 1000)
        self.assertEqual("".join(parts), "x" * 2500)
        self.assertTrue(all(len(shape.render(p)) <= 1000 for p in parts))

    def test_code_block_pieces_stay_code(self):
        md = "```\n" + "\n".join("line %d" % i for i in range(200)) + "\n```"
        parts = shape.split(md, 500)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertTrue(p.startswith("```\n") and p.endswith("\n```"))
            self.assertLessEqual(len(shape.render(p)), 500)

    def test_toc_limit(self):
        # $ and quotes are escaped on the wire; a message must stay one TOC command
        parts = shape.split("$" * 1500, 2000)
        for p in parts:
            self.assertLessEqual(len(shape.render(p)) * 2, 1900)

    def test_stream(self):
        s = shape.ParagraphStream()
        out = []
        for ch in "One.\n\nTwo\n\n```\na\n\nb\n```\n\nThree":
            out += s.feed(ch)
        self.assertEqual(out, ["One.", "Two", "```\na\n\nb\n```"])
        self.assertEqual(s.flush(), ["Three"])


class Pacing(unittest.TestCase):
    def simulate(self, rc, n):
        """Send n events as fast as the class allows; the server's level never falls under
        its limit."""
        now = 0.0
        level, last = rc.max_level, None
        for _ in range(n):
            now += rc.delay(now)
            if last is not None:
                level = min(rc.max_level, (level * (rc.window - 1) + (now - last) * 1000)
                            / rc.window)
                self.assertGreater(level, rc.floor - rc.window)
            rc.record(now)
            last = now
        return now

    def test_im(self):
        rc = shape.im_rate(min_gap=0.5)
        t = self.simulate(rc, 100)
        self.assertGreater(t, 100 * 4.0 * 0.8)          # settles near one per 4.4 s
        self.assertLess(self.simulate(shape.im_rate(min_gap=0.5), 5), 3)   # a burst is quick

    def test_chat(self):
        self.simulate(shape.chat_rate(min_gap=0.2), 300)


if __name__ == "__main__":
    unittest.main()

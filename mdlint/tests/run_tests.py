#!/usr/bin/env python3
"""md_lint test suite (proposal 2026-12-12-markdown-lint).

Offline. Nothing here touches the real vault.
Run: cd mdlint && /usr/local/bin/python3 -B tests/run_tests.py
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))

import md_lint  # noqa: E402


def codes(text):
    return [(n, c) for n, c, _ in md_lint.lint_text(text)]


class BareTag(unittest.TestCase):
    def test_bare_placeholder_flagged(self):
        self.assertEqual(codes('the line says "unavailable (<error>)" and carries on'), [(1, "M1")])

    def test_placeholder_in_backticks_ok(self):
        self.assertEqual(codes("notes live in `Documents/<sem>/<MODULE>/`"), [])

    def test_double_backtick_span_ok(self):
        self.assertEqual(codes("split on `` /(`[^`<x>]+`)/ `` here"), [])

    def test_real_html_and_autolink_ok(self):
        self.assertEqual(codes("a<br>b <sup>2</sup> <https://example.com> <details>"), [])

    def test_escaped_bracket_ok(self):
        self.assertEqual(codes(r"write \<error> or <none\> literally"), [])

    def test_math_ok(self):
        self.assertEqual(codes("if $k<n$, $S$ can't span; if $k>n$ it is dependent"), [])
        self.assertEqual(codes("$$\n a<b, c>d \n$$"), [])

    def test_fenced_code_and_comment_ok(self):
        self.assertEqual(codes("```sh\nrun <file>\n```\n<!-- <n> -->\n<!--\n<Title>\n-->"), [])

    def test_frontmatter_skipped(self):
        self.assertEqual(codes("---\ntitle: <x>\n---\nbody"), [])

    def test_fence_in_list_and_quote(self):
        text = "> 1. ```r\n>    x <- 1\n>    ```\nafter <error>"
        self.assertEqual(codes(text), [(4, "M1")])


class Tables(unittest.TestCase):
    def test_pipe_in_code_span_flagged(self):
        text = "| A | B |\n| --- | --- |\n| x | `yes|no` |\n"
        self.assertEqual(codes(text), [(3, "M2")])

    def test_escaped_pipe_ok(self):
        text = "| A | B |\n| --- | --- |\n| x | `yes\\|no` and [[Note\\|alias]] |\n"
        self.assertEqual(codes(text), [])

    def test_short_row_flagged(self):
        text = "| A | B | C |\n|---|---|---|\n| x | y |\n"
        self.assertEqual(codes(text), [(3, "M2")])

    def test_table_under_text_flagged(self):
        text = "**Next up**\n| A | B |\n|---|---|\n| 1 | 2 |\n"
        self.assertEqual(codes(text), [(2, "M3")])

    def test_table_under_heading_or_blank_ok(self):
        self.assertEqual(codes("## Head\n| A |\n|---|\n| 1 |\n\ntext\n\n| A |\n|---|\n"), [])


class Fences(unittest.TestCase):
    def test_unclosed_fence(self):
        self.assertEqual(codes("text\n```python\nx = 1\n"), [(2, "M4")])

    def test_closed_fence_ok(self):
        self.assertEqual(codes("```\na <b>\n```\n~~~\nc\n~~~\n"), [])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        for rel, body in (("ok.md", "fine\n"), ("bad.md", "x <error>\n"),
                          ("_CHATGPT/inbox.md", "x <error>\n"),
                          ("Study/_backup/old.md", "x <error>\n"),
                          ("Projects/Proposals/a.files/fixture.md", "x <error>\n")):
            p = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            Path(p).write_text(body, encoding="utf-8")
        self.env = unittest.mock.patch.dict(os.environ, {"OBS_VAULT_ROOT": self.root})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_main(self, argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch("sys.stdout", out), unittest.mock.patch("sys.stderr", err), \
                unittest.mock.patch("sys.stdin", io.StringIO(stdin)):
            rc = md_lint.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_whole_vault_skips_excluded(self):
        rc, out, _ = self.run_main([])
        self.assertEqual(rc, 1)
        self.assertIn("bad.md:1 M1", out)
        self.assertNotIn("_CHATGPT", out)
        self.assertNotIn("_backup", out)
        self.assertNotIn(".files", out)
        self.assertIn("1 problem(s) in 1 file(s)", out)

    def test_clean_file_exit_0(self):
        rc, out, _ = self.run_main([os.path.join(self.root, "ok.md")])
        self.assertEqual(rc, 0)

    def hook(self, path):
        return self.run_main(["--hook"], json.dumps({"tool_name": "Write",
                                                    "tool_input": {"file_path": path}}))

    def test_hook_flags_bad_file(self):
        rc, out, err = self.hook(os.path.join(self.root, "bad.md"))
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("line 1 M1", err)

    def test_hook_silent_on_clean_excluded_outside_or_garbage(self):
        self.assertEqual(self.hook(os.path.join(self.root, "ok.md"))[0], 0)
        self.assertEqual(self.hook(os.path.join(self.root, "_CHATGPT/inbox.md"))[0], 0)
        self.assertEqual(self.hook("/tmp/elsewhere/bad.md")[0], 0)
        self.assertEqual(self.hook(os.path.join(self.root, "script.py"))[0], 0)
        self.assertEqual(self.run_main(["--hook"], "not json")[0], 0)

    def test_never_writes(self):
        before = {p: p.stat().st_mtime_ns for p in Path(self.root).rglob("*")}
        self.run_main([])
        after = {p: p.stat().st_mtime_ns for p in Path(self.root).rglob("*")}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main(verbosity=1)

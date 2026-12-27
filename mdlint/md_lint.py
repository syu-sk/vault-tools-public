#!/usr/bin/env python3
"""Markdown lint for the Obsidian vault (proposal 2026-12-12-markdown-lint).

Finds the patterns that make Obsidian show raw markdown:
  M1 bare-tag      a <word> placeholder outside backticks, read as an HTML tag
  M2 table-pipe    a | inside a table cell (code span or wikilink) that splits the cell
  M3 table-gap     a table directly under a line of text, with no blank line
  M4 open-fence    a ``` or ~~~ code fence that is never closed

Usage:
  md_lint.py                  lint the whole vault (skipping EXCLUDE)
  md_lint.py PATH [PATH ...]  lint these .md files or folders
  md_lint.py --summary        one line per file: count and path
  md_lint.py --hook           Claude Code PostToolUse hook: read the hook JSON on stdin,
                              lint tool_input.file_path; exit 2 with findings on stderr
Exit: 0 clean, 1 findings (2 in --hook mode). Never writes a file.
"""
from __future__ import annotations

import json
import os
import re
import sys

EXCLUDE_DIRS = {".obsidian", ".git", ".trash", ".claude", "_GEMINI", "_CHATGPT", "Ledger"}
EXCLUDE_PREFIXES = ("Study/_backup/", "Projects/Handoff/",
                    "Documents/Y1S1/BA1001/ExamGen/")  # exam page source, frozen after the final
EXCLUDE_SUFFIX_DIRS = (".files",)  # proposal attachment folders hold test fixtures

HTML_TAGS = {
    "a", "abbr", "b", "blockquote", "br", "center", "code", "dd", "del", "details", "div", "dl",
    "dt", "em", "font", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "iframe", "img", "ins",
    "kbd", "li", "mark", "ol", "p", "pre", "q", "s", "small", "span", "strong", "sub", "summary",
    "sup", "table", "tbody", "td", "th", "thead", "tr", "u", "ul", "video", "audio", "source",
}
TAG_RE = re.compile(r"(?<!\\)<(/?)([A-Za-z][A-Za-z0-9-]*)(\s[^<>]*)?/?>")
CODE_RE = re.compile(r"(`+)(.+?)\1")
MATH_RE = re.compile(r"\$\$.*?\$\$|(?<![\\$])\$(?=\S)[^$\n]*?(?<=\S)\$(?!\d)")
DELIM_RE = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")


def _vault_root():
    """Where the Obsidian vault is. OBS_VAULT_ROOT wins; then
    the usual folders. Never raises."""
    for c in (os.environ.get("OBS_VAULT_ROOT"),
              os.path.expanduser("~/vault"),
              os.path.expanduser("~/Documents/vault")):
        if c and os.path.isdir(c):
            return os.path.abspath(c)
    return os.path.expanduser("~/vault")


def _is_row(line):
    s = line.strip()
    return s.startswith("|") and s.endswith("|") and len(s) > 1


def _cells(line):
    """Cells as Obsidian splits them: on every | not preceded by a backslash."""
    s = line.strip()[1:-1]
    return re.split(r"(?<!\\)\|", s)


def lint_text(text):
    """Return a list of (line_no, code, message) for one file's text."""
    out = []
    lines = text.split("\n")
    fence = None
    fence_line = 0
    in_comment = False
    in_math_block = False
    start = 0
    if lines and lines[0].strip() == "---":  # skip YAML frontmatter
        for j in range(1, len(lines)):
            if lines[j].strip() == "---":
                start = j + 1
                break
    table_cols = None
    for i in range(start, len(lines)):
        n = i + 1
        line = lines[i]
        s = line.strip()
        # code fences inside block quotes and list items count too
        bare = re.sub(r"^(?:>\s*)*(?:(?:\d+[.)]|[-*+])\s+)?", "", s)
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{%d,}\\s*" % len(fence), bare):
                fence = None
            continue
        m = re.match(r"(`{3,}|~{3,})", bare)
        if m:
            fence = m.group(1)
            fence_line = n
            table_cols = None
            continue
        if in_math_block:
            if "$$" in s:
                in_math_block = False
            continue
        if s.startswith("$$") and s.count("$$") == 1:
            in_math_block = True
            continue
        work = line
        if in_comment:
            if "-->" in work:
                work = work.split("-->", 1)[1]
                in_comment = False
            else:
                continue
        work = re.sub(r"<!--.*?-->", "", work)
        if "<!--" in work:
            work = work.split("<!--", 1)[0]
            in_comment = True
        if "%%" in work:
            work = re.sub(r"%%.*?%%", "", work)

        # M2 / M3: tables
        if _is_row(line):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if table_cols is None and DELIM_RE.match(nxt) and "|" in nxt:
                table_cols = len(_cells(line))
                prev = lines[i - 1].strip() if i > start else ""
                if prev and not (prev.startswith("#") or prev == "---" or prev.endswith("-->")
                                 or prev.startswith("```") or prev.startswith("~~~")):
                    out.append((n, "M3", "table needs a blank line above it"))
            elif table_cols is not None and not DELIM_RE.match(line):
                cols = len(_cells(line))
                if cols != table_cols:
                    out.append((n, "M2", "row has %d cells, header has %d: escape | as \\| "
                                          "(also inside `code` and [[link|alias]])" % (cols, table_cols)))
        else:
            table_cols = None

        # M1: bare tags, outside code spans and math
        clean = CODE_RE.sub("", work)
        clean = MATH_RE.sub("", clean)
        for t in TAG_RE.finditer(clean):
            if t.group(2).lower() in HTML_TAGS:
                continue
            out.append((n, "M1", "%s is read as an HTML tag: put it in backticks" % t.group(0)))
    if fence:
        out.append((fence_line, "M4", "code fence opened here is never closed"))
    return out


def _excluded(rel):
    parts = rel.split("/")
    if any(p in EXCLUDE_DIRS for p in parts[:-1]):
        return True
    if rel.startswith(EXCLUDE_PREFIXES):
        return True
    return any(p.endswith(EXCLUDE_SUFFIX_DIRS) for p in parts[:-1])


def iter_files(root, targets):
    if not targets:
        targets = [root]
    for t in targets:
        t = os.path.abspath(t)
        if os.path.isfile(t):
            if t.endswith(".md"):
                yield t
            continue
        for dp, dns, fns in os.walk(t):
            dns[:] = sorted(d for d in dns if d not in EXCLUDE_DIRS)
            for fn in sorted(fns):
                if fn.endswith(".md"):
                    p = os.path.join(dp, fn)
                    rel = os.path.relpath(p, root).replace(os.sep, "/")
                    if not _excluded(rel):
                        yield p


def lint_file(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return lint_text(f.read())


def run_hook(root):
    try:
        data = json.load(sys.stdin)
        path = (data.get("tool_input") or {}).get("file_path") or ""
        path = os.path.abspath(path)
        if not path.endswith(".md") or not path.startswith(root + os.sep):
            return 0
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        if _excluded(rel) or not os.path.isfile(path):
            return 0
        found = lint_file(path)
    except Exception:
        return 0  # a broken hook must never block work
    if not found:
        return 0
    sys.stderr.write("Markdown that Obsidian will not render in %s (rules: vault CLAUDE.md, "
                     "'Writing markdown'). Fix these lines now:\n" % rel)
    for n, code, msg in found:
        sys.stderr.write("  line %d %s: %s\n" % (n, code, msg))
    return 2


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    root = _vault_root()
    if "--hook" in argv:
        return run_hook(root)
    summary = "--summary" in argv
    targets = [a for a in argv if not a.startswith("--")]
    total = files = 0
    for p in iter_files(root, targets):
        found = lint_file(p)
        if not found:
            continue
        files += 1
        total += len(found)
        rel = os.path.relpath(p, root)
        if summary:
            print("%3d  %s" % (len(found), rel))
        else:
            for n, code, msg in found:
                print("%s:%d %s %s" % (rel, n, code, msg))
    print("md_lint: %d problem(s) in %d file(s)" % (total, files))
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())

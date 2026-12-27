"""notes.py — H2 sections of a chapter note and their hashes (Study Engine v3, proposal §4.3).

The algorithm is copied from the v2 engine (VAULT/Study/_engine/study.py: parse_frontmatter,
parse_sections(text, 2), sha6) so a section hashes the same in both. It is copied, not imported:
v2 stays untouched and the tools do not import each other.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

_FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.DOTALL)
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_ANCHOR_RE = re.compile(r"\s*\{#[^}]*\}\s*$")


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """(frontmatter dict, body). Tolerant: bad or missing lines are skipped (as v2)."""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    fm_text, body = m.group(1), text[m.end():]
    data: dict = {}
    for line in fm_text.splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not value:
            data[key] = ""
            continue
        if value[0] in "{[":
            try:
                data[key] = json.loads(value)
                continue
            except json.JSONDecodeError:
                pass
        if len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1]
        data[key] = value
    return data, body


def sha6(text: str) -> str:
    norm = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").strip().splitlines())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:6]


@dataclass
class Section:
    heading: str
    text: str
    hash: str


def sections(text: str, level: int = 2) -> list[Section]:
    """Sections at `level` (H2 by default). Same rules as v2's parse_sections."""
    _fm, body = parse_frontmatter(text)
    out: list[Section] = []
    in_fence = False
    cur_head, cur_lines = None, []

    def flush():
        if cur_head is not None:
            block = "\n".join(cur_lines).strip()
            out.append(Section(cur_head, block, sha6(block)))

    for line in body.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        m = None if in_fence else _HEADING_RE.match(line)
        if m and len(m.group(1)) <= level:
            flush()
            if len(m.group(1)) == level:
                cur_head = _ANCHOR_RE.sub("", m.group(2)).strip()
                cur_lines = [line]
            else:
                cur_head, cur_lines = None, []
        elif cur_head is not None:
            cur_lines.append(line)
    flush()
    seen: dict[str, int] = {}
    for s in out:
        seen[s.heading] = seen.get(s.heading, 0) + 1
        if seen[s.heading] > 1:
            s.heading = f"{s.heading} ({seen[s.heading]})"
    return out


def notes_dir(vault: Path, semester: str, module: str) -> Path:
    return Path(vault) / "Documents" / semester / module


def section_hashes(vault: Path, semester: str, module: str, note: str) -> dict[str, str] | None:
    """{heading: hash} for Documents/<semester>/<module>/<note>.md, or None if the note is missing."""
    p = notes_dir(vault, semester, module) / f"{note}.md"
    if not p.is_file():
        return None
    return {s.heading: s.hash for s in sections(p.read_text(encoding="utf-8"))}

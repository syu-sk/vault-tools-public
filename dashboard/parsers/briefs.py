"""parsers/briefs.py — latest section of Briefs/YYYY-MM.md.

Per vault_structure.md: one '## <Day>, <D Month YYYY> — HH:MM:SS SGT'
section per master-brief run, newest at the top of each month's file, with
'#### New Emails / Classes / Assignments Due / Systems' subsections. This
parser reuses that text verbatim (per §4.7: "the brief's own text is
already written - reuse it verbatim, don't re-summarise a summary") rather
than re-deriving anything from it.
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

from . import _util

_SECTION_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
# Subsection headings: '#### Name' (original format) or a bare bold line '**Name**'
# (format used by master-brief runs since ~4 Oct 2026).
_SUBSECTION_RE = re.compile(r"^(?:####\s+(.+?)|\*\*([^*\n]+?)\*\*)\s*$", re.MULTILINE)

_KNOWN_SUBSECTIONS = {
    "new emails": "emails",
    "classes": "classes",
    "assignments due": "assignments",
    "assignments due (≤ 7 days)": "assignments",
    "systems": "systems",
    "study": "study",
}


def _normalize_sub_key(heading: str) -> str:
    h = heading.lower().strip()
    for prefix, key in _KNOWN_SUBSECTIONS.items():
        if h.startswith(prefix.split(" (")[0]):
            return key
    return re.sub(r"[^a-z0-9]+", "_", h).strip("_")


def _split_subsections(body: str) -> dict[str, str]:
    matches = list(_SUBSECTION_RE.finditer(body))
    if not matches:
        return {}
    out = {}
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        key = _normalize_sub_key(m.group(1) or m.group(2))
        out[key] = body[start:end].strip()
    return out


def _pick_briefs_file(briefs_dir: Path, today: _dt.date, warnings: list[str]) -> Path | None:
    current = briefs_dir / f"{today:%Y-%m}.md"
    if current.exists():
        return current
    if not briefs_dir.exists():
        warnings.append(f"briefs: {briefs_dir} does not exist")
        return None
    candidates = sorted(briefs_dir.glob("????-??.md"), reverse=True)
    if not candidates:
        warnings.append(f"briefs: no Briefs/YYYY-MM.md files found under {briefs_dir}")
        return None
    warnings.append(
        f"briefs: no file for the current month ({current.name}) - falling back to the most "
        f"recent available, {candidates[0].name}"
    )
    return candidates[0]


def parse_latest_brief(briefs_dir: Path, today: _dt.date) -> tuple[dict | None, list[str]]:
    warnings: list[str] = []
    path = _pick_briefs_file(briefs_dir, today, warnings)
    if path is None:
        return None, warnings

    text = _util.read_text(path, warnings, "briefs.latest")
    if text is None:
        return None, warnings

    matches = list(_SECTION_RE.finditer(text))
    if not matches:
        warnings.append(f"briefs.latest: no '## <run>' section found in {path}")
        return None, warnings

    first = matches[0]
    timestamp = first.group(1).strip()
    body_start = first.end()
    body_end = matches[1].start() if len(matches) > 1 else len(text)
    body = text[body_start:body_end]
    # trim a trailing '---' divider before the next run, if present
    body = re.sub(r"\n-{3,}\s*$", "", body).strip()

    sections = _split_subsections(body)
    return {"timestamp": timestamp, "sections": sections, "text": body}, warnings

"""parsers/notes.py — the module notes under Documents/<semester>/<MODULE>/ (the latest semester folder that has it), from their frontmatter, for the dashboard's
module cards and cockpit (dashboard v2).

A note counts when its frontmatter `type` is study-notes, lecture or tutorial; revision material (cheatsheets,
finals playbooks, question banks) does not. BA1001's lab/lecture/theory tracks come from the frontmatter's
`session_type`, not from file names. Nothing here guesses which chapters "should" exist: it shows what exists.
_GEMINI/ (a secondary, non-canonical source) is never read.
"""
from __future__ import annotations

import re
from pathlib import Path

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_KV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$")

# Frontmatter `type` values that count as a module note. Revision material
# (cheatsheet, finals-playbook, question-bank, ...) is deliberately not here.
NOTE_TYPES = ("study-notes", "lecture", "tutorial")

_SEMESTER_RE = re.compile(r"^Y(\d+)S(\d+)$")


def module_notes_dir(vault_root: Path, code: str, warnings: list[str]) -> Path | None:
    """The folder holding a module's notes: Documents/<semester>/<code>/ for the latest semester folder
    (Y<year>S<sem>, ordered by year then semester) that has a folder named exactly <code>. None when no
    semester has one. When more than one has it (a retaken module), the latest wins and a warning names both."""
    docs = vault_root / "Documents"
    try:
        sems = [p for p in docs.iterdir() if p.is_dir() and _SEMESTER_RE.match(p.name)]
    except OSError:
        return None
    sems.sort(key=lambda p: tuple(int(x) for x in _SEMESTER_RE.match(p.name).groups()))
    found = [s / code for s in sems if (s / code).is_dir()]
    if not found:
        return None
    if len(found) > 1:
        warnings.append(f"notes.{code}: folders in {', '.join(f.parent.name for f in found)}; "
                        f"showing {found[-1].parent.name}")
    return found[-1]


def _parse_frontmatter(text: str) -> dict[str, str]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}
    fm: dict[str, str] = {}
    for line in m.group(1).splitlines():
        kv = _KV_RE.match(line)
        if not kv:
            continue
        key, val = kv.group(1).strip(), kv.group(2).strip()
        # Skip list-valued fields (e.g. `tags: [a, b, c]`) - not needed here.
        if val.startswith("["):
            continue
        fm[key] = val.strip('"').strip("'")
    return fm


def list_module_notes(vault_root: Path, module_dir: Path, warnings: list[str]) -> list[dict]:
    """Lecture and tutorial notes (type in NOTE_TYPES), one per file, for the dashboard v2 module cockpit:
    [{title, path (vault-relative, for an obsidian:// link), modified (YYYY-MM-DD), chapter, track}],
    by track, then chapter, then title."""
    import datetime as _dt
    if not module_dir.exists():
        return []
    out = []
    for f in sorted(module_dir.glob("*.md")):
        try:
            fm = _parse_frontmatter(f.read_text(encoding="utf-8"))
            mtime = f.stat().st_mtime
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"notes.{module_dir.name}: could not read {f.name} ({exc.__class__.__name__})")
            continue
        if fm.get("type") not in NOTE_TYPES:
            continue
        chapter_raw = fm.get("chapter", "")
        out.append({
            "title": fm.get("title") or f.stem,
            "path": f.relative_to(vault_root).as_posix(),
            "modified": _dt.datetime.fromtimestamp(mtime, _dt.timezone(_dt.timedelta(hours=8))).date().isoformat(),
            "chapter": int(chapter_raw) if chapter_raw.isdigit() else None,
            "track": fm.get("session_type") or None,
        })
    out.sort(key=lambda n: (n["track"] or "", n["chapter"] if n["chapter"] is not None else 10**6, n["title"]))
    return out

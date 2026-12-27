"""parsers/canvas.py — Sync/Canvas/courses.md and assignments.md.

Both files are machine-owned by canvas_sync.py, atomically overwritten every
sync (vault_structure.md §2.3 rule 2) — this parser only ever reads them.

Known edge cases handled here (see proposal §2.1/§6):
  - CS1001A's assignments table is legitimately empty (its work lives on
    the course site, which this vault does not sync) — an empty table is valid
    data, not a warning.
  - 'Points' can be the literal string 'None' (an ungraded video/reading),
    distinct from a numeric 0.0 — the two must not be conflated.
  - All Canvas timestamps are UTC; every timestamp in data.json must be
    +08:00 (SGT) per §4.2 — conversion happens here, once, at parse time.
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

from . import _util

UTC = _dt.timezone.utc
SGT = _dt.timezone(_dt.timedelta(hours=8))


def _parse_utc_cell(cell: str | None) -> _dt.datetime | None:
    """'2026-09-28 01:00 UTC' -> aware UTC datetime, or None for '—'."""
    v = _util.clean_cell(cell or "")
    if v is None:
        return None
    v = v.replace(" UTC", "").strip()
    try:
        naive = _dt.datetime.strptime(v, "%Y-%m-%d %H:%M")
        return naive.replace(tzinfo=UTC)
    except ValueError:
        return None


def _to_sgt_iso(dt_utc: _dt.datetime | None) -> str | None:
    if dt_utc is None:
        return None
    return dt_utc.astimezone(SGT).isoformat()


def _parse_points(cell: str | None) -> float | None:
    v = _util.clean_cell(cell or "")
    if v is None:
        return None
    if v.strip().lower() == "none":
        return None
    try:
        return float(v)
    except ValueError:
        return None


def parse_courses(path: Path) -> tuple[list[dict], str | None, list[str]]:
    """Returns (courses, synced_at_iso_sgt, warnings). Each course dict:
    {'course_id', 'code', 'name', 'term', 'academic': bool}.
    """
    warnings: list[str] = []
    text = _util.read_text(path, warnings, "canvas.courses")
    if text is None:
        return [], None, warnings

    synced_raw = _util.extract_synced_at_comment(text)
    synced_at = None
    if synced_raw:
        try:
            naive = _dt.datetime.strptime(synced_raw, "%Y-%m-%d %H:%M UTC")
            synced_at = _to_sgt_iso(naive.replace(tzinfo=UTC))
        except ValueError:
            warnings.append(f"canvas.courses: could not parse 'Last synced' timestamp {synced_raw!r}")
    else:
        warnings.append("canvas.courses: no 'Last synced' comment found — freshness unknown")

    rows = _util.first_table(text, warnings)
    if not rows:
        warnings.append(f"canvas.courses: no course table found in {path}")

    courses = []
    for r in rows:
        code = (r.get("Code") or "").strip()
        if not code:
            warnings.append(f"canvas.courses: skipped row with no Code: {r!r}")
            continue
        term = (r.get("Term") or "").strip()
        courses.append({
            "course_id": (r.get("Course ID") or "").strip(),
            "code": code,
            "name": (r.get("Name") or "").strip(),
            "term": term,
            "academic": term != "Non-Academic",
        })
    return courses, synced_at, warnings


def parse_assignments(path: Path) -> tuple[dict[str, list[dict]], list[str]]:
    """Returns (assignments_by_course_code, warnings). Each assignment dict:
    {'title', 'due_utc', 'due_sgt', 'unlock_sgt', 'lock_sgt', 'points',
    'submitted': bool}. A course section with zero rows (CS1001A) yields an
    empty list for that code — that is correct data, not a gap.
    """
    warnings: list[str] = []
    text = _util.read_text(path, warnings, "canvas.assignments")
    if text is None:
        return {}, warnings

    tables = _util.find_tables(text, warnings)
    if not tables:
        warnings.append(f"canvas.assignments: no per-course tables found in {path}")
        return {}, warnings

    by_code: dict[str, list[dict]] = {}
    for t in tables:
        heading = t["heading"] or ""
        # heading looks like "BA1001 — BA1001 Data Analysis I [2610]"
        code = heading.split("—", 1)[0].strip() if "—" in heading else heading.strip()
        if not code:
            warnings.append(f"canvas.assignments: table with unparseable heading {heading!r} skipped")
            continue
        items = []
        for r in t["rows"]:
            title = (r.get("Assignment") or "").strip()
            if not title:
                continue  # a stray blank row inside an otherwise-empty table
            due_utc = _parse_utc_cell(r.get("Due"))
            submitted_raw = (r.get("Submitted") or "").strip().lower()
            items.append({
                "title": title,
                "due_utc": due_utc.isoformat() if due_utc else None,
                "due_sgt": _to_sgt_iso(due_utc),
                "unlock_sgt": _to_sgt_iso(_parse_utc_cell(r.get("Unlock"))),
                "lock_sgt": _to_sgt_iso(_parse_utc_cell(r.get("Lock"))),
                "points": _parse_points(r.get("Points")),
                "submitted": submitted_raw == "yes",
            })
        by_code[code] = items
    return by_code, warnings

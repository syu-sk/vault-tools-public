"""parsers/schedule.py — Schedule/Academic Calendar.md, Weekly Timetable.md,
Upcoming Events.md.

All three are hand-maintained (per vault_structure.md), so parsing is by
header name, tolerant of extra whitespace in the pipe-table's column
padding, and never assumes a fixed row count.
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

from . import _util

SGT = _dt.timezone(_dt.timedelta(hours=8))


def _parse_date(s: str) -> _dt.date | None:
    s = (s or "").strip()
    try:
        return _dt.date.fromisoformat(s)
    except ValueError:
        return None


def parse_academic_calendar(path: Path) -> tuple[list[dict], list[str]]:
    """Returns a list of {'week': int|None, 'period': str, 'start': date,
    'end': date}, sorted by start date, plus warnings. A row with an
    unparseable date or missing Period is skipped (with a warning) rather
    than aborting the whole table.
    """
    warnings: list[str] = []
    text = _util.read_text(path, warnings, "schedule.academic_calendar")
    if text is None:
        return [], warnings

    rows = _util.first_table(text, warnings)
    if not rows:
        warnings.append(f"schedule.academic_calendar: no week table found in {path}")
        return [], warnings

    out = []
    for r in rows:
        period = (r.get("Period") or "").strip()
        start = _parse_date(r.get("Start Date", ""))
        end = _parse_date(r.get("End Date", ""))
        if not period or start is None or end is None:
            warnings.append(f"schedule.academic_calendar: skipped malformed row {r!r}")
            continue
        week_raw = (r.get("Week") or "").strip()
        week = int(week_raw) if week_raw.isdigit() else None
        if period == "Instructional" and week is None:
            warnings.append(f"schedule.academic_calendar: Instructional row with no Week number: {r!r}")
        out.append({"week": week, "period": period, "start": start, "end": end})

    out.sort(key=lambda w: w["start"])
    return out, warnings


_TIME_RANGE_RE = re.compile(
    r"^\s*(\d{1,2}):?(\d{2})\s*([AP]M)?\s*-\s*(\d{1,2}):?(\d{2})\s*([AP]M)?\s*$", re.I
)
_TIME_SINGLE_RE = re.compile(r"^\s*(\d{1,2}):?(\d{2})\s*([AP]M)?\s*$", re.I)


def parse_upcoming_events(path: Path, today: _dt.date) -> tuple[list[dict], list[str]]:
    """Returns a list of event dicts sorted by date (the file's own claimed
    sort order is trusted but not required — we re-sort defensively), each
    with 'date', 'time_raw', 'event', 'location', 'notes', 'days_left',
    'is_deadline' (a light heuristic: the word 'deadline' appears in the
    event text, case-insensitive — good enough for the Today page's "next 7
    days" list; not a claim of certainty).
    """
    warnings: list[str] = []
    text = _util.read_text(path, warnings, "schedule.upcoming_events")
    if text is None:
        return [], warnings

    rows = _util.first_table(text, warnings)
    out = []
    for r in rows:
        d = _parse_date(r.get("Date", ""))
        if d is None:
            warnings.append(f"schedule.upcoming_events: skipped row with unparseable Date: {r!r}")
            continue
        event = (r.get("Event") or "").strip()
        out.append({
            "date": d.isoformat(),
            "time_raw": _util.clean_cell(r.get("Time", "")),
            "event": event,
            "location": _util.clean_cell(r.get("Location", "")),
            "notes": _util.clean_cell(r.get("Notes", "")),
            "days_left": (d - today).days,
            "is_deadline": "deadline" in event.lower(),
        })
    out.sort(key=lambda e: e["date"])
    return out, warnings


_MODULE_HEADING_RE = re.compile(r"^##\s+([A-Z]{2,4}\d{4}[A-Z]?)\b\s*(?:[—–:-]\s*)?(.*)$")
_WEIGHT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%?\s*$")


def parse_modules_md(path: Path) -> tuple[dict, list[str]]:
    """Schedule/Modules.md (dashboard v2, proposal 2026-11-16-dashboard-v2 §4.4): one `## <CODE>` section
    per module, each with a table `| Component | Weight | Date | Notes |`. Hand-edited, rewritten each
    semester. Returns ({code: {"name": str|None, "components": [{name, weight, date, notes}]}}, warnings).
    A missing file is no data and no warning (the page then shows no components). Weight is a number
    (a percentage) or None; Date is YYYY-MM-DD or None; a row with no Component is skipped."""
    warnings: list[str] = []
    if not path.exists():
        return {}, warnings
    text = _util.read_text(path, warnings, "schedule.modules")
    if text is None:
        return {}, warnings
    out: dict = {}
    sections: list[tuple[str, str | None, list[str]]] = []
    for line in text.splitlines():
        m = _MODULE_HEADING_RE.match(line.strip())
        if m:
            sections.append((m.group(1), m.group(2).strip() or None, []))
        elif line.startswith("## "):
            sections.append(("", None, []))  # some other section: its lines are ignored
        elif sections:
            sections[-1][2].append(line)
    for code, name, lines in sections:
        if not code:
            continue
        comps = []
        for r in _util.first_table("\n".join(lines), warnings):
            comp = _util.clean_cell(r.get("Component") or "")
            if not comp:
                continue
            raw_w = _util.clean_cell(r.get("Weight") or "")
            weight = None
            if raw_w:
                wm = _WEIGHT_RE.match(raw_w)
                if wm:
                    weight = float(wm.group(1))
                else:
                    warnings.append(f"schedule.modules: {code} {comp!r}: weight {raw_w!r} is not a number")
            raw_d = _util.clean_cell(r.get("Date") or "")
            date = _parse_date(raw_d) if raw_d else None
            if raw_d and date is None:
                warnings.append(f"schedule.modules: {code} {comp!r}: date {raw_d!r} is not YYYY-MM-DD")
            comps.append({"name": comp, "weight": weight, "date": date.isoformat() if date else None,
                          "notes": _util.clean_cell(r.get("Notes") or "") or ""})
        out[code] = {"name": name, "components": comps}
    return out, warnings

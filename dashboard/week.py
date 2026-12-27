"""week.py — the planner behind the Week page and Plans/YYYY-Www.md (dashboard v2; proposal
2026-11-16-dashboard-v2, §4.3).

Everything comes from the ledger's agenda (classes, exams, events, deadlines, with their statuses) plus the Canvas
assignments: `build_agenda_week()` assembles data.json's `week` key: per day committed and free hours, the pressure
label, the blocks to draw and the deadlines; the runway; and, in the reading and exam periods, the exams left.
`compute_day_pressure()` is the pressure rule, fully deterministic (**no LLM anywhere in this path**); README.md's
"Pressure-color rule" section states it in plain language and must stay in sync with its docstring.

The old timetable-based planner (week resolution, alternation rules, `week_plan`) was removed at the Phase 3
cutover: the ledger now expands the timetable (`ledger_cli.py expand-timetable`) and the dashboard reads the result.
"""
from __future__ import annotations

import datetime as _dt

SGT = _dt.timezone(_dt.timedelta(hours=8))


WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
]


# ---------------------------------------------------------------------------
# time helpers and the pressure rule
# ---------------------------------------------------------------------------

def _hhmm_to_minutes(s: str) -> int:
    """'0800' or '08:00' -> 480. Never raises on a well-formed 4-digit
    string; callers are expected to have already validated the shape."""
    s = s.strip().replace(":", "")
    return int(s[:2]) * 60 + int(s[2:4])


def _minutes_to_hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


# Pressure formula constants — kept here, in one place, so README.md's
# "Pressure-color rule" section (which states this formula in prose for
# the user) and compute_day_pressure()'s own docstring can both point at a
# single source of truth instead of drifting apart.
PRESSURE_DEFAULT_DEADLINE_WEIGHT = 1.5  # an ungraded item (Points: null) — roughly a BA1001 tutorial's load
PRESSURE_LOW_MAX = 4.0     # score < this -> "low"
PRESSURE_MEDIUM_MAX = 8.0  # score < this -> "medium"; >= this -> "high"


def _deadline_weight(points: float | None) -> float:
    if points is None:
        return PRESSURE_DEFAULT_DEADLINE_WEIGHT
    return round(points / 10.0, 2)


def compute_day_pressure(day_date: _dt.date, committed_hours: float, assignments_flat: list[dict]) -> tuple[str, float]:
    """Deterministic pressure bucket for one day — committed class hours
    plus a weighted deadline load for assignments due within the 48h
    window starting at that day's own midnight (i.e. due that day or the
    next). Weight per assignment is `points / 10` for a graded item, or a
    flat 1.5 for an ungraded one (`Points: null` in the Canvas source) —
    see PRESSURE_DEFAULT_DEADLINE_WEIGHT above. Score = committed_hours +
    deadline_load, bucketed low (<4) / medium (<8) / high (>=8). On top of this
    rule, a day with an active exam is always high (build_agenda_day).

    No LLM anywhere in this path (proposal §4.7) — every input is already
    in the agenda and the Canvas list, and the formula is small enough to
    read and to disagree with, on purpose. If the buckets ever feel wrong
    in practice, the fix is to change PRESSURE_LOW_MAX/PRESSURE_MEDIUM_MAX
    (and this docstring, and README.md's copy of the same rule) — not to
    add a model call.
    """
    window_start = _dt.datetime.combine(day_date, _dt.time(0, 0), tzinfo=SGT)
    window_end = window_start + _dt.timedelta(hours=48)
    load = 0.0
    for a in assignments_flat:
        if a.get("submitted") or not a.get("due_local"):
            continue
        due_dt = _dt.datetime.fromisoformat(a["due_local"])
        if window_start <= due_dt < window_end:
            load += _deadline_weight(a.get("points"))
    score = round(committed_hours + load, 2)
    if score < PRESSURE_LOW_MAX:
        bucket = "low"
    elif score < PRESSURE_MEDIUM_MAX:
        bucket = "medium"
    else:
        bucket = "high"
    return bucket, score


# ---------------------------------------------------------------------------
# Dashboard v2 (proposal 2026-11-16-dashboard-v2): free hours from the ledger agenda
# ---------------------------------------------------------------------------

def free_hours_between(committed: dict, start: _dt.datetime, end: _dt.datetime,
                       working_window: tuple[str, str]) -> float | None:
    """Free hours inside the working window between two instants, after taking out committed
    blocks. `committed` is {YYYY-MM-DD: [(start_min, end_min), ...]} (schema2.committed_intervals:
    required, active, timed classes, exams and events; a start with no end counts one hour).
    Returns None when `end` is not after `start`. Capped at 60 days, like compute_runway."""
    if end <= start:
        return None
    win_s, win_e = _hhmm_to_minutes(working_window[0]), _hhmm_to_minutes(working_window[1])
    if win_e <= win_s:
        return 0.0
    start, end = start.astimezone(SGT), end.astimezone(SGT)
    total = 0.0
    d = start.date()
    last = min(end.date(), d + _dt.timedelta(days=60))
    while d <= last:
        day0 = _dt.datetime.combine(d, _dt.time(0, 0), tzinfo=SGT)
        blocks = sorted((max(a, win_s), min(b, win_e)) for a, b in committed.get(d.isoformat(), []))
        free, cursor = [], win_s
        for a, b in blocks:
            if b <= a:
                continue
            if a > cursor:
                free.append((cursor, a))
            cursor = max(cursor, b)
        if cursor < win_e:
            free.append((cursor, win_e))
        for a, b in free:
            lo = max(day0 + _dt.timedelta(minutes=a), start)
            hi = min(day0 + _dt.timedelta(minutes=b), end)
            if hi > lo:
                total += (hi - lo).total_seconds() / 3600.0
        d += _dt.timedelta(days=1)
    return round(total, 1)


# ---------------------------------------------------------------------------
# Dashboard v2, Phase 2: the planner from the ledger agenda (proposal 2026-11-16-dashboard-v2, §4.3)
# ---------------------------------------------------------------------------
#
# Committed time is the sum of required, active agenda entries of kind class, exam or event that have
# a start (no end -> a one-hour block, §4.9); cancelled classes therefore commit nothing. Deadlines
# counted are Canvas assignments (with their points, as compute_day_pressure always weighed them) plus
# required ledger deadlines (not from Canvas; the default weight). An exam day is always "high".

AGENDA_COMMITTED_KINDS = ("class", "exam", "event")
AGENDA_DEADLINE_KINDS = ("deadline", "assessment")
WEEK_LABELS = {"reading": "Reading week", "recess": "Recess week", "exam": "Examinations", "vacation": "Vacation"}


def agenda_block(entry: dict) -> tuple[int, int] | None:
    """(start_min, end_min) for a timed agenda entry; a start with no end is one hour. None when the
    entry has no start or its times do not parse."""
    if not entry.get("start"):
        return None
    try:
        s = _hhmm_to_minutes(entry["start"])
        e = _hhmm_to_minutes(entry["end"]) if entry.get("end") else s + 60
    except (ValueError, IndexError, AttributeError):
        return None
    return (s, e) if e > s else None


def is_committed(entry: dict) -> bool:
    return (entry.get("kind") in AGENDA_COMMITTED_KINDS and entry.get("obligation") == "required"
            and entry.get("status") == "active" and agenda_block(entry) is not None)


def agenda_committed(agenda: list[dict]) -> dict:
    """{date: [(start_min, end_min), ...]} of the committed entries (see the note above)."""
    out: dict = {}
    for day in agenda:
        for e in day.get("entries") or []:
            if is_committed(e):
                out.setdefault(day["date"], []).append(agenda_block(e))
    return out


def _due_instant(date_s: str, start: str | None) -> _dt.datetime:
    d = _dt.date.fromisoformat(date_s)
    if start:
        return _dt.datetime.combine(d, _dt.time(_hhmm_to_minutes(start) // 60, _hhmm_to_minutes(start) % 60), tzinfo=SGT)
    return _dt.datetime.combine(d, _dt.time(23, 59), tzinfo=SGT)


def ledger_deadlines(agenda: list[dict]) -> list[dict]:
    """Required, active deadline and assessment entries that do not come from Canvas, in the shape
    compute_day_pressure reads (`due_local`, `points` None -> the default weight, `submitted`)."""
    out = []
    for day in agenda:
        for e in day.get("entries") or []:
            if e.get("kind") not in AGENDA_DEADLINE_KINDS or e.get("obligation") != "required":
                continue
            if e.get("status") != "active" or e.get("source_type") == "canvas" or e.get("submitted") is True:
                continue
            try:
                due = _due_instant(day["date"], e.get("start"))
            except (ValueError, IndexError):
                continue
            out.append({"item_id": e.get("id"), "module": e.get("module"), "title": e.get("title"),
                        "kind": e.get("kind"), "due_local": due.isoformat(), "time": e.get("start"),
                        "points": None, "submitted": False, "source": "ledger"})
    return out


def canvas_deadlines(assignments_flat: list[dict]) -> list[dict]:
    """The Canvas assignments the planner counts: dated, not submitted, not a no-submission item."""
    return [{"item_id": None, "module": a.get("module"), "title": a.get("title"), "kind": "assignment",
             "due_local": a["due_local"], "time": a["due_local"][11:16] or None, "points": a.get("points"),
             "submitted": False, "source": "canvas"}
            for a in assignments_flat
            if a.get("due_local") and not a.get("submitted") and not a.get("no_submission")]


def _free_blocks(committed: list[tuple[int, int]], window: tuple[str, str]) -> list[tuple[int, int]]:
    win_s, win_e = _hhmm_to_minutes(window[0]), _hhmm_to_minutes(window[1])
    if win_e <= win_s:
        return []
    free, cursor = [], win_s
    for a, b in sorted((max(a, win_s), min(b, win_e)) for a, b in committed):
        if b <= a:
            continue
        if a > cursor:
            free.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < win_e:
        free.append((cursor, win_e))
    return free


def _exam_finish(date_s: str, e: dict) -> _dt.datetime:
    block = agenda_block(e)
    d = _dt.date.fromisoformat(date_s)
    if block:
        return _dt.datetime.combine(d, _dt.time(0, 0), tzinfo=SGT) + _dt.timedelta(minutes=block[1])
    return _dt.datetime.combine(d, _dt.time(23, 59), tzinfo=SGT)


def build_agenda_day(day: dict, deadlines: list[dict], working_window: tuple[str, str]) -> dict:
    """One day of the v2 week: committed and free hours, pressure, the timed blocks (required, optional
    and cancelled, for drawing), the free blocks, the deadlines due that day and the untimed entries."""
    entries = day.get("entries") or []
    date_s = day["date"]
    d = _dt.date.fromisoformat(date_s)
    committed = [agenda_block(e) for e in entries if is_committed(e)]
    committed_hours = round(sum(b - a for a, b in committed) / 60.0, 2)
    free = _free_blocks(committed, working_window)
    free_hours = round(sum(b - a for a, b in free) / 60.0, 2)
    pressure, score = compute_day_pressure(d, committed_hours, deadlines)
    has_exam = any(e.get("kind") == "exam" and e.get("status") == "active" for e in entries)
    if has_exam:
        pressure = "high"

    blocks, all_day = [], []
    for e in entries:
        block = agenda_block(e)
        if e.get("kind") in AGENDA_COMMITTED_KINDS and block:
            blocks.append({"id": e.get("id"), "kind": e.get("kind"), "module": e.get("module"),
                           "title": e.get("title"), "start": _minutes_to_hhmm(block[0]),
                           "end": _minutes_to_hhmm(block[1]), "end_given": bool(e.get("end")),
                           "venue": e.get("venue"), "required": e.get("obligation") == "required",
                           "status": e.get("status"), "reason": e.get("reason")})
        elif e.get("kind") not in AGENDA_DEADLINE_KINDS:
            all_day.append({"id": e.get("id"), "kind": e.get("kind"), "module": e.get("module"),
                            "title": e.get("title"), "required": e.get("obligation") == "required",
                            "status": e.get("status"), "reason": e.get("reason")})
    blocks.sort(key=lambda b: (b["start"], b["end"]))

    due = []
    for x in deadlines:
        when = _dt.datetime.fromisoformat(x["due_local"])
        if when.date() == d:
            due.append({"item_id": x.get("item_id"), "module": x.get("module"), "title": x.get("title"),
                        "kind": x.get("kind"), "time": x.get("time"), "source": x["source"]})
    due.sort(key=lambda x: (x["time"] or "99:99", x["title"] or ""))

    return {"date": date_s, "day": WEEKDAY_NAMES[d.weekday()], "period": day.get("period"), "week": day.get("week"),
            "committed_hours": committed_hours, "free_hours": free_hours, "pressure": pressure,
            "pressure_score": score, "exam_day": has_exam,
            "blocks": blocks, "free_blocks": [[_minutes_to_hhmm(a), _minutes_to_hhmm(b)] for a, b in free],
            "deadlines": due, "all_day": all_day}


def build_runway(agenda: list[dict], deadlines: list[dict], now: _dt.datetime,
                 working_window: tuple[str, str]) -> list[dict]:
    """Every upcoming exam (active, not yet over) and every counted deadline still ahead, soonest first,
    with the free hours between now and it (committed blocks taken out)."""
    committed = agenda_committed(agenda)
    rows = []
    for day in agenda:
        for e in day.get("entries") or []:
            if e.get("kind") != "exam" or e.get("status") != "active":
                continue
            block = agenda_block(e)
            d = _dt.date.fromisoformat(day["date"])
            start = (_dt.datetime.combine(d, _dt.time(0, 0), tzinfo=SGT) + _dt.timedelta(minutes=block[0])
                     if block else _dt.datetime.combine(d, _dt.time(0, 0), tzinfo=SGT))
            if _exam_finish(day["date"], e) < now:
                continue
            rows.append({"item_id": e.get("id"), "title": e.get("title"), "module": e.get("module"),
                         "when": start.isoformat(), "time_known": bool(block), "kind": "exam",
                         "days_left": round((start - now).total_seconds() / 86400.0, 1),
                         "free_hours_before": free_hours_between(committed, now, start, working_window) or 0.0,
                         "unknowns": list(e.get("unknowns") or [])})
    for x in deadlines:
        when = _dt.datetime.fromisoformat(x["due_local"])
        if when <= now:
            continue
        rows.append({"item_id": x.get("item_id"), "title": x.get("title"), "module": x.get("module"),
                     "when": when.isoformat(), "time_known": bool(x.get("time")), "kind": x.get("kind"),
                     "days_left": round((when - now).total_seconds() / 86400.0, 1),
                     "free_hours_before": free_hours_between(committed, now, when, working_window) or 0.0,
                     "unknowns": []})
    rows.sort(key=lambda r: (r["when"], r["title"] or ""))
    return rows


def week_label(period: dict) -> str:
    name = (period or {}).get("name")
    if name == "teaching":
        return f"Week {period['week']}" if period.get("week") is not None else "Teaching"
    return WEEK_LABELS.get(name, "This week")


def build_agenda_week(agenda: list[dict], assignments_flat: list[dict], period: dict, now: _dt.datetime,
                      working_window: tuple[str, str]) -> dict:
    """The schema-2 `week` key (§4.9): the calendar week (Monday to Sunday) containing today, the runway,
    and, in the reading and exam periods, every remaining exam with days left and free hours before it."""
    deadlines = canvas_deadlines(assignments_flat) + ledger_deadlines(agenda)
    today = now.date()
    monday = today - _dt.timedelta(days=today.weekday())
    by_date = {day["date"]: day for day in agenda}
    days = []
    for i in range(7):
        ds = (monday + _dt.timedelta(days=i)).isoformat()
        days.append(build_agenda_day(by_date.get(ds) or {"date": ds, "period": None, "week": None, "entries": []},
                                     deadlines, working_window))
    runway = build_runway(agenda, deadlines, now, working_window)
    out = {"label": week_label(period), "starts": days[0]["date"], "ends": days[-1]["date"],
           "window": list(working_window), "days": days, "runway": runway, "exams_left": None}
    if (period or {}).get("name") in ("reading", "exam"):
        out["exams_left"] = [r for r in runway if r["kind"] == "exam"]
    return out

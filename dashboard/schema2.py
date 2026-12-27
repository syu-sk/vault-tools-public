"""schema2.py — the data.json schema 2 keys (proposal 2026-11-16-dashboard-v2, §4.3, §4.9).

Phase 1 built the keys Home reads: `schema`, `period`, `now`, `needs_you`, `agenda`, `changes`.
Phase 2 adds `opportunities` (from board.json) and `build_modules`; `week` is week.build_agenda_week.
From Phase 2 the new page reads its own file, Dashboard/app/data.json, which holds schema 2 only
(the Phase 1 review's option (b)); Sync/Dashboard/data.json keeps the old keys for the old page until
the Phase 3 cutover.

Inputs, read-only:
  - the agenda:  ledger_cli.py agenda --from=-14 --to=+60 --json   (argument list, no shell, 30 s)
  - changes:     ledger_cli.py changes --since=-14d --json
  - unread mail: intake_cli.py unreadable                            (no --after: the whole inbox)
  - Ledger/held.json (open questions only), Ledger/ops.jsonl (the reason a status was set),
    Ledger/items.json (exam-sheet facts),
    Sync/Opportunities/board.json (missing -> nothing, no warning), the Academic Calendar rows.

Nothing here imports another tool: the CLIs are run as subprocesses through `run_tool`, which the
tests replace with a stub that returns fixture output.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import week as week_mod

SGT = _dt.timezone(_dt.timedelta(hours=8))
SCHEMA_VERSION = 2

TOOLS_DIR = Path(__file__).resolve().parent.parent
LEDGER_CLI = TOOLS_DIR / "ledger" / "ledger_cli.py"
INTAKE_CLI = TOOLS_DIR / "intake" / "intake_cli.py"
PYTHON = "/usr/local/bin/python3" if os.path.exists("/usr/local/bin/python3") else sys.executable
TOOL_TIMEOUT_SECONDS = 30

# Academic Calendar "Period" column -> schema 2 period name (§4.3, amended 7 Dec 2026).
PERIOD_NAMES = {
    "instructional": "teaching",
    "recess": "recess",
    "reading": "reading",
    "examination": "exam",
    "vacation": "vacation",
    "orientation": "vacation",
}

NOW_LIMIT = 4
DEADLINE_HORIZON_DAYS = 14
CONFIRM_DONE_DAYS = 3
UNKNOWN_HORIZON_DAYS = 14
DEADLINE_KINDS = ("deadline", "assessment")
# Kinds whose timed entries occupy the day (§4.3: classes not cancelled, exams, required events).
COMMITTED_KINDS = week_mod.AGENDA_COMMITTED_KINDS

SOURCE_LABELS = {
    "email": "Email", "manual": "You", "timetable": "Timetable", "calendar": "Academic calendar",
    "canvas": "Canvas", "notes": "Notes", "scout": "Scout", "migration": "Migrated from the old tables",
}


# ---------------------------------------------------------------------------
# Running the other tools (subprocess only; replaced in tests)
# ---------------------------------------------------------------------------

def run_tool(script: Path, args: list[str]) -> tuple[int, str, str]:
    """Runs `python3 -B <script> <args...>` with a fixed argument list, no shell, a 30 s timeout.
    Returns (exit code, stdout, stderr); a timeout or a launch failure is exit code -1."""
    try:
        proc = subprocess.run([PYTHON, "-B", str(script), *args], capture_output=True, text=True,
                              timeout=TOOL_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {TOOL_TIMEOUT_SECONDS} s"
    except OSError as exc:
        return -1, "", f"could not start ({exc.__class__.__name__})"


def _tool_json(runner, script: Path, args: list[str], label: str, warnings: list[str]):
    rc, out, err = runner(script, args)
    if rc != 0:
        tail = (err or "").strip().splitlines()[-1:] or [""]
        warnings.append(f"schema2: {label} failed (exit {rc}) {tail[0][:200]}".rstrip())
        return None
    try:
        return json.loads(out)
    except ValueError:
        warnings.append(f"schema2: {label} printed something that is not JSON")
        return None


def _read_json(path: Path, label: str, warnings: list[str], missing_ok: bool = True):
    if not path.exists():
        if not missing_ok:
            warnings.append(f"schema2: {label} not found")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        warnings.append(f"schema2: could not read {label} ({exc.__class__.__name__})")
        return None


# ---------------------------------------------------------------------------
# period
# ---------------------------------------------------------------------------

def period_name(calendar_period: str | None) -> str | None:
    if not calendar_period:
        return None
    return PERIOD_NAMES.get(calendar_period.strip().lower())


def _spans(calendar_weeks: list[dict]) -> list[dict]:
    """Consecutive calendar rows with the same schema-2 name merged into one span."""
    spans: list[dict] = []
    for row in sorted(calendar_weeks, key=lambda r: r["start"]):
        name = period_name(row["period"])
        if name is None:
            continue
        if spans and spans[-1]["name"] == name:
            spans[-1]["end"] = max(spans[-1]["end"], row["end"])
            spans[-1]["rows"].append(row)
        else:
            spans.append({"name": name, "start": row["start"], "end": row["end"], "rows": [row]})
    return spans


def build_period(calendar_weeks: list[dict], today: _dt.date, warnings: list[str]) -> dict:
    """{name, week, starts, ends, next: {name, starts} | null}. A day between two rows (a weekend the
    table does not list) belongs to the span around it when both sides have the same name, otherwise
    to the span that follows. Outside the table: vacation, with a warning."""
    spans = _spans(calendar_weeks)
    empty = {"name": "vacation", "week": None, "starts": None, "ends": None, "next": None}
    if not spans:
        warnings.append("schema2: no academic calendar rows; period shown as vacation")
        return empty
    idx = None
    for i, s in enumerate(spans):
        if s["start"] <= today <= s["end"]:
            idx = i
            break
    if idx is None:
        if today < spans[0]["start"] or today > spans[-1]["end"]:
            warnings.append(f"schema2: {today.isoformat()} is outside the academic calendar; period shown as vacation")
            nxt = next((s for s in spans if s["start"] > today), None)
            empty["next"] = {"name": nxt["name"], "starts": nxt["start"].isoformat()} if nxt else None
            return empty
        idx = next(i for i, s in enumerate(spans) if s["start"] > today)  # gap day: the following span
    span = spans[idx]
    week = None
    if span["name"] == "teaching":
        row = next((r for r in span["rows"] if r["start"] <= today <= r["end"]), None)
        if row is None:  # weekend inside teaching: the week that just ended
            prior = [r for r in span["rows"] if r["end"] < today]
            row = prior[-1] if prior else None
        week = row["week"] if row else None
    nxt = spans[idx + 1] if idx + 1 < len(spans) else None
    return {
        "name": span["name"], "week": week,
        "starts": span["start"].isoformat(), "ends": span["end"].isoformat(),
        "next": {"name": nxt["name"], "starts": nxt["start"].isoformat()} if nxt else None,
    }


# ---------------------------------------------------------------------------
# agenda
# ---------------------------------------------------------------------------

def status_reasons(ops_path: Path, warnings: list[str]) -> dict:
    """{item_id: note} for the op that last set an item's status other than active (a set_status op,
    or a create whose fields carry a status). The note is the ledger's reason, e.g. 'Holiday: ...'."""
    out: dict = {}
    if not ops_path.exists():
        return out
    try:
        with open(ops_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    op = json.loads(line)
                except ValueError:
                    continue
                item_id = op.get("item_id")
                if not item_id:
                    continue
                if op.get("type") == "set_status":
                    status = op.get("status") or (op.get("fields") or {}).get("status")
                elif op.get("type") == "create":
                    status = (op.get("fields") or {}).get("status")
                else:
                    continue
                if status and status != "active":
                    out[item_id] = op.get("note") or op.get("reason") or ""
                elif status == "active":
                    out.pop(item_id, None)
    except OSError as exc:
        warnings.append(f"schema2: could not read Ledger/ops.jsonl ({exc.__class__.__name__})")
    return out


def build_agenda(raw_days, reasons: dict) -> list[dict]:
    """Passes the ledger's days through unchanged, adding `period` as the schema-2 name (the calendar's
    word kept as `calendar_period`), a `source` label per entry and, for any entry whose status is not
    active, the ledger's `reason`. Cancelled entries are kept."""
    out = []
    for day in raw_days or []:
        if not isinstance(day, dict) or not day.get("date"):
            continue
        entries = []
        for e in day.get("entries") or []:
            e = dict(e)
            e.setdefault("unknowns", [])
            e.setdefault("facts_count", 0)
            e["source"] = SOURCE_LABELS.get(e.get("source_type") or "", (e.get("source_type") or "").capitalize() or None)
            if e.get("status") and e["status"] != "active":
                e["reason"] = reasons.get(e.get("id"), "")
            entries.append(e)
        out.append({"date": day["date"], "period": period_name(day.get("period")),
                    "calendar_period": day.get("period"), "week": day.get("week"), "entries": entries})
    return out


def _entry_instant(date_s: str, start: str | None, end_of_day: bool) -> _dt.datetime:
    d = _dt.date.fromisoformat(date_s)
    if start:
        h, m = (int(x) for x in start.split(":")[:2])
        return _dt.datetime.combine(d, _dt.time(h, m), tzinfo=SGT)
    return _dt.datetime.combine(d, _dt.time(23, 59) if end_of_day else _dt.time(0, 0), tzinfo=SGT)


def committed_intervals(agenda: list[dict]) -> dict:
    """{date: [(start_min, end_min), ...]} for required, active, timed class/exam/event entries.
    A start with no end is a one-hour block (§4.9)."""
    return week_mod.agenda_committed(agenda)


def _flatten(agenda: list[dict]):
    for day in agenda:
        for e in day["entries"]:
            yield day["date"], e


# ---------------------------------------------------------------------------
# now (Next up)
# ---------------------------------------------------------------------------

def _card(date_s: str, e: dict, now: _dt.datetime, agenda: list[dict], window, intervals) -> dict:
    is_deadline = e.get("kind") in DEADLINE_KINDS
    when = _entry_instant(date_s, e.get("start"), end_of_day=is_deadline)
    return {
        "item_id": e.get("id"), "kind": e.get("kind"), "module": e.get("module"), "title": e.get("title"),
        "date": date_s, "start": e.get("start"), "end": e.get("end"), "venue": e.get("venue"),
        "days_left": round((when - now).total_seconds() / 86400.0, 1),
        "unknowns": list(e.get("unknowns") or []), "facts_count": e.get("facts_count") or 0,
        "free_hours_before": week_mod.free_hours_between(intervals, now, when, window),
        "source": e.get("source"),
    }


def next_teaching_start(calendar_weeks: list[dict], today: _dt.date) -> str | None:
    starts = sorted(r["start"] for r in calendar_weeks
                    if period_name(r["period"]) == "teaching" and r["start"] > today)
    return starts[0].isoformat() if starts else None


def build_now(agenda: list[dict], period: dict, board, now: _dt.datetime, window,
              semester_start: str | None = None) -> list[dict]:
    """At most four cards. Teaching, recess, reading and exam periods: upcoming exams first (soonest
    first), then required deadlines due within 14 days. Vacation: opportunities with a deadline, then
    the next semester's start."""
    intervals = committed_intervals(agenda)
    if period.get("name") == "vacation":
        cards = []
        for item in _board_items(board):
            if item.get("dest") != "opportunities":
                continue
            deadline = (item.get("facts") or {}).get("deadline")
            if not _is_date(deadline):
                continue
            when = _entry_instant(deadline, None, end_of_day=True)
            if when < now:
                continue
            cards.append({"kind": "opportunity", "posting_id": item.get("id"), "title": item.get("role"),
                          "module": None, "company": item.get("company"), "date": deadline,
                          "start": None, "end": None, "venue": None, "link": _http_link(item.get("link")),
                          "days_left": round((when - now).total_seconds() / 86400.0, 1),
                          "unknowns": [], "facts_count": 0, "free_hours_before": None})
        cards.sort(key=lambda c: (c["date"], -(_score(board, c["posting_id"]))))
        cards = cards[:NOW_LIMIT - 1]
        starts = semester_start
        sem = {"kind": "semester_start", "title": "Next semester starts", "module": None,
               "date": starts, "start": None, "end": None, "venue": None,
               "days_left": None, "unknowns": [] if starts else ["date"], "facts_count": 0,
               "free_hours_before": None}
        if starts:
            sem["days_left"] = round((_entry_instant(starts, None, False) - now).total_seconds() / 86400.0, 1)
        cards.append(sem)
        return cards

    exams, deadlines = [], []
    horizon = now + _dt.timedelta(days=DEADLINE_HORIZON_DAYS)
    for date_s, e in _flatten(agenda):
        if e.get("status") != "active":
            continue
        if e.get("kind") == "exam":
            # An exam stays until its end (or one hour after an untimed start).
            start = _entry_instant(date_s, e.get("start"), end_of_day=False)
            finish = _entry_instant(date_s, e.get("end"), False) if e.get("end") else (
                start + _dt.timedelta(hours=1) if e.get("start") else _entry_instant(date_s, None, True))
            if finish >= now:
                exams.append((start, date_s, e))
        elif e.get("kind") in DEADLINE_KINDS and e.get("obligation") == "required" and e.get("submitted") is not True:
            due = _entry_instant(date_s, e.get("start"), end_of_day=True)
            if now <= due <= horizon:
                deadlines.append((due, date_s, e))
    exams.sort(key=lambda x: (x[0], x[2].get("title") or ""))
    deadlines.sort(key=lambda x: (x[0], x[2].get("title") or ""))
    picked = (exams + deadlines)[:NOW_LIMIT]
    return [_card(d, e, now, agenda, window, intervals) for _, d, e in picked]


def _is_date(s) -> bool:
    try:
        _dt.date.fromisoformat(s)
        return True
    except (TypeError, ValueError):
        return False


def _http_link(url):
    """A job-board link only if it is http(s); anything else (javascript:, data:, a path) is None.
    Board links are untrusted (audit 12 Dec 2026)."""
    if isinstance(url, str) and re.match(r"https?://", url.strip(), re.IGNORECASE):
        return url.strip()
    return None


def _board_items(board) -> list:
    if not isinstance(board, dict):
        return []
    items = board.get("items")
    return items if isinstance(items, list) else []


def _score(board, posting_id) -> float:
    for it in _board_items(board):
        if it.get("id") == posting_id:
            return it.get("score") or 0
    return 0


# ---------------------------------------------------------------------------
# needs_you
# ---------------------------------------------------------------------------

def open_questions(held) -> list[dict]:
    """Held questions with no `answered` key (answered ones stay in the file by design)."""
    out = []
    for q in held if isinstance(held, list) else []:
        if not isinstance(q, dict) or "answered" in q or not q.get("id"):
            continue
        out.append({"type": "question", "question_id": q["id"], "text": q.get("text") or "",
                    "can_always": bool(q.get("order_template")), "asked": q.get("asked")})
    return out


def build_needs_you(agenda: list[dict], held, unreadable, board, now: _dt.datetime) -> list[dict]:
    today = now.date()
    out = open_questions(held)

    # Required deadlines due in the past three days, still active, not submitted on Canvas. Only ledger
    # items: a Canvas-only entry has no ledger id that `ledger_cli.py done` could mark.
    earliest = today - _dt.timedelta(days=CONFIRM_DONE_DAYS)
    for date_s, e in _flatten(agenda):
        if e.get("kind") not in DEADLINE_KINDS or e.get("obligation") != "required":
            continue
        if e.get("status") != "active" or e.get("submitted") is True or e.get("source_type") == "canvas":
            continue
        d = _dt.date.fromisoformat(date_s)
        due = _entry_instant(date_s, e.get("start"), end_of_day=True)
        if earliest <= d and due < now:
            out.append({"type": "confirm_done", "item_id": e.get("id"), "title": e.get("title"),
                        "module": e.get("module"), "date": date_s})

    for m in unreadable if isinstance(unreadable, list) else []:
        if isinstance(m, dict):
            out.append({"type": "unread_email", "header": m.get("header"), "from_name": m.get("from_name"),
                        "received": m.get("received")})

    last = today + _dt.timedelta(days=UNKNOWN_HORIZON_DAYS)
    for date_s, e in _flatten(agenda):
        if e.get("status") != "active" or not e.get("unknowns"):
            continue
        d = _dt.date.fromisoformat(date_s)
        if today <= d <= last:
            out.append({"type": "unknown", "item_id": e.get("id"), "title": e.get("title"),
                        "module": e.get("module"), "date": date_s, "missing": list(e["unknowns"])})

    # Unanswered shortlist items (board.json's shortlist arrives with scout-v2 Phase 4).
    shortlist = board.get("shortlist") if isinstance(board, dict) else None
    by_id = {it.get("id"): it for it in _board_items(board)}
    for s in shortlist if isinstance(shortlist, list) else []:
        pid = s.get("id") if isinstance(s, dict) else s
        item = by_id.get(pid) or (s if isinstance(s, dict) else {})
        if item.get("user_status") not in (None, "", "new"):
            continue
        out.append({"type": "verdict", "posting_id": pid, "title": item.get("role"), "company": item.get("company")})
    return out


# ---------------------------------------------------------------------------
# changes
# ---------------------------------------------------------------------------

def build_changes(raw) -> list[dict]:
    """Last 14 days from `ledger_cli.py changes --json`, newest first. Held questions asked in the
    window are included with held: true."""
    out = []
    if not isinstance(raw, dict):
        return out
    for r in raw.get("applied") or []:
        out.append({"ts": r.get("ts"), "summary": r.get("summary"), "source": r.get("source"),
                    "op_id": r.get("op_id"), "item_id": r.get("item_id"), "held": False})
    for q in raw.get("held") or []:
        out.append({"ts": q.get("asked"), "summary": q.get("text"), "source": "held for your answer",
                    "op_id": None, "item_id": None, "held": True})
    out.sort(key=lambda r: r.get("ts") or "", reverse=True)
    return out


# ---------------------------------------------------------------------------
# opportunities (from board.json; the page itself is Phase 3)
# ---------------------------------------------------------------------------

BOARD_LISTS = {"opportunities": "opportunities", "watchlist": "watchlist", "needs_review": "quarantined"}


def build_opportunities(board) -> dict:
    """{shortlist, counts: {opportunities, watchlist, quarantined}, items}. `items` copies board.json items
    whose dest is not hidden or archived (§4.9); quarantined = the scout's `needs_review` list."""
    items = [it for it in _board_items(board) if isinstance(it, dict) and it.get("dest") not in ("hidden", "archived")]
    counts = {name: 0 for name in BOARD_LISTS.values()}
    for it in items:
        name = BOARD_LISTS.get(it.get("dest"))
        if name:
            counts[name] += 1
    shortlist = board.get("shortlist") if isinstance(board, dict) else None
    return {"shortlist": shortlist if isinstance(shortlist, list) else [], "counts": counts, "items": items}


# ---------------------------------------------------------------------------
# modules (cards and cockpit)
# ---------------------------------------------------------------------------

def module_key(code) -> str | None:
    """'GENE1001/GEN1001' -> 'GENE1001': the ledger, the timetable and the notes folders use the first part."""
    if not code:
        return None
    return str(code).split("/", 1)[0].strip() or None


def _clean_course_name(code: str, name: str | None) -> str | None:
    if not name:
        return None
    n = name.strip()
    if n.startswith(code):
        n = n[len(code):].strip()
    n = re.sub(r"\s*\[\d+\]\s*$", "", n)
    return n or None


def _fact_source(src) -> str:
    if not isinstance(src, dict):
        return ""
    label = src.get("from_name") or SOURCE_LABELS.get(src.get("type") or "", (src.get("type") or "").capitalize())
    return label or ""


def exam_sheet(item: dict | None, entry: dict | None) -> dict | None:
    """The exam sheet for one exam: its live facts from Ledger/items.json (read-only) and the unknowns."""
    if item is None and entry is None:
        return None
    facts = []
    for f in (item or {}).get("facts") or []:
        if not isinstance(f, dict) or f.get("retracted"):
            continue
        src = f.get("source")
        facts.append({"text": f.get("text") or "", "source": _fact_source(src),
                      "added": ((src or {}).get("received") or f.get("added") or "")[:10] or None,
                      "unconfirmed": bool(f.get("unconfirmed"))})
    base = entry or item or {}
    return {"item_id": base.get("id"), "title": base.get("title"), "facts": facts,
            "unknowns": list(base.get("unknowns") or (item or {}).get("unknowns") or [])}


def read_ledger_items(vault_root: Path, warnings: list[str]) -> dict:
    """Ledger/items.json (written by ledger_cli.py; read here, never written): {item_id: item}."""
    raw = _read_json(vault_root / "Ledger" / "items.json", "Ledger/items.json", warnings)
    items = raw.get("items") if isinstance(raw, dict) else None
    return items if isinstance(items, dict) else {}


def build_modules(agenda: list[dict], now: _dt.datetime, *, canvas_modules: list[dict] | None = None,
                  modules_md: dict | None = None, notes: dict | None = None, ledger_items: dict | None = None,
                  no_submission=None) -> list[dict]:
    """One card per academic module (§4.4, §4.9): the academic Canvas courses plus any module with a
    section in Schedule/Modules.md. Exams, deadlines and overdue ledger items come from the agenda;
    submission counts and Canvas overdue from the existing per-course figures; components from
    Modules.md; notes from Documents/<semester>/<code>/; the exam sheet from Ledger/items.json.
    `no_submission(title)` says a Canvas title expects no submission (config.md's regex)."""
    canvas_modules = canvas_modules or []
    modules_md = modules_md or {}
    notes = notes or {}
    ledger_items = ledger_items or {}
    no_submission = no_submission or (lambda title: False)

    mods: dict = {}
    for c in canvas_modules:
        if not c.get("academic"):
            continue
        key = module_key(c.get("code"))
        if key:
            mods[key] = {"canvas": c}
    for code in modules_md:
        mods.setdefault(code, {})

    out = []
    for key, src in mods.items():
        c = src.get("canvas") or {}
        md = modules_md.get(key) or {}
        exams, due, overdue_ledger = [], [], 0
        for date_s, e in _flatten(agenda):
            if module_key(e.get("module")) != key or e.get("status") != "active":
                continue
            if e.get("kind") == "exam":
                start = _entry_instant(date_s, e.get("start"), end_of_day=False)
                block = week_mod.agenda_block(e)
                finish = (_dt.datetime.combine(_dt.date.fromisoformat(date_s), _dt.time(0, 0), tzinfo=SGT)
                          + _dt.timedelta(minutes=block[1])) if block else _entry_instant(date_s, None, True)
                if finish >= now:
                    exams.append((start, date_s, e))
            elif e.get("kind") in DEADLINE_KINDS and e.get("obligation") == "required" and e.get("submitted") is not True:
                if e.get("source_type") == "canvas" and no_submission(e.get("title") or ""):
                    continue
                when = _entry_instant(date_s, e.get("start"), end_of_day=True)
                if when >= now:
                    due.append((when, date_s, e))
                elif e.get("source_type") != "canvas":
                    overdue_ledger += 1
        exams.sort(key=lambda x: (x[0], x[2].get("title") or ""))
        due.sort(key=lambda x: (x[0], x[2].get("title") or ""))

        def brief(when, date_s, e):
            return {"item_id": e.get("id"), "kind": e.get("kind"), "title": e.get("title"), "date": date_s,
                    "start": e.get("start"), "end": e.get("end"), "venue": e.get("venue"),
                    "days_left": round((when - now).total_seconds() / 86400.0, 1),
                    "unknowns": list(e.get("unknowns") or []), "facts_count": e.get("facts_count") or 0}

        next_exam = brief(*exams[0]) if exams else None
        components = []
        for comp in md.get("components") or []:
            comp = dict(comp)
            comp["status"] = None if not comp.get("date") else (
                "past" if comp["date"] < now.date().isoformat() else "upcoming")
            components.append(comp)
        note_items = notes.get(key) or []
        sheet = None
        if exams:
            entry = exams[0][2]
            sheet = exam_sheet(ledger_items.get(entry.get("id")), entry)
        out.append({
            "code": key,
            "canvas_code": c.get("code"),
            "name": md.get("name") or _clean_course_name(c.get("code") or key, c.get("name")) or key,
            "academic": True,
            "next_exam": next_exam,
            "exams": [brief(*x) for x in exams],
            "next_due": brief(*due[0]) if due else None,
            "overdue_count": int(c.get("overdue_count") or 0) + overdue_ledger,
            "assignments_submitted": int(c.get("assignments_submitted") or 0),
            "assignments_total": int(c.get("assignments_total") or 0),
            "components": components,
            "weights_known": any(x.get("weight") is not None for x in components),
            "notes": {"count": len(note_items), "items": note_items},
            "exam_sheet": sheet,
        })
    far = _dt.datetime.max.replace(tzinfo=SGT)
    out.sort(key=lambda m: (_entry_instant(m["next_exam"]["date"], m["next_exam"]["start"], False)
                            if m["next_exam"] else far, m["code"]))
    return out


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def build_schema2(vault_root: Path, now: _dt.datetime, calendar_weeks: list[dict], working_window,
                  runner=None) -> tuple[dict, list[str]]:
    """Returns ({schema, period, now, needs_you, agenda, changes, opportunities}, warnings). `modules` and
    `week` need the Canvas figures too and are built in build.py from this agenda (build_modules,
    week.build_agenda_week)."""
    runner = runner or run_tool
    warnings: list[str] = []
    vroot = ["--vault-root", str(vault_root)]

    raw_agenda = _tool_json(runner, LEDGER_CLI, vroot + ["agenda", "--from=-14", "--to=+60", "--json"],
                            "ledger_cli.py agenda", warnings)
    raw_changes = _tool_json(runner, LEDGER_CLI, vroot + ["changes", "--since=-14d", "--json"],
                             "ledger_cli.py changes", warnings)
    unreadable = _tool_json(runner, INTAKE_CLI, vroot + ["unreadable"], "intake_cli.py unreadable", warnings)
    held = _read_json(vault_root / "Ledger" / "held.json", "Ledger/held.json", warnings)
    board = _read_json(vault_root / "Sync" / "Opportunities" / "board.json", "board.json", warnings)
    reasons = status_reasons(vault_root / "Ledger" / "ops.jsonl", warnings)

    period = build_period(calendar_weeks, now.date(), warnings)
    agenda = build_agenda(raw_agenda, reasons)
    return {
        "schema": SCHEMA_VERSION,
        "period": period,
        "now": build_now(agenda, period, board, now, working_window,
                         next_teaching_start(calendar_weeks, now.date())),
        "needs_you": build_needs_you(agenda, held, unreadable, board, now),
        "agenda": agenda,
        "changes": build_changes(raw_changes),
        "opportunities": build_opportunities(board),
    }, warnings

"""patterns.py: recurring Canvas deadlines tied to class sessions
(proposal 2026-11-16-ledger-and-briefs §4.6, amended 5 Dec 2026).

Deterministic, no model. A pattern is a Canvas title "<prefix> <n>" with at
least four consecutive values of n, each due within 60 minutes after the end
of a session of one session series (all timetable rows with the same module
and session type), with n increasing in session order. The pattern's rows are
the rows of the series that at least two matched items followed. Expected
items are proposed only for future sessions on those rows.
"""
from __future__ import annotations

import datetime as _dt
import re
import statistics

import ledger

WINDOW_MINUTES = 60
MIN_RUN = 4
TITLE_RE = re.compile(r"^(.*\S)\s+(\d+)$")
ACTOR = "canvas-pattern"
SOURCE = {"type": "canvas", "ref": ledger.CANVAS_PAGE, "from_name": "Canvas pattern",
          "from_kind": None, "received": None}


def _dt_of(date: str, hhmm: str) -> _dt.datetime:
    return _dt.datetime.fromisoformat(f"{date}T{hhmm}:00").replace(tzinfo=ledger.SGT)


def _weekday(date: str) -> int:
    return _dt.date.fromisoformat(date).weekday()


def sessions(items: dict, module: str, stype: str) -> list[dict]:
    """Class items of one series that are not cancelled, in time order."""
    title = f"{module} {stype}"
    out = []
    for it in items.values():
        if (it.get("kind") == "class" and it.get("module") == module and it.get("title") == title
                and it.get("status") != "cancelled" and it.get("date") and it.get("start") and it.get("end")):
            out.append({"date": it["date"], "start": it["start"], "end": it["end"],
                        "row": (_weekday(it["date"]), it["start"]),
                        "end_dt": _dt_of(it["date"], it["end"])})
    out.sort(key=lambda x: x["end_dt"])
    return out


def _numbered(canvas: list[dict], module: str) -> dict:
    """prefix -> {n: due datetime} for the module's Canvas items."""
    out: dict = {}
    for cv in canvas:
        if cv["module"] != module:
            continue
        m = TITLE_RE.match(cv["title"])
        if not m:
            continue
        due = _dt_of(cv["date"], cv["start"]) if cv["date"] and cv["start"] else None
        out.setdefault(m.group(1), {})[int(m.group(2))] = due
    return out


def _run_for(numbered: dict, sess: list[dict]):
    """The latest run of >= MIN_RUN consecutive n matched to sessions in order."""
    matched = {}
    for n, due in numbered.items():
        if due is None:
            continue
        for s in sess:
            if s["end_dt"] <= due <= s["end_dt"] + _dt.timedelta(minutes=WINDOW_MINUTES):
                matched[n] = (s, int((due - s["end_dt"]).total_seconds() // 60))
                break
    best, run = None, []
    for n in sorted(matched):
        s, _ = matched[n]
        if run and n == run[-1][0] + 1 and s["end_dt"] > matched[run[-1][0]][0]["end_dt"]:
            run.append((n, s, matched[n][1]))
        else:
            run = [(n, s, matched[n][1])]
        if len(run) >= MIN_RUN:
            best = list(run)
    return best


def detect(canvas: list[dict], items: dict, timetable_rows: list[dict]) -> list[dict]:
    series = []
    for r in timetable_rows:
        key = (r["module"], r["type"])
        if key not in series:
            series.append(key)
    found = []
    for module, stype in series:
        sess = sessions(items, module, stype)
        if not sess:
            continue
        for prefix, numbered in sorted(_numbered(canvas, module).items()):
            run = _run_for(numbered, sess)
            if not run:
                continue
            counts: dict = {}
            for _, s, _ in run:
                counts[s["row"]] = counts.get(s["row"], 0) + 1
            rows = sorted(r for r, c in counts.items() if c >= 2)
            found.append({
                "module": module, "prefix": prefix, "session_type": stype,
                "rows": rows, "count": len(run),
                "offset": int(statistics.median(o for _, _, o in run)),
                "first_n": run[0][0], "last_n": run[-1][0],
                "last_session": run[-1][1]["end_dt"].isoformat(),
                "canvas_ns": sorted(n for n in numbered),
            })
    return found


def _expected_items(items: dict, p: dict) -> dict:
    rx = re.compile(rf"^{re.escape(p['module'])} {re.escape(p['prefix'])} (\d+)$")
    out = {}
    for it in items.values():
        m = rx.match(it.get("title") or "")
        if it.get("kind") == "expected" and m:
            out[int(m.group(1))] = it
    return out


def plan(canvas: list[dict], items: dict, timetable_rows: list[dict], now: _dt.datetime,
         orders: list) -> dict:
    """What `patterns --propose` would do: supersede, propose, retired."""
    out = {"patterns": [], "supersede": [], "proposals": [], "retired": []}
    for p in detect(canvas, items, timetable_rows):
        out["patterns"].append({k: v for k, v in p.items() if k != "canvas_ns"})
        canvas_ns = set(p["canvas_ns"])
        expected = _expected_items(items, p)
        for n, it in sorted(expected.items()):
            if n in canvas_ns and it.get("status") == "active":
                out["supersede"].append({"actor": ACTOR, "type": "set_status", "item_id": it["id"],
                                         "fields": {"status": "superseded"}, "source": dict(SOURCE),
                                         "note": f"Canvas now lists {p['prefix']} {n}"})
        past = [(n, it) for n, it in sorted(expected.items())
                if it.get("date") and it.get("start") and _dt_of(it["date"], it["start"]) < now]
        if len(past) >= 2 and all(n not in canvas_ns and it.get("status") == "active" for n, it in past[-2:]):
            out["retired"].append(f"{p['module']} {p['prefix']}")
            continue
        last = _dt.datetime.fromisoformat(p["last_session"])
        rows = set(tuple(r) for r in p["rows"])
        n = p["last_n"]
        accepted = any(o.get("kind") == "accept_pattern" and (o.get("params") or {}).get("module") == p["module"]
                       and (o.get("params") or {}).get("prefix") == p["prefix"] for o in orders)
        for s in sessions(items, p["module"], p["session_type"]):
            if s["end_dt"] <= last or s["row"] not in rows:
                continue
            n += 1
            due = s["end_dt"] + _dt.timedelta(minutes=p["offset"])
            if due <= now or n in canvas_ns or n in expected:
                continue
            title = f"{p['module']} {p['prefix']} {n}"
            out["proposals"].append({
                "actor": ACTOR, "type": "create", "item_id": None,
                "fields": {"kind": "expected", "module": p["module"], "title": title,
                           "date": s["date"], "start": due.strftime("%H:%M"), "end": None, "venue": None,
                           "obligation": "required", "status": "active", "unknowns": [], "facts": [],
                           "pattern": {"module": p["module"], "prefix": p["prefix"], "count": p["count"],
                                       "offset": p["offset"], "session_type": p["session_type"]}},
                "source": dict(SOURCE),
                "note": f"expected, due {p['offset']} minutes after the {p['session_type'].lower()}"})
            if not accepted:
                break  # the first proposal of a new pattern is a question; the rest wait for the answer
    return out

"""migrate.py: one-time migration of the hand-kept schedule tables into the
ledger (proposal 2026-11-16-ledger-and-briefs §4.7).

Steps, in the proposal's order:
 1. copy Schedule/Upcoming Events.md and Events Archive.md to Ledger/pre-migration/
 2. one item per table row (actor migration, level 5), kind by rule
 3. the Notes cell becomes a fact
 4. MA1001 and BA1001 final exams from Study/Y1S1/_semester.md if no row matches
 5. expand-timetable
 6. rebuild

Refuses to run when Ledger/ops.jsonl already has operations.

Run: /usr/local/bin/python3 -B migrate.py [--vault-root PATH]
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ledger  # noqa: E402

SOURCES = ("Schedule/Upcoming Events.md", "Schedule/Events Archive.md")
SEMESTER = "Study/Y1S1/_semester.md"
FINALS_FOR = ("MA1001", "BA1001")

EXAM_RE = re.compile(r"\b(practical exam|exam|midterm|final|quiz|test)\b", re.I)
DUE_RE = re.compile(r"\b(due|deadline|submission|closes|apply by|register by)\b", re.I)
# Words that mean the row is about an exam but is not the sitting itself.
NOT_SITTING_RE = re.compile(
    r"\b(due|deadline|submission|closes|apply by|register by|grading|grade|feedback|"
    r"consultation|download|survey|revision|briefing|mock|practice|lecture|preparation|"
    r"expires|verification|score)\b", re.I)
SESSION_TYPES = ("tutorial", "lecture", "recitation", "lab", "online")

TIME_RE = re.compile(
    r"^(\d{1,2}):(\d{2})\s*([AP]M)(?:\s*-\s*(\d{1,2}):(\d{2})\s*([AP]M))?$", re.I)


def classify(title: str) -> tuple[str, str]:
    """(kind, rule) for a row title. kind 'cancelled' means the cancelled
    rule fired; the caller decides between a class status and an event."""
    if EXAM_RE.search(title):
        if NOT_SITTING_RE.search(title):
            return "assessment", "exam word, not a sitting"
        return "exam", "exam word, names a sitting"
    if DUE_RE.search(title):
        return "deadline", "deadline word"
    if "cancelled" in title.lower():
        return "cancelled", "cancelled"
    low = title.lower()
    if "token" in low and "expir" in low:
        return "admin", "token expiry"
    return "event", "fallback"


def _to24(h: str, m: str, ap: str) -> str:
    hh = int(h) % 12 + (12 if ap.upper() == "PM" else 0)
    return f"{hh:02d}:{int(m):02d}"


def parse_time(raw: str) -> tuple[str | None, str | None, bool]:
    """(start, end, understood). '—' or empty is understood as no time."""
    raw = (raw or "").strip()
    if raw in ("", "—", "-"):
        return None, None, True
    m = TIME_RE.match(raw)
    if not m:
        return None, None, False
    start = _to24(m.group(1), m.group(2), m.group(3))
    end = _to24(m.group(4), m.group(5), m.group(6)) if m.group(4) else None
    if not ledger.valid_time(start) or (end and (not ledger.valid_time(end) or end <= start)):
        return None, None, False
    return start, end, True


def _clean(v: str) -> str | None:
    v = (v or "").strip()
    return None if v in ("", "—", "-") else v


def module_of(title: str, modules: list[str]) -> str | None:
    for m in modules:
        if re.search(rf"\b{re.escape(m)}\b", title):
            return m
    return None


def read_rows(vault: Path) -> list[dict]:
    rows = []
    for rel in SOURCES:
        path = vault / rel
        if not path.exists():
            continue
        tables = ledger.md_tables(path.read_text(encoding="utf-8"))
        if not tables:
            continue
        for r in tables[0]["rows"]:
            rows.append({"page": rel, **r})
    return rows


def _matching_class(items: dict, date: str, module: str | None, title: str) -> str | None:
    if not module:
        return None
    cands = [it for it in items.values() if it.get("kind") == "class" and it.get("date") == date
             and it.get("module") == module and it.get("status") == "active"]
    low = title.lower()
    typed = [it for it in cands if any(t in low and t in it["title"].lower() for t in SESSION_TYPES)]
    if len(typed) == 1:
        return typed[0]["id"]
    if len(cands) == 1:
        return cands[0]["id"]
    return None


def row_specs(rows: list[dict], items: dict, modules: list[str], lg) -> tuple[list[dict], dict]:
    """Operation specs for the table rows, plus the migration report."""
    specs = []
    report = {"rows": len(rows), "kinds": {}, "fallback": [], "exam_or_assessment": [],
              "cancelled_as_class_status": [], "time_not_understood": [], "skipped": []}
    for r in rows:
        title = (r.get("Event") or "").strip()
        date = (r.get("Date") or "").strip()
        if not title or not ledger.valid_date(date):
            report["skipped"].append(f"{r['page']}: {date} {title}")
            continue
        src = {"type": "migration", "ref": r["page"]}
        kind, rule = classify(title)
        module = module_of(title, modules)
        label = f"{date} {title}"
        if kind == "cancelled":
            cid = _matching_class(items, date, module, title)
            if cid:
                specs.append({"actor": "migration", "type": "set_status", "item_id": cid,
                              "fields": {"status": "cancelled"}, "source": src,
                              "note": title})
                report["cancelled_as_class_status"].append(label)
                report["kinds"]["class status cancelled"] = report["kinds"].get("class status cancelled", 0) + 1
                continue
            kind, status = "event", "cancelled"
            key = "event (cancelled)"
        else:
            status = "active"
            key = kind
        report["kinds"][key] = report["kinds"].get(key, 0) + 1
        if rule == "fallback":
            report["fallback"].append(label)
        if kind in ("exam", "assessment"):
            report["exam_or_assessment"].append(f"{kind}: {label}")
        start, end, ok = parse_time(r.get("Time", ""))
        facts = []
        full = ledger.full_source(src)
        notes = _clean(r.get("Notes", ""))
        if notes:
            facts.append(lg._fact(notes, full))
        if not ok:
            report["time_not_understood"].append(f"{label} ({r.get('Time')})")
            facts.append(lg._fact(f"Time as listed: {r.get('Time').strip()}", full))
        fields = {"kind": kind, "module": module, "title": ledger.clean_text(title),
                  "date": date, "start": start, "end": end,
                  "venue": _clean(r.get("Location", "")),
                  "obligation": "required" if module else "optional",
                  "status": status, "unknowns": [], "facts": facts}
        specs.append({"actor": "migration", "type": "create", "item_id": lg.new_id(),
                      "fields": fields, "source": src, "note": ""})
    return specs, report


def finals_specs(vault: Path, items: dict, lg) -> tuple[list[dict], list[str]]:
    path = vault / SEMESTER
    if not path.exists():
        return [], [f"{SEMESTER} not found"]
    tables = ledger.md_tables(path.read_text(encoding="utf-8"))
    specs, notes = [], []
    for r in (tables[0]["rows"] if tables else []):
        module = (r.get("Module") or "").strip()
        what = (r.get("Assessment") or "").strip()
        date = (r.get("Date") or "").strip()
        if module not in FINALS_FOR or "final" not in what.lower() or not ledger.valid_date(date):
            continue
        match = [it for it in items.values() if it.get("kind") == "exam"
                 and it.get("module") == module and it.get("date") == date]
        if match:
            notes.append(f"{module} {what} {date}: matches migrated row \"{match[0]['title']}\"")
            continue
        specs.append({"actor": "migration", "type": "create", "item_id": lg.new_id(),
                      "fields": {"kind": "exam", "module": module, "title": f"{module} {what}",
                                 "date": date, "start": None, "end": None, "venue": None,
                                 "obligation": "required", "status": "active",
                                 "unknowns": ["start", "venue"], "facts": []},
                      "source": {"type": "migration", "ref": SEMESTER}, "note": ""})
        notes.append(f"{module} {what} {date}: created from {SEMESTER}")
    return specs, notes


def migrate(vault: Path, lg=None) -> dict:
    vault = Path(vault)
    lg = lg or ledger.Ledger(vault)
    with lg.lock():
        text = lg.read_text()
        if text.strip():
            raise ledger.LedgerError("Ledger/ops.jsonl already has operations; migration runs once")
        # 1. copies
        pre = lg.dir / "pre-migration"
        pre.mkdir(parents=True, exist_ok=True)
        for rel in SOURCES:
            if (vault / rel).exists():
                shutil.copy2(vault / rel, pre / Path(rel).name)
        modules = ledger.semester_modules(vault)
        # 2-3. rows
        rows = read_rows(vault)
        items = ledger.replay(ledger.verify_chain(text)[0])
        specs, report = row_specs(rows, items, modules, lg)
        text, _ = lg.append(text, specs)
        # 4. finals
        items = ledger.replay(ledger.verify_chain(text)[0])
        fspecs, report["finals"] = finals_specs(vault, items, lg)
        text, _ = lg.append(text, fspecs)
        # 5. expand-timetable
        items = ledger.replay(ledger.verify_chain(text)[0])
        tspecs, warnings = ledger.expand_timetable_specs(vault, items)
        text, _ = lg.append(text, tspecs)
        report["timetable"] = {
            "classes_created": sum(1 for s in tspecs if s["type"] == "create"),
            "cancelled_for_holiday": sum(1 for s in tspecs if s["fields"].get("status") == "cancelled"),
            "warnings": warnings,
        }
        # 6. rebuild
        ops = lg.commit(text)
        report["operations"] = len(ops)
    return report


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="One-time migration of the schedule tables into the ledger.")
    p.add_argument("--vault-root", type=Path, default=Path(ledger._vault_root()))
    args = p.parse_args(argv)
    try:
        report = migrate(args.vault_root)
    except ledger.LedgerBusy as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except ledger.LedgerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

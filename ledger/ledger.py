"""ledger.py: the ledger library (store, hash chain, replay, validation,
timetable expansion, undo, lock).

Proposal 2026-11-16-ledger-and-briefs §4.1-§4.3, §4.11.

The source of truth is VAULT/Ledger/ops.jsonl: one JSON operation per line,
append-only, each line carrying the SHA-256 of the previous line's exact
text. items.json and the generated Schedule/ pages are rebuilt from it and
are disposable. Nothing here deletes a line; undo appends an inverse.

Standard library only; runs on Python 3.10.
"""
from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import policy

SGT = _dt.timezone(_dt.timedelta(hours=8))

KINDS = ("class", "exam", "assessment", "deadline", "event", "admin", "holiday", "expected")
STATUSES = ("active", "cancelled", "moved", "done", "skipped", "superseded")
OP_TYPES = ("create", "update", "set_status", "add_fact", "retract_fact", "undo")
ACTORS = ("secretary", "owner", "migration", "timetable", "canvas-pattern", "system")
SOURCE_TYPES = ("email", "manual", "timetable", "calendar", "canvas", "notes", "scout", "migration")
FIELD_KEYS = ("title", "date", "start", "end", "venue", "module", "obligation", "unknowns")
CREATE_KEYS = FIELD_KEYS + ("kind", "status")
OBLIGATIONS = ("required", "optional")
UNKNOWN_NAMES = ("date", "start", "end", "venue", "module", "title")

TIMETABLE_PAGE = "Schedule/Weekly Timetable.md"
CALENDAR_PAGE = "Schedule/Academic Calendar.md"
HOLIDAY_HEADING = "## Public holidays and no-class days"

LOCK_WAIT_SECONDS = 30.0
AGENDA_PAST_DAYS = 14
AGENDA_FUTURE_DAYS = 60
QUESTION_DAYS = 14
CANVAS_PAGE = "Sync/Canvas/assignments.md"
DASHBOARD_CONFIG = "Sync/Dashboard/config.md"
LOCK_STALE_SECONDS = 600.0


def _vault_root():
    """Where the Obsidian vault is. OBS_VAULT_ROOT wins; then
    the usual folders. Never raises."""
    for c in (os.environ.get("OBS_VAULT_ROOT"),
              os.path.expanduser("~/vault"),
              os.path.expanduser("~/Documents/vault")):
        if c and os.path.isdir(c):
            return os.path.abspath(c)
    return os.path.expanduser("~/vault")


class LedgerError(Exception):
    """A state the tool refuses to work on (broken chain, bad op)."""


class LedgerBusy(LedgerError):
    """Another writer holds Ledger/.lock."""


# --------------------------------------------------------------------------
# Files: atomic write and the lock
# --------------------------------------------------------------------------

def atomic_write(path: Path, text: str) -> None:
    """Write via a temp file in the same folder plus rename (no delete)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".tmp-{path.name}-{os.getpid()}")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _lock_age(path: Path, now: float) -> float | None:
    try:
        parts = path.read_text(encoding="utf-8").split()
        return now - float(parts[1])
    except (OSError, IndexError, ValueError):
        pass
    try:
        return now - path.stat().st_mtime
    except OSError:
        return None


def _lock_content(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _overwrite_lock(path: Path, text: str) -> None:
    """Replace the lock file's content via temp file plus os.replace (no delete)."""
    tmp = path.with_name(f".tmp-{path.name}-{os.getpid()}")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _release_lock(path: Path) -> None:
    """Delete the lock; where deletion is not permitted (Cowork's sandbox),
    overwrite it with the single line 'free'."""
    try:
        os.remove(str(path))
    except FileNotFoundError:
        pass
    except PermissionError:
        _overwrite_lock(path, "free\n")


@contextmanager
def locked(ledger_dir: Path, wait: float = LOCK_WAIT_SECONDS,
           stale: float = LOCK_STALE_SECONDS, warn=None):
    """Hold Ledger/.lock for the duration. A lock whose content is 'free' is
    unlocked and is claimed by os.replace; a lock older than `stale` seconds
    is broken with a warning; otherwise wait up to `wait` seconds, then raise
    LedgerBusy('ledger is busy'). Never depends on being allowed to delete
    (proposal §4.11 "Lock", amended 4 Dec 2026)."""
    if warn is None:
        def warn(msg):
            print(msg, file=sys.stderr)
    ledger_dir = Path(ledger_dir)
    ledger_dir.mkdir(parents=True, exist_ok=True)
    path = ledger_dir / ".lock"
    deadline = time.time() + wait
    me = str(os.getpid())
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            content = _lock_content(path)
            if content == "free":
                _overwrite_lock(path, f"{me} {time.time():.0f}\n")
                held = (_lock_content(path) or "").split()
                if held and held[0] == me:
                    break
            elif content is not None:
                age = _lock_age(path, time.time())
                if age is not None and age > stale:
                    warn(f"warning: breaking stale ledger lock ({int(age)} s old)")
                    _release_lock(path)
                    continue
            else:
                continue  # vanished between open and read: try again
            if time.time() >= deadline:
                raise LedgerBusy("ledger is busy")
            time.sleep(0.1)
            continue
        try:
            os.write(fd, f"{me} {time.time():.0f}\n".encode("ascii"))
        finally:
            os.close(fd)
        break
    try:
        yield
    finally:
        _release_lock(path)


# --------------------------------------------------------------------------
# The operation log and its hash chain
# --------------------------------------------------------------------------

def line_hash(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def verify_chain(text: str) -> tuple[list[dict], list[str]]:
    """Parse ops.jsonl text and verify the hash chain. Returns (ops, errors).
    A file whose last line has no newline is reported as truncated."""
    errors: list[str] = []
    ops: list[dict] = []
    if not text:
        return ops, errors
    if not text.endswith("\n"):
        errors.append("ops.jsonl: last line has no newline (file truncated or partly written)")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    prev = ""
    seen = set()
    for n, line in enumerate(lines, 1):
        try:
            op = json.loads(line)
        except ValueError:
            errors.append(f"ops.jsonl line {n}: not valid JSON")
            prev = line_hash(line)
            continue
        if not isinstance(op, dict):
            errors.append(f"ops.jsonl line {n}: not an object")
            prev = line_hash(line)
            continue
        if op.get("prev") != prev:
            errors.append(f"ops.jsonl line {n}: hash chain broken (prev does not match line {n - 1})")
        oid = op.get("op_id")
        if not (isinstance(oid, str) and re.fullmatch(r"[0-9a-f]{12}", oid)):
            errors.append(f"ops.jsonl line {n}: bad op_id")
        elif oid in seen:
            errors.append(f"ops.jsonl line {n}: duplicate op_id {oid}")
        seen.add(oid)
        if op.get("type") not in OP_TYPES:
            errors.append(f"ops.jsonl line {n}: unknown type {op.get('type')!r}")
        ops.append(op)
        prev = line_hash(line)
    return ops, errors


def head_of(text: str) -> str:
    lines = [l for l in text.split("\n") if l != ""]
    return line_hash(lines[-1]) if lines else ""


# --------------------------------------------------------------------------
# Replay
# --------------------------------------------------------------------------

def _new_item(op: dict) -> dict:
    f = op.get("fields") or {}
    return {
        "id": op["item_id"],
        "kind": f.get("kind"),
        "module": f.get("module"),
        "title": f.get("title"),
        "date": f.get("date"),
        "start": f.get("start"),
        "end": f.get("end"),
        "venue": f.get("venue"),
        "obligation": f.get("obligation") or "optional",
        "status": f.get("status") or "active",
        "moved_to": f.get("moved_to"),
        "facts": copy.deepcopy(f.get("facts") or []),
        "unknowns": list(f.get("unknowns") or []),
        "source": copy.deepcopy(op.get("source")),
        "created": op["ts"],
        "updated": op["ts"],
    }


def apply_op(items: dict, op: dict) -> None:
    """Apply one operation to the items dict in place. Raises LedgerError
    on an operation that does not fit the current state."""
    t = op.get("type")
    iid = op.get("item_id")
    f = op.get("fields") or {}
    if t == "create":
        if iid in items:
            raise LedgerError(f"op {op.get('op_id')}: create of existing item {iid}")
        items[iid] = _new_item(op)
        return
    if t == "undo":
        if f.get("remove"):
            items.pop(iid, None)
        elif iid not in items:
            items[iid] = copy.deepcopy(f.get("restore") or {})
        else:
            items[iid].update(copy.deepcopy(f.get("restore") or {}))
        return
    if iid not in items:
        raise LedgerError(f"op {op.get('op_id')}: item {iid} does not exist")
    it = items[iid]
    if t == "update":
        for k, v in f.items():
            it[k] = copy.deepcopy(v)
    elif t == "set_status":
        it["status"] = f.get("status")
        it["moved_to"] = f.get("moved_to") if f.get("status") == "moved" else None
    elif t == "add_fact":
        it["facts"] = it["facts"] + [copy.deepcopy(f["fact"])]
    elif t == "retract_fact":
        facts = copy.deepcopy(it["facts"])
        for fact in facts:
            if fact.get("fact_id") == f.get("fact_id"):
                fact["retracted"] = op["ts"]
        it["facts"] = facts
    else:
        raise LedgerError(f"op {op.get('op_id')}: unknown type {t!r}")
    it["updated"] = op["ts"]


def replay(ops: list[dict], on_op=None) -> dict:
    """Rebuild the items dict from operations. on_op(op, before, after) is
    called for each operation with deep copies of the item."""
    items: dict = {}
    for op in ops:
        iid = op.get("item_id")
        before = copy.deepcopy(items.get(iid)) if on_op else None
        apply_op(items, op)
        if on_op:
            on_op(op, before, copy.deepcopy(items.get(iid)))
    return items


def items_document(items: dict, ops_text: str, op_count: int) -> dict:
    return {
        "schema_version": 1,
        "head": head_of(ops_text),
        "op_count": op_count,
        "items": {k: items[k] for k in sorted(items)},
    }


def dump_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def effective_undone(ops: list[dict]) -> dict:
    """op_id -> id of the undo op that currently cancels it."""
    by_id = {o["op_id"]: o for o in ops}
    undone: dict = {}
    for op in ops:
        if op.get("type") != "undo":
            continue
        target = (op.get("fields") or {}).get("undoes")
        undone[target] = op["op_id"]
        t_op = by_id.get(target)
        if t_op and t_op.get("type") == "undo":
            undone.pop((t_op.get("fields") or {}).get("undoes"), None)
    return undone


def build_undo(ops: list[dict], target_op_id: str) -> dict:
    """The inverse of one operation: restores exactly the keys it changed."""
    idx = next((i for i, o in enumerate(ops) if o["op_id"] == target_op_id), None)
    if idx is None:
        raise LedgerError(f"no operation {target_op_id}")
    if target_op_id in effective_undone(ops):
        raise LedgerError(f"operation {target_op_id} is already undone")
    target = ops[idx]
    iid = target["item_id"]
    before = replay(ops[:idx]).get(iid)
    after = replay(ops[:idx + 1]).get(iid)
    if before is None:
        fields = {"undoes": target_op_id, "remove": True, "restore": None}
    elif after is None:
        fields = {"undoes": target_op_id, "remove": False, "restore": before}
    else:
        keys = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        fields = {"undoes": target_op_id, "remove": False,
                  "restore": {k: before.get(k) for k in keys}}
    return {"type": "undo", "item_id": iid, "fields": fields}


# --------------------------------------------------------------------------
# Small value helpers
# --------------------------------------------------------------------------

def valid_date(s) -> bool:
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return False
    try:
        _dt.date.fromisoformat(s)
        return True
    except ValueError:
        return False


def valid_time(s) -> bool:
    if not isinstance(s, str) or not re.fullmatch(r"\d{2}:\d{2}", s):
        return False
    h, m = int(s[:2]), int(s[3:])
    return 0 <= h <= 23 and 0 <= m <= 59


def clean_text(s: str) -> str:
    """Replace | with / and newlines with spaces; strip."""
    return re.sub(r"[\r\n]+", " ", str(s)).replace("|", "/").strip()


def class_id(date: str, module: str, session_type: str, start: str) -> str:
    key = f"class|{date}|{module}|{session_type}|{start}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def default_obligation(module, modules) -> str:
    return "required" if module and module in modules else "optional"


# --------------------------------------------------------------------------
# Markdown tables (own copy; imports nothing from other tools)
# --------------------------------------------------------------------------

def _split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)]


def _is_sep(cells) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c)


def md_tables(text: str) -> list[dict]:
    """Every pipe table in text: [{'heading': last '#' line above, 'rows': [dict]}]."""
    out = []
    lines = text.splitlines()
    heading = ""
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("#"):
            heading = s
        if s.startswith("|") and i + 1 < len(lines) and _is_sep(_split_row(lines[i + 1])):
            header = _split_row(lines[i])
            rows = []
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                cells = _split_row(lines[j])
                cells += [""] * (len(header) - len(cells))
                rows.append(dict(zip(header, cells)))
                j += 1
            out.append({"heading": heading, "rows": rows})
            i = j
            continue
        i += 1
    return out


# --------------------------------------------------------------------------
# Timetable and calendar
# --------------------------------------------------------------------------

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _hhmm(s: str) -> str | None:
    s = s.strip()
    if re.fullmatch(r"\d{4}", s):
        t = f"{s[:2]}:{s[2:]}"
    elif re.fullmatch(r"\d{1,2}:\d{2}", s):
        t = s.zfill(5)
    else:
        return None
    return t if valid_time(t) else None


def read_timetable(vault: Path) -> tuple[list[dict], list[str]]:
    warnings = []
    path = Path(vault) / TIMETABLE_PAGE
    tables = md_tables(path.read_text(encoding="utf-8")) if path.exists() else []
    if not tables:
        return [], [f"no table in {TIMETABLE_PAGE}"]
    rows = []
    for r in tables[0]["rows"]:
        day = (r.get("Day") or "").strip().lower()
        module = (r.get("Module") or "").strip()
        stype = (r.get("Type") or "").strip()
        times = (r.get("Time") or "").split("-")
        start = _hhmm(times[0]) if times else None
        end = _hhmm(times[1]) if len(times) > 1 else None
        if day not in _WEEKDAYS or not module or not stype or not start:
            warnings.append(f"timetable row skipped: {r!r}")
            continue
        venue = (r.get("Venue") or "").strip()
        if venue.upper() in ("", "TBD", "—", "-", "N/A"):
            venue = None
        rows.append({"weekday": _WEEKDAYS.index(day), "module": module, "type": stype,
                     "start": start, "end": end, "venue": venue,
                     "weeks": (r.get("Weeks Active") or "").strip()})
    return rows, warnings


def semester_modules(vault: Path) -> list[str]:
    rows, _ = read_timetable(vault)
    seen = []
    for r in rows:
        if r["module"] not in seen:
            seen.append(r["module"])
    return seen


def read_calendar(vault: Path) -> tuple[list[dict], dict, list[str]]:
    """(weeks, holidays {date: name}, warnings) from the Academic Calendar."""
    warnings = []
    path = Path(vault) / CALENDAR_PAGE
    tables = md_tables(path.read_text(encoding="utf-8")) if path.exists() else []
    if not tables:
        return [], {}, [f"no table in {CALENDAR_PAGE}"]
    weeks = []
    for r in tables[0]["rows"]:
        start, end = (r.get("Start Date") or "").strip(), (r.get("End Date") or "").strip()
        if not (valid_date(start) and valid_date(end)):
            warnings.append(f"calendar row skipped: {r!r}")
            continue
        w = (r.get("Week") or "").strip()
        weeks.append({"week": int(w) if w.isdigit() else None,
                      "period": (r.get("Period") or "").strip(),
                      "start": start, "end": end})
    holidays = {}
    for t in tables[1:]:
        if t["heading"].strip().lower() == HOLIDAY_HEADING.lower():
            for r in t["rows"]:
                d = (r.get("Date") or "").strip()
                if valid_date(d):
                    holidays[d] = (r.get("Name") or "").strip()
                else:
                    warnings.append(f"holiday row skipped: {r!r}")
    return weeks, holidays, warnings


def week_active(rule: str, week: int) -> bool | None:
    r = rule.lower()
    if "all" in r:
        return True
    # "3-13" and "3 to 13" are ranges, both ends included; other numbers stand alone
    weeks = set()
    for a, b in re.findall(r"(\d+)(?:\s*(?:-|\u2013|\u2014|to)\s*(\d+))?", r):
        weeks.update(range(int(a), int(b or a) + 1))
    listed = not weeks or week in weeks
    if "odd" in r:
        return week % 2 == 1 and listed
    if "even" in r:
        return week % 2 == 0 and listed
    return listed if weeks else None


def teaching_dates(weeks: list[dict]):
    """Yield (date, week) for every day of every Instructional week."""
    for w in weeks:
        if w["period"] != "Instructional" or w["week"] is None:
            continue
        d = _dt.date.fromisoformat(w["start"])
        end = _dt.date.fromisoformat(w["end"])
        while d <= end:
            yield d, w["week"]
            d += _dt.timedelta(days=1)


def expand_timetable_specs(vault: Path, items: dict) -> tuple[list[dict], list[str]]:
    """Operation specs that bring class items in line with the timetable
    and calendar. Idempotent: an existing class item is left alone, except
    that an active one on a listed holiday is cancelled."""
    rows, w1 = read_timetable(vault)
    weeks, holidays, w2 = read_calendar(vault)
    warnings = w1 + w2
    specs = []
    for d, week in teaching_dates(weeks):
        ds = d.isoformat()
        for r in rows:
            if r["weekday"] != d.weekday():
                continue
            active = week_active(r["weeks"], week)
            if active is None:
                warnings.append(f"Weeks Active not understood: {r['weeks']!r}")
                continue
            if not active:
                continue
            iid = class_id(ds, r["module"], r["type"], r["start"])
            holiday = holidays.get(ds)
            existing = items.get(iid)
            if existing is None:
                fields = {"kind": "class", "module": r["module"],
                          "title": f"{r['module']} {r['type']}", "date": ds,
                          "start": r["start"], "end": r["end"], "venue": r["venue"],
                          "obligation": "required", "unknowns": [] if r["venue"] else ["venue"],
                          "status": "active", "facts": []}
                if holiday is not None:
                    fields["status"] = "cancelled"
                    specs.append({"actor": "timetable", "type": "create", "item_id": iid,
                                  "fields": fields,
                                  "source": {"type": "calendar", "ref": CALENDAR_PAGE},
                                  "note": f"Holiday: {holiday}"})
                else:
                    specs.append({"actor": "timetable", "type": "create", "item_id": iid,
                                  "fields": fields,
                                  "source": {"type": "timetable", "ref": TIMETABLE_PAGE},
                                  "note": f"Week {week}"})
            elif holiday is not None and existing.get("status") == "active":
                specs.append({"actor": "timetable", "type": "set_status", "item_id": iid,
                              "fields": {"status": "cancelled"},
                              "source": {"type": "calendar", "ref": CALENDAR_PAGE},
                              "note": f"Holiday: {holiday}"})
    return specs, warnings


# --------------------------------------------------------------------------
# Batch validation (§4.11) and preparation
# --------------------------------------------------------------------------

def full_source(src: dict) -> dict:
    """Normalise a source and compute its level (never taken from input)."""
    out = {"type": src.get("type"), "ref": src.get("ref"),
           "from_name": src.get("from_name"), "from_kind": src.get("from_kind"),
           "received": src.get("received")}
    out["level"] = policy.level(out)
    return out


def _check_fields(fields: dict, allowed, merged_for_times: dict) -> str | None:
    for k in fields:
        if k not in allowed:
            return f"field {k!r} is not allowed"
    if "kind" in fields and fields["kind"] not in KINDS:
        return f"kind {fields['kind']!r} is not one of {', '.join(KINDS)}"
    if "status" in fields and fields["status"] not in STATUSES:
        return f"status {fields['status']!r} is not one of {', '.join(STATUSES)}"
    if "title" in fields:
        t = fields["title"]
        if not isinstance(t, str) or not (1 <= len(clean_text(t)) <= 160):
            return "title must be 1-160 characters"
    if "date" in fields and fields["date"] is not None and not valid_date(fields["date"]):
        return f"date {fields['date']!r} is not a real YYYY-MM-DD date"
    for k in ("start", "end"):
        if k in fields and fields[k] is not None and not valid_time(fields[k]):
            return f"{k} {fields[k]!r} is not HH:MM"
    s, e = merged_for_times.get("start"), merged_for_times.get("end")
    if s and e and valid_time(s) and valid_time(e) and e <= s:
        return "end must be after start"
    if "obligation" in fields and fields["obligation"] not in OBLIGATIONS:
        return f"obligation {fields['obligation']!r} is not required or optional"
    if "unknowns" in fields:
        u = fields["unknowns"]
        if not isinstance(u, list) or any(x not in UNKNOWN_NAMES for x in u):
            return f"unknowns must be a list drawn from {', '.join(UNKNOWN_NAMES)}"
    for k in ("venue", "module"):
        if k in fields and fields[k] is not None and not isinstance(fields[k], str):
            return f"{k} must be text or null"
    return None


def _clean_fields(fields: dict) -> dict:
    out = dict(fields)
    for k in ("title", "venue", "module"):
        if isinstance(out.get(k), str):
            out[k] = clean_text(out[k]) or None
    return out


def validate_operation(raw: dict, items: dict) -> str | None:
    """Reason the operation is invalid, or None."""
    if not isinstance(raw, dict):
        return "operation is not an object"
    t = raw.get("type")
    if t not in OP_TYPES:
        return f"type {t!r} is not one of {', '.join(OP_TYPES)}"
    if t == "undo":
        return "undo is not accepted in a batch; use ledger_cli.py undo"
    src = raw.get("source")
    if not isinstance(src, dict) or not src.get("type"):
        return "source.type is missing"
    if src.get("type") not in SOURCE_TYPES:
        return f"source.type {src.get('type')!r} is not one of {', '.join(SOURCE_TYPES)}"
    if t == "create":
        item = raw.get("item")
        if not isinstance(item, dict):
            return "create needs an item"
        if not item.get("kind"):
            return "item.kind is missing"
        if "title" not in item:
            return "item.title is missing"
        reason = _check_fields(item, CREATE_KEYS, item)
        if reason:
            return reason
        facts = raw.get("facts") or []
        if not isinstance(facts, list) or any(not isinstance(x, str) or not x.strip() for x in facts):
            return "facts must be a list of non-empty strings"
        return None
    iid = raw.get("item_id")
    if iid not in items:
        return f"item_id {iid!r} does not exist"
    item = items[iid]
    if t == "update":
        fields = raw.get("fields")
        if not isinstance(fields, dict) or not fields:
            return "update needs fields"
        merged = {"start": item.get("start"), "end": item.get("end")}
        merged.update({k: v for k, v in fields.items() if k in ("start", "end")})
        return _check_fields(fields, FIELD_KEYS, merged)
    if t == "set_status":
        status = raw.get("status")
        if status not in STATUSES:
            return f"status {status!r} is not one of {', '.join(STATUSES)}"
        if status == "moved" and raw.get("moved_to") is not None and raw.get("moved_to") not in items:
            return f"moved_to {raw.get('moved_to')!r} does not exist"
        if (status == "cancelled" and item.get("kind") == "class"
                and policy.level(src) == 2):
            names = raw.get("names")
            if not (isinstance(names, dict) and names.get("module")
                    and names.get("session_type") and names.get("date")):
                return "names (module, session_type, date) is required to cancel a class at level 2"
        return None
    if t == "add_fact":
        text = raw.get("text")
        if not isinstance(text, str) or not clean_text(text):
            return "add_fact needs text"
        return None
    if t == "retract_fact":
        fid = raw.get("fact_id")
        if not any(f.get("fact_id") == fid for f in item.get("facts") or []):
            return f"fact_id {fid!r} does not exist on item {iid}"
        return None
    return f"type {t!r} cannot be applied"


class Ledger:
    """One vault's ledger. `now` returns an aware datetime; `rand_hex(n)`
    returns n hex characters; `today` is the date pages are cut against."""

    def __init__(self, vault, now=None, rand_hex=None, today=None, warn=None):
        self.vault = Path(vault)
        self.dir = self.vault / "Ledger"
        self.ops_path = self.dir / "ops.jsonl"
        self.items_path = self.dir / "items.json"
        self.agenda_path = self.dir / "agenda.json"
        self.held_path = self.dir / "held.json"
        self.orders_path = self.dir / "orders.md"
        self.acks_path = self.dir / "acks.json"
        self._now = now or (lambda: _dt.datetime.now(SGT))
        self._rand = rand_hex or (lambda n: os.urandom((n + 1) // 2).hex()[:n])
        self._today = today
        self.warn = warn

    # -- clock and ids
    def now_iso(self) -> str:
        return self._now().astimezone(SGT).isoformat(timespec="seconds")

    def today(self) -> _dt.date:
        return self._today or self._now().astimezone(SGT).date()

    def new_id(self) -> str:
        return self._rand(12)

    # -- reading
    def read_text(self) -> str:
        if not self.ops_path.exists():
            return ""
        with open(self.ops_path, "r", encoding="utf-8", newline="") as fh:
            return fh.read()

    def load(self) -> tuple[str, list[dict]]:
        """Read and verify. Raises LedgerError if the chain is broken."""
        text = self.read_text()
        ops, errors = verify_chain(text)
        if errors:
            raise LedgerError("; ".join(errors))
        return text, ops

    def items(self) -> dict:
        _, ops = self.load()
        return replay(ops)

    # -- writing (callers hold the lock)
    def lock(self, wait=None):
        return locked(self.dir, wait=LOCK_WAIT_SECONDS if wait is None else wait,
                      stale=LOCK_STALE_SECONDS, warn=self.warn)

    def append(self, text: str, specs: list[dict]) -> tuple[str, list[dict]]:
        """Append operation specs to the log text (in memory). Returns the
        new text and the new ops. Each spec is checked against a replay."""
        lines = [l for l in text.split("\n") if l != ""]
        prev = line_hash(lines[-1]) if lines else ""
        ops, _ = verify_chain(text)
        items = replay(ops)
        new_ops = []
        out = text
        for spec in specs:
            op = {
                "op_id": self.new_id(),
                "ts": self.now_iso(),
                "prev": prev,
                "actor": spec["actor"],
                "type": spec["type"],
                "item_id": spec["item_id"],
                "fields": spec.get("fields") or {},
                "source": full_source(spec.get("source") or {}),
                "note": spec.get("note") or "",
            }
            if op["actor"] not in ACTORS:
                raise LedgerError(f"unknown actor {op['actor']!r}")
            apply_op(items, op)  # raises if it does not fit
            line = json.dumps(op, ensure_ascii=False, separators=(",", ":"))
            out += line + "\n"
            prev = line_hash(line)
            new_ops.append(op)
        return out, new_ops

    def commit(self, text: str) -> list[dict]:
        """Write ops.jsonl and every derived file. Returns all ops."""
        ops, errors = verify_chain(text)
        if errors:
            raise LedgerError("; ".join(errors))
        atomic_write(self.ops_path, text)
        self.write_outputs(text, ops)
        return ops

    def write_outputs(self, text: str, ops: list[dict]) -> None:
        import views
        items = replay(ops)
        atomic_write(self.items_path, dump_json(items_document(items, text, len(ops))))
        for rel, page in views.render_all(items, ops, self.today()).items():
            atomic_write(self.vault / rel, page)
        today = self.today()
        agenda = build_agenda(self.vault, items, ops, today - _dt.timedelta(days=AGENDA_PAST_DAYS),
                              today + _dt.timedelta(days=AGENDA_FUTURE_DAYS))
        atomic_write(self.agenda_path, dump_json(agenda))

    # -- check
    def check(self) -> list[str]:
        text = self.read_text()
        ops, errors = verify_chain(text)
        if errors:
            return errors
        try:
            items = replay(ops)
        except LedgerError as exc:
            return [f"replay failed: {exc}"]
        expected = items_document(items, text, len(ops))
        if not self.items_path.exists():
            return ["items.json is missing"]
        try:
            actual = json.loads(self.items_path.read_text(encoding="utf-8"))
        except ValueError:
            return ["items.json is not valid JSON"]
        problems = []
        if actual.get("head") != expected["head"] or actual.get("op_count") != expected["op_count"]:
            problems.append(f"items.json was built from {actual.get('op_count')} operations "
                            f"but ops.jsonl has {expected['op_count']} (log truncated or items.json stale)")
        a_items, e_items = actual.get("items") or {}, expected["items"]
        for iid in sorted(set(a_items) | set(e_items)):
            if a_items.get(iid) != e_items.get(iid):
                problems.append(f"item {iid} differs between items.json and ops.jsonl")
        return problems

    # -- batch apply (§4.2, §4.5, §4.11)
    def build_spec(self, raw: dict, items: dict, actor: str, modules: list[str]):
        """A validated batch operation as an operation spec. (spec, None) or (None, reason)."""
        src = full_source(raw["source"])
        t = raw["type"]
        if t == "create":
            f = _clean_fields(raw["item"])
            f.setdefault("module", None)
            f.setdefault("status", "active")
            f.setdefault("unknowns", [])
            for k in ("date", "start", "end", "venue"):
                f.setdefault(k, None)
            if not f.get("obligation"):
                f["obligation"] = default_obligation(f.get("module"), modules)
            f["facts"] = [self._fact(x, src) for x in raw.get("facts") or []]
            if f["kind"] == "class":
                stype = (f["title"][len(f["module"] or ""):].strip() or f["title"])
                iid = class_id(f["date"] or "", f["module"] or "", stype, f["start"] or "")
                if iid in items:
                    return None, f"class item {iid} already exists"
            else:
                iid = self.new_id()
            spec = {"type": "create", "item_id": iid, "fields": f}
        elif t == "update":
            fields = _clean_fields(raw["fields"])
            item = items[raw["item_id"]]
            if "unknowns" not in fields:
                filled = {k for k, v in fields.items() if v not in (None, "")}
                left = [u for u in item.get("unknowns") or [] if u not in filled]
                if left != (item.get("unknowns") or []):
                    fields["unknowns"] = left
            spec = {"type": "update", "item_id": raw["item_id"], "fields": fields}
        elif t == "set_status":
            fields = {"status": raw["status"]}
            if raw["status"] == "moved":
                fields["moved_to"] = raw.get("moved_to")
            if raw.get("names"):
                fields["names"] = raw["names"]
            spec = {"type": "set_status", "item_id": raw["item_id"], "fields": fields,
                    "note": clean_text(raw.get("reason") or "")}
        elif t == "add_fact":
            spec = {"type": "add_fact", "item_id": raw["item_id"],
                    "fields": {"fact": self._fact(raw["text"], src)}}
        else:
            spec = {"type": "retract_fact", "item_id": raw["item_id"],
                    "fields": {"fact_id": raw["fact_id"]}}
        spec["actor"] = actor
        spec["source"] = src
        spec.setdefault("note", clean_text(raw.get("note") or ""))
        return spec, None

    def prepare(self, batch: dict, items: dict, actor: str, ops: list | None = None,
                held: list | None = None, orders: list | None = None):
        """Validate, build and route a batch. Returns (apply_specs, questions, rejected)."""
        modules = semester_modules(self.vault)
        pairs, rejected = [], []
        for raw in batch.get("operations") or []:
            reason = validate_operation(raw, items)
            if reason is None:
                spec, reason = self.build_spec(raw, items, actor, modules)
            if reason:
                rejected.append({"reason": reason, "operation": raw})
                continue
            pairs.append((spec, raw))
        specs, questions, more = self.route(pairs, items, ops or [], held or [], orders or [])
        return specs, questions, rejected + more

    def route(self, pairs, items: dict, ops: list, held: list, orders: list):
        """Run (spec, raw) pairs through policy.decide. Returns (apply, questions, rejected)."""
        _, holidays, _ = read_calendar(self.vault)
        ctx_all = item_context(ops)
        apply_specs, questions, rejected = [], [], []
        asked = {q.get("signature"): q for q in held}
        for spec, raw in pairs:
            item = items.get(spec["item_id"]) if spec["type"] != "create" else None
            ctx = dict(ctx_all.get(spec["item_id"], {}), holidays=holidays)
            if item is not None:
                ctx.setdefault("item_source", item.get("source"))
            decision, info = policy.decide(spec, item, orders, ctx)
            op = info["op"]
            if info.get("order"):
                op["note"] = (op.get("note") + "; " if op.get("note") else "") + \
                    f"standing order from {info['order'].get('from')}"
            if decision == policy.APPLY:
                apply_specs.append(op)
                continue
            if decision == policy.REJECT:
                rejected.append({"reason": info["reason"], "operation": raw})
                continue
            sig = signature(op)
            prior = asked.get(sig)
            if prior is not None and not prior.get("answered"):
                rejected.append({"reason": f"already asked as {prior['id']}, waiting for an answer",
                                 "operation": raw})
                continue
            if prior is not None and prior.get("answered") == "no":
                rejected.append({"reason": f"declined earlier ({prior['id']})", "operation": raw})
                continue
            q = self.make_question(op, item, info)
            asked[sig] = q
            questions.append(q)
        return apply_specs, questions, rejected

    def make_question(self, op: dict, item: dict | None, info: dict) -> dict:
        asked = self.now_iso()
        f = op.get("fields") or {}
        date = f.get("date") if op["type"] == "create" else (item or {}).get("date")
        if date and valid_date(date):
            expires = date
        else:
            expires = (self._now().astimezone(SGT).date() + _dt.timedelta(days=QUESTION_DAYS)).isoformat()
        return {"id": "q" + self._rand(7), "asked": asked, "text": question_text(op, item),
                "options": ["yes", "no"], "op": op, "expires": expires,
                "order_template": info.get("template"), "reason": info.get("reason"),
                "signature": signature(op)}

    def _fact(self, text: str, src: dict) -> dict:
        return {"fact_id": self.new_id(), "text": clean_text(text), "source": src,
                "added": self.now_iso(), "retracted": None}


def summarize(op: dict, items: dict) -> str:
    it = items.get(op["item_id"]) or {}
    title = it.get("title") or (op.get("fields") or {}).get("title") or op["item_id"]
    t = op["type"]
    f = op.get("fields") or {}
    if t == "create":
        return f"created {f.get('kind')} {title} ({f.get('date') or 'no date'})"
    if t == "update":
        return f"updated {title}: " + ", ".join(f"{k}={v}" for k, v in f.items())
    if t == "set_status":
        return f"{title}: status {f.get('status')}"
    if t == "add_fact":
        return f"fact added to {title}"
    if t == "retract_fact":
        return f"fact retracted from {title}"
    if t == "undo":
        return f"undid {f.get('undoes')} on {title}"
    return t


# --------------------------------------------------------------------------
# Held questions, standing orders, acknowledgements (§4.5, §4.11)
# --------------------------------------------------------------------------

def signature(op: dict) -> str:
    """What makes two proposals the same question."""
    f = op.get("fields") or {}
    if op.get("type") == "create" and f.get("kind") == "expected":
        p = f.get("pattern") or {}
        return json.dumps(["pattern", p.get("module"), p.get("prefix")])
    if op.get("type") == "create":
        return json.dumps(["create", f.get("kind"), f.get("module"), f.get("title"), f.get("date"),
                           f.get("start")], ensure_ascii=False)
    if op.get("type") == "add_fact":
        return json.dumps(["add_fact", op.get("item_id"), (f.get("fact") or {}).get("text")], ensure_ascii=False)
    body = {k: v for k, v in f.items() if k not in ("names",)}
    return json.dumps([op.get("type"), op.get("item_id"), body], ensure_ascii=False, sort_keys=True)


def _short_date(ds: str | None) -> str:
    if not ds or not valid_date(ds):
        return "an unknown date"
    d = _dt.date.fromisoformat(ds)
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def question_text(op: dict, item: dict | None) -> str:
    """One sentence answerable yes or no."""
    f = op.get("fields") or {}
    src = op.get("source") or {}
    who = src.get("from_name") or src.get("type") or "an unknown source"
    item = item or {}
    title = item.get("title") or f.get("title") or op.get("item_id")
    t = op.get("type")
    if t == "create" and f.get("kind") == "expected":
        p = f.get("pattern") or {}
        stype = (p.get("session_type") or "session").lower()
        return (f"{p.get('module')} has set a {p.get('prefix')} item due {p.get('offset')} minutes after "
                f"{p.get('count')} of its {stype}s. Show the next ones as expected?")
    if t == "create":
        return f"Add the {f.get('kind')} \"{title}\" on {_short_date(f.get('date'))}, as {who} says?"
    if t == "update":
        parts = [f"{k} from {item.get(k) or 'none'} to {v or 'none'}" for k, v in f.items() if k != "unknowns"]
        return f"Change {title} ({_short_date(item.get('date'))}) {' and '.join(parts)}, as {who} says?"
    if t == "set_status":
        return f"Mark {title} on {_short_date(item.get('date'))} as {f.get('status')}, as {who} says?"
    if t == "add_fact":
        return f"Add the detail \"{(f.get('fact') or {}).get('text')}\" to {title}, as {who} says?"
    if t == "retract_fact":
        fact = next((x for x in item.get("facts") or [] if x.get("fact_id") == f.get("fact_id")), {})
        return f"Remove the detail \"{fact.get('text')}\" from {title}, as {who} says?"
    return f"Apply this {t} to {title}, as {who} says?"


def item_context(ops: list[dict]) -> dict:
    """Per item: the strongest level that set it (create/update, not undone)
    and when its date or time last changed."""
    undone = effective_undone(ops)
    out: dict = {}
    for op in ops:
        if op["op_id"] in undone or op["type"] not in ("create", "update"):
            continue
        c = out.setdefault(op["item_id"], {})
        lvl = (op.get("source") or {}).get("level") or 5
        c["item_level"] = min(c.get("item_level", 99), lvl)
        if op["type"] == "create" or {"date", "start", "end"} & set(op.get("fields") or {}):
            c["item_changed"] = op["ts"]
    return out


def read_held(path: Path) -> list:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


ORDER_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) \| (\w+) \| (\{.*\}) \| from (\S+)\s*$")
ORDERS_HEAD = ("# Standing orders\n\n"
               "Rules the user has given, one per line: date | kind | parameters | the question that produced it.\n"
               "Written by ledger_cli.py answer --always.\n\n")


def read_orders(path: Path) -> list:
    out = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        m = ORDER_LINE.match(line.strip())
        if not m or m.group(2) not in policy.ORDER_KINDS:
            continue
        try:
            params = json.loads(m.group(3))
        except ValueError:
            continue
        out.append({"date": m.group(1), "kind": m.group(2), "params": params, "from": m.group(4)})
    return out


def order_line(date: str, template: dict, qid: str) -> str:
    return (f"- {date} | {template['kind']} | "
            f"{json.dumps(template.get('params') or {}, ensure_ascii=False, sort_keys=True)} | from {qid}\n")


def read_acks(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# --------------------------------------------------------------------------
# Canvas assignments (own parser; imports nothing from other tools)
# --------------------------------------------------------------------------

def canvas_module(code: str, modules: list[str]) -> str:
    if code in modules:
        return code
    for part in re.split(r"[/\s]+", code):
        if part in modules:
            return part
    return code


def read_canvas(vault: Path, modules: list[str]) -> list[dict]:
    """[{module, title, date, start, submitted}] from assignments.md; due
    times converted from UTC to SGT. Rows without a due date are kept with
    date None."""
    path = Path(vault) / CANVAS_PAGE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for t in md_tables(text):
        h = t["heading"]
        if not h.startswith("## "):
            continue
        code = h[3:].split(" — ")[0].strip()
        module = canvas_module(code, modules)
        for r in t["rows"]:
            title = " ".join((r.get("Assignment") or "").split())
            if not title:
                continue
            due = (r.get("Due") or "").strip()
            date = start = None
            m = re.match(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) UTC$", due)
            if m:
                utc = _dt.datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}:00+00:00")
                sgt = utc.astimezone(SGT)
                date, start = sgt.date().isoformat(), sgt.strftime("%H:%M")
            out.append({"module": module, "title": title, "date": date, "start": start,
                        "submitted": (r.get("Submitted") or "").strip().lower() == "yes"})
    return out


def no_submission_regex(vault: Path):
    try:
        text = (Path(vault) / DASHBOARD_CONFIG).read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"^no_submission_regex:\s*(.+?)\s*$", text, re.M)
    if not m:
        return None
    try:
        return re.compile(m.group(1), re.I)
    except re.error:
        return None


_FILLER = {"due", "deadline", "submission"}


def normalize_title(title: str, module: str | None = None) -> str:
    t = (title or "").lower()
    t = re.sub(r"\b[a-z]{2,4}\d{4}[a-z]?\b", " ", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(w for w in t.split() if w not in _FILLER)


# --------------------------------------------------------------------------
# Agenda (§4.4), clashes and duplicates (§4.5)
# --------------------------------------------------------------------------

def _within_one_day(a: str, b: str) -> bool:
    return abs((_dt.date.fromisoformat(a) - _dt.date.fromisoformat(b)).days) <= 1


def _entry(it: dict, levels: dict) -> dict:
    return {
        "id": it["id"], "kind": it.get("kind"), "module": it.get("module"), "title": it.get("title"),
        "start": it.get("start"), "end": it.get("end"), "venue": it.get("venue"),
        "status": it.get("status"), "obligation": it.get("obligation"),
        "source_level": levels.get(it["id"], {}).get("item_level") or (it.get("source") or {}).get("level"),
        "source_type": (it.get("source") or {}).get("type"),
        "unknowns": list(it.get("unknowns") or []),
        "facts_count": len([f for f in it.get("facts") or [] if not f.get("retracted")]),
    }


def build_agenda(vault: Path, items: dict, ops: list[dict], start: _dt.date, end: _dt.date) -> list:
    """Days from start to end inclusive: {date, period, week, entries}."""
    vault = Path(vault)
    modules = semester_modules(vault)
    weeks, _, _ = read_calendar(vault)
    levels = item_context(ops)
    nosub = no_submission_regex(vault)
    s, e = start.isoformat(), end.isoformat()
    by_date: dict = {}
    ledger_entries = []
    for it in items.values():
        d = it.get("date")
        if d and s <= d <= e:
            en = _entry(it, levels)
            ledger_entries.append((d, it, en))
            by_date.setdefault(d, []).append(en)
    for cv in read_canvas(vault, modules):
        d = cv["date"]
        if not d or not (s <= d <= e):
            continue
        if nosub and nosub.search(cv["title"]):
            continue
        key = normalize_title(cv["title"])
        merged = False
        for ld, it, en in ledger_entries:
            if (it.get("kind") != "class" and it.get("module") == cv["module"]
                    and normalize_title(it.get("title") or "") == key and _within_one_day(ld, d)):
                en["submitted"] = cv["submitted"]
                en["canvas_title"] = cv["title"]
                merged = True
                break
        if merged:
            continue
        cid = hashlib.sha256(f"canvas|{cv['module']}|{cv['title']}".encode("utf-8")).hexdigest()[:12]
        by_date.setdefault(d, []).append({
            "id": cid, "kind": "assessment", "module": cv["module"], "title": cv["title"],
            "start": cv["start"], "end": None, "venue": None, "status": "active",
            "obligation": "required" if cv["module"] in modules else "optional",
            "source_level": 3, "source_type": "canvas", "unknowns": [], "facts_count": 0,
            "submitted": cv["submitted"]})
    days = []
    d = start
    while d <= end:
        ds = d.isoformat()
        wk = next((w for w in weeks if w["start"] <= ds <= w["end"]), None)
        entries = sorted(by_date.get(ds, []),
                         key=lambda x: (x["start"] is None, x["start"] or "", x["title"] or "", x["id"]))
        days.append({"date": ds, "period": wk["period"] if wk else None,
                     "week": wk["week"] if wk else None, "entries": entries})
        d += _dt.timedelta(days=1)
    return days


def _brief(it: dict) -> dict:
    return {"id": it["id"], "title": it.get("title"), "date": it.get("date"),
            "start": it.get("start"), "end": it.get("end")}


def clashes(items: dict, today: _dt.date) -> list:
    """Required, active entries on the same day whose times overlap."""
    t = today.isoformat()
    timed = sorted((it for it in items.values()
                    if it.get("obligation") == "required" and it.get("status") == "active"
                    and it.get("date") and it["date"] >= t and it.get("start") and it.get("end")),
                   key=lambda it: (it["date"], it["start"], it["id"]))
    out = []
    for i, a in enumerate(timed):
        for b in timed[i + 1:]:
            if b["date"] != a["date"]:
                break
            if b["start"] < a["end"] and a["start"] < b["end"]:
                out.append({"date": a["date"], "a": _brief(a), "b": _brief(b)})
    return out


def possible_duplicates(items: dict, today: _dt.date, threshold: float = 0.85) -> list:
    """Pairs with the same module, similar titles and dates within one day."""
    import difflib
    t = today.isoformat()
    cands = sorted((it for it in items.values()
                    if it.get("module") and it.get("date") and it["date"] >= t
                    and it.get("status") == "active"),
                   key=lambda it: (it["date"], it["id"]))
    out = []
    for i, a in enumerate(cands):
        na = normalize_title(a.get("title") or "")
        for b in cands[i + 1:]:
            if not _within_one_day(a["date"], b["date"]):
                break
            if b["module"] != a["module"] or (a.get("kind") == "class" and b.get("kind") == "class"):
                continue
            nb = normalize_title(b.get("title") or "")
            if na == nb or difflib.SequenceMatcher(None, na, nb).ratio() >= threshold:
                out.append({"a": _brief(a), "b": _brief(b)})
    return out

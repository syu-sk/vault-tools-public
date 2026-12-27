"""
Scout v2 verdicts and learning (proposal 2026-11-16-scout-v2 §4.9, Phase 4).

verdicts.jsonl holds one JSON line per verdict:
  {"ts", "id", "verdict", "reason", "note", "via"}
verdict is apply | applied | later | no; reason is required for no. Only
scout_cli.py writes the file (append(), migrate_dismissed()).

Effects, applied on every run and every rejudge from the latest verdict
per posting (status_for):
  apply   -> user_status to_apply
  applied -> user_status applied; a row in Opportunities/Applications.md
             (append_application, once per posting); off the tables
  later   -> user_status later, snoozed for 14 days; once the snooze has
             ended the posting is new again
  no      -> user_status dismissed; off the tables

learned.json (compute_learned) is rebuilt from the latest verdict per
posting: {"features": {"<type>:<value>": {"yes", "no", "adjustment"}}}.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone

import emit
import judge as judge_mod
import util

VERDICTS = ("apply", "applied", "later", "no")
REASONS = ("domain", "role_type", "company", "location", "pay", "timing", "ineligible", "low_quality", "other")
VIAS = ("cli", "migration")
LATER_DAYS = 14
NOTE_MAX = 500
# reason -> the feature types a "no" with that reason counts against
REASON_FEATURES = {"domain": ("domain",), "role_type": ("kind",), "company": ("company",),
                   "low_quality": ("poster", "source")}
# Accuracy test fix (22 Dec 2026): only these feature types are learned.
# Kind, poster and source are shared by nearly every internship, so a few
# "apply" verdicts raised them all, whatever the work.
LEARN_TYPES = ("domain", "company")
ADJUST_STEP = 3
ADJUST_CLAMP = 15
MIN_VOTES = 2

SGT = timezone(timedelta(hours=8))
APPLICATIONS_HEADER = ["Company", "Role", "Applied", "Stage", "Next action", "Next date", "Source", "Notes"]


class VerdictError(ValueError):
    pass


def clean_note(note):
    note = re.sub(r"\s+", " ", note or "").strip()
    return note[:NOTE_MAX]


def make_line(posting_id, verdict, reason=None, note=None, via="cli", ts=None):
    """Validated verdict line. Raises VerdictError."""
    if verdict not in VERDICTS:
        raise VerdictError(f"verdict must be one of {', '.join(VERDICTS)}, got {verdict!r}")
    if reason is not None and reason not in REASONS:
        raise VerdictError(f"reason must be one of {', '.join(REASONS)}, got {reason!r}")
    if verdict == "no" and not reason:
        raise VerdictError(f"a no verdict needs a reason: one of {', '.join(REASONS)}")
    if via not in VIAS:
        raise VerdictError(f"via must be one of {', '.join(VIAS)}")
    if not posting_id:
        raise VerdictError("no posting id")
    return {"ts": ts or datetime.now(SGT).isoformat(timespec="seconds"), "id": posting_id,
            "verdict": verdict, "reason": reason, "note": clean_note(note), "via": via}


def append(path, line):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def load_all(path):
    """Every well-formed line, in file order."""
    out = []
    if not path or not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("id") and row.get("verdict") in VERDICTS:
                out.append(row)
    return out


def load_latest(path):
    """{id: latest verdict line}. A later line in the file wins."""
    latest = {}
    for row in load_all(path):
        latest[row["id"]] = row
    return latest


def _day(ts):
    try:
        return datetime.fromisoformat(ts).date()
    except (TypeError, ValueError):
        return None


def status_for(record, verdict_line, today):
    """(user_status, snooze_until ISO date or None) from the latest verdict.
    Without a verdict: dismissed if the v1 status was dismissed, else new."""
    base = "dismissed" if record.get("status") == "dismissed" else "new"
    if not verdict_line:
        return base, None
    v = verdict_line["verdict"]
    if v == "apply":
        return "to_apply", None
    if v == "applied":
        return "applied", None
    if v == "no":
        return "dismissed", None
    day = _day(verdict_line.get("ts")) or today
    until = day + timedelta(days=LATER_DAYS)
    if today < until:
        return "later", until.isoformat()
    return "new", None


def apply_to_records(records, latest, today, extra_snoozes=None):
    """Sets user_status and snooze_until on each record (in place).
    extra_snoozes: {id: ISO date} from the shortlist's two-appearance rule;
    the later of the two snoozes wins."""
    extra_snoozes = extra_snoozes or {}
    for rec in records:
        status, until = status_for(rec, latest.get(rec["id"]), today)
        rec["user_status"] = status
        other = extra_snoozes.get(rec["id"])
        if other and (until is None or other > until):
            until = other
        if until and until > today.isoformat():
            rec["snooze_until"] = until
        else:
            rec.pop("snooze_until", None)


def is_snoozed(record, today):
    until = record.get("snooze_until")
    return bool(until) and today.isoformat() < until


# ------------------------------------------------------------- learning

def compute_learned(records_by_id, latest):
    """§4.9 learning from the latest verdict per posting. yes counts apply
    and applied over the posting's LEARN_TYPES features (domain, company);
    no counts verdicts no whose reason maps to that feature type, so
    role_type and low_quality are recorded but teach nothing. A feature
    with at least two votes gets clamp(3 x (yes - no), -15, +15); others
    get 0."""
    table = {}
    for pid in sorted(latest):
        line, rec = latest[pid], records_by_id.get(pid)
        if rec is None:
            continue
        feats = [f for f in judge_mod.learned_features(rec) if f.split(":", 1)[0] in LEARN_TYPES]
        if line["verdict"] in ("apply", "applied"):
            for f in feats:
                table.setdefault(f, {"yes": 0, "no": 0})["yes"] += 1
        elif line["verdict"] == "no":
            types = REASON_FEATURES.get(line.get("reason"), ())
            for f in feats:
                if f.split(":", 1)[0] in types:
                    table.setdefault(f, {"yes": 0, "no": 0})["no"] += 1
    for f, row in table.items():
        votes = row["yes"] + row["no"]
        adj = ADJUST_STEP * (row["yes"] - row["no"]) if votes >= MIN_VOTES else 0
        row["adjustment"] = max(-ADJUST_CLAMP, min(ADJUST_CLAMP, adj))
    return {"features": {f: table[f] for f in sorted(table)}}


def write_learned(path, learned):
    util.atomic_write(path, json.dumps(learned, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


# ------------------------------------------------------------ migration

def migrate_dismissed(table_paths, verdicts_path, now_iso):
    """Phase 4 migration: a row with Status dismissed in the tables becomes
    a no verdict (reason other, via migration), once per posting id that
    has no verdict yet. Returns the number of lines written."""
    have = {row["id"] for row in load_all(verdicts_path)}
    written = 0
    for path in table_paths:
        rows, prefix = emit.parse_table(path)
        if prefix is None:
            continue
        for rid, row in rows.items():
            if row.get("Status") == "dismissed" and rid not in have:
                append(verdicts_path, make_line(rid, "no", "other", "", "migration", now_iso))
                have.add(rid)
                written += 1
    return written


# --------------------------------------------------------- applications

def _cell(text):
    return re.sub(r"\s+", " ", str(text or "")).replace("|", "/").strip()


def append_application(path, record, today):
    """Appends a row (Company, Role, today, Stage applied, Source = link)
    to the Applications table unless one for this posting is already there
    (the Source cell carries <!--id:...-->). Returns True when a row was
    added, False when it was already there, None when no table was found
    (the file is the user's: never created or rewritten here)."""
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        text = f.read()
    marker = f"<!--id:{record['id']}-->"
    if marker in text:
        return False
    lines = text.split("\n")
    header_idx = None
    for i, line in enumerate(lines):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.strip().startswith("|") and cells == APPLICATIONS_HEADER:
            header_idx = i
            break
    if header_idx is None or header_idx + 1 >= len(lines):
        return None
    end = header_idx + 2  # after the separator row
    while end < len(lines) and lines[end].strip().startswith("|"):
        end += 1
    facts = record.get("facts") or {}
    link = (record.get("sources") or [{}])[0].get("url") or ""
    row = [_cell(facts.get("company") or record.get("company") or "—"),
           _cell(facts.get("role") or record.get("raw_title") or "—"),
           today.isoformat(), "applied", "", "", _cell(link) + marker, ""]
    lines.insert(end, "| " + " | ".join(row) + " |")
    util.atomic_write(path, "\n".join(lines))
    return True


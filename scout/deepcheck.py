"""
Scout v2 deep check: queue listing, result validation and storage
(proposal 2026-11-16-scout-v2 §4.9, Phase 5).

The deep check itself is a Claude chat following
Control/Playbooks/scout-deep-check.md. This module is the tool side:
  queue_items()  the postings the chat should look up (scout_cli.py deepcheck-queue)
  validate()     one result object from the chat, checked like extraction output
  store()        deepcheck/results/<id>.json (atomic)
  load_all()     every stored result, {id: result}

Result schema: {id, checked_at, still_open, official_url, deadline,
deadline_quote, year_requirement, year_quote, pay_text, how_to_apply,
company_note, sources:[urls]}. Everything in a result came from web pages,
so it is untrusted data: enums are checked, links must be http(s), text is
capped, and URLs are cleaned of sign-in tokens.
"""
import json
import os
import re
from datetime import datetime
from urllib.parse import urlsplit

import extract
import judge as judge_mod
import route
import sanitize
import util

STILL_OPEN = ("yes", "no", "unknown")
YEAR_ENUM = extract.YEAR_ENUM
TEXT_CAP = 300
QUOTE_CAP = 200
MAX_SOURCES = 10
MAX_QUEUE = 8
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_ID_RE = re.compile(r"[0-9A-Za-z]+")


class DeepCheckError(ValueError):
    pass


def _http(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _text(obj, key, cap):
    v = obj.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise DeepCheckError(f"{key} must be a string or null")
    v = re.sub(r"\s+", " ", v).strip()
    return sanitize.clean_text(v[:cap]) or None


def validate(obj, known_ids, now):
    """-> (result, warnings). Raises DeepCheckError for a result that
    cannot be stored: not an object, unknown id, a bad enum, a link that is
    not http(s), a wrong type. A deadline or year requirement without its
    quote is reset to the "not stated" value (as extraction does), with a
    warning. A deadline that is not a valid future date becomes "unknown"."""
    if not isinstance(obj, dict):
        raise DeepCheckError("not a JSON object")
    pid = obj.get("id")
    if not isinstance(pid, str) or not _ID_RE.fullmatch(pid) or pid not in known_ids:
        raise DeepCheckError("unknown posting id")
    warnings = []

    still_open = obj.get("still_open")
    if still_open not in STILL_OPEN:
        raise DeepCheckError(f"still_open must be one of {list(STILL_OPEN)}")
    year = obj.get("year_requirement", "not_stated")
    if year is None:
        year = "not_stated"
    if year not in YEAR_ENUM:
        raise DeepCheckError(f"year_requirement must be one of {YEAR_ENUM}")

    official = obj.get("official_url")
    if official in ("", None):
        official = None
    elif not isinstance(official, str) or not _http(official):
        raise DeepCheckError("official_url must be an http(s) link or null")
    sources = obj.get("sources", [])
    if sources is None:
        sources = []
    if not isinstance(sources, list) or len(sources) > MAX_SOURCES:
        raise DeepCheckError(f"sources must be a list of at most {MAX_SOURCES} links")
    for u in sources:
        if not isinstance(u, str) or not _http(u):
            raise DeepCheckError("every source must be an http(s) link")

    deadline = obj.get("deadline", "unknown")
    if deadline in (None, ""):
        deadline = "unknown"
    if not isinstance(deadline, str) or (deadline != "unknown" and not _DATE_RE.fullmatch(deadline)):
        raise DeepCheckError('deadline must be "YYYY-MM-DD" or "unknown"')
    if deadline != "unknown":
        valid = util.validate_deadline(deadline, now=now)
        if not valid:
            warnings.append("deadline is not a future date; stored as unknown")
        deadline = valid or "unknown"

    deadline_quote = _text(obj, "deadline_quote", QUOTE_CAP) or ""
    year_quote = _text(obj, "year_quote", QUOTE_CAP) or ""
    if deadline != "unknown" and not deadline_quote:
        warnings.append("deadline has no quote; stored as unknown")
        deadline = "unknown"
    if year != "not_stated" and not year_quote:
        warnings.append("year_requirement has no quote; stored as not_stated")
        year = "not_stated"

    checked_at = obj.get("checked_at")
    try:
        datetime.fromisoformat(checked_at)
    except (TypeError, ValueError):
        checked_at = now.isoformat(timespec="seconds")

    result = {
        "id": pid,
        "checked_at": checked_at,
        "still_open": still_open,
        "official_url": sanitize.clean_url(official) if official else None,
        "deadline": deadline,
        "deadline_quote": deadline_quote,
        "year_requirement": year,
        "year_quote": year_quote,
        "pay_text": _text(obj, "pay_text", TEXT_CAP),
        "how_to_apply": _text(obj, "how_to_apply", TEXT_CAP),
        "company_note": _text(obj, "company_note", TEXT_CAP),
        "sources": [sanitize.clean_url(u) for u in sources],
    }
    return result, warnings


def parse_file(path):
    """A JSON array, one JSON object, or one JSON object per line.
    -> list of parsed values (a line that is not JSON becomes None)."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        data = json.loads(text)
        return data if isinstance(data, list) else [data]
    except ValueError:
        out = []
        for line in text.splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    out.append(None)
        return out


def store(results_dir, result):
    os.makedirs(results_dir, exist_ok=True)
    util.atomic_write(os.path.join(results_dir, f"{result['id']}.json"),
                      json.dumps(result, ensure_ascii=False, indent=1))


def load_all(results_dir):
    out = {}
    try:
        names = sorted(os.listdir(results_dir))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        data = util.load_json(os.path.join(results_dir, name), default=None)
        if isinstance(data, dict) and data.get("id") == name[:-5]:
            out[data["id"]] = data
    return out


def apply_to_record(rec, result):
    """Attaches a stored result to a (copied) record: rec["deepcheck"], and
    the listing when the check says still open yes or no and is newer than
    the listing's own check."""
    rec["deepcheck"] = result
    status = {"yes": "open", "no": "closed"}.get(result.get("still_open"))
    listing = rec.get("listing") or {}
    if status and (not listing.get("checked_at") or result.get("checked_at", "") >= listing["checked_at"]):
        rec["listing"] = {"status": status, "checked_at": result.get("checked_at")}


def missing_facts(record):
    facts = judge_mod.effective_facts(record)[0]
    out = ["still_open"]
    if route._deadline(record) in (None, "", "unknown"):
        out.append("deadline")
    if facts.get("year_requirement") in (None, "not_stated"):
        out.append("year_requirement")
    if not facts.get("pay_text") and not facts.get("pay_monthly_sgd"):
        out.append("pay")
    if not facts.get("start_month") and not facts.get("start_text"):
        out.append("start")
    if judge_mod.company_missing(judge_mod._company(record)):
        out.append("company")
    return out


def queue_items(queue, records_by_id, results):
    """The queued postings the deep check should look up, at most eight:
    not closed, still in a table (not hidden, archived, dismissed or
    applied), not answered by the native
    re-check since the queue was built, and with no deep-check result
    since then."""
    built_at = queue.get("built_at") or ""
    out = []
    for pid in queue.get("queue") or []:
        rec = records_by_id.get(pid)
        if rec is None:
            continue
        listing = rec.get("listing") or {}
        if listing.get("status") == "closed" or not route.in_tables(rec):
            continue  # closed, hidden, archived, dismissed or applied
        if listing.get("status") == "open" and (listing.get("checked_at") or "") >= built_at:
            continue
        done = results.get(pid)
        if done and (done.get("checked_at") or "") >= built_at:
            continue
        facts = rec.get("facts") or {}
        src = (rec.get("sources") or [{}])[0]
        out.append({"id": pid, "role": facts.get("role") or rec.get("raw_title"),
                    "company": facts.get("company") or rec.get("company"),
                    "link": src.get("url"), "source": src.get("source_id"),
                    "missing": missing_facts(rec)})
        if len(out) >= MAX_QUEUE:
            break
    return out

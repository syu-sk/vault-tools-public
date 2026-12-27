"""
Scout v2 weekly shortlist (proposal 2026-11-16-scout-v2 §4.9, Phase 4).

select() takes `opportunities` records with raw_score >= shortlist_threshold
(Phase 3 amendment A: the shortlist ranks on raw_score), user_status new or
to_apply, not snoozed; orders them deadline-within-10-days first, then by
raw_score; keeps at most two per company; queues the first deepcheck_size
and marks the first shortlist_size as the provisional top.

Files (paths are passed in; nothing here knows the vault):
  deepcheck/queue.json      {"week", "built_at", "queue": [ids], "top": [ids], "sent_at"}
  Opportunities/Shortlist.md            this week's shortlist
  Opportunities/Shortlists/<YYYY>-W<ww>.md  the same text, kept per week

The two-appearance snooze is derived from the per-week history files:
a posting shown in two weekly shortlists without any verdict is snoozed
for 30 days from the Sunday of the second week (history_snoozes).
"""
import json
import os
import re
from datetime import date, datetime, timedelta

import judge as judge_mod
import route
import util
from normalize import normalize_key_component

DEADLINE_SOON_DAYS = 10
PER_COMPANY = 2
APPEARANCE_SNOOZE_DAYS = 30
APPEARANCES_TO_SNOOZE = 2
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
REPLY_LINE = 'Reply in a Claude chat: "scout verdicts: 1 apply, 2 no domain, 3 later"'

_HEAD_RE = re.compile(r"^### (\d+)\. ")
_ID_RE = re.compile(r"^- id: `([0-9A-Za-z]+)`")
_WEEK_FILE_RE = re.compile(r"^(\d{4})-W(\d{2})\.md$")


def iso_week(day):
    y, w, _ = day.isocalendar()
    return f"{y}-W{w:02d}"


def week_sunday(week):
    y, w = week.split("-W")
    return date.fromisocalendar(int(y), int(w), 7)


def due(queue, today, weekday):
    """True on the first run on or after shortlist_weekday in an ISO week
    that has no shortlist yet."""
    if today.weekday() < WEEKDAYS.get((weekday or "sun").strip().lower()[:3], 6):
        return False
    return (queue or {}).get("week") != iso_week(today)


# --------------------------------------------------------------- choose

def raw(record):
    return (record.get("judge") or {}).get("raw_score")


def deadline_date(record):
    d = route._deadline(record)
    try:
        return date.fromisoformat(d[:10]) if d else None
    except ValueError:
        return None


def deadline_soon(record, today):
    d = deadline_date(record)
    return d is not None and today <= d <= today + timedelta(days=DEADLINE_SOON_DAYS)


def eligible(record, threshold, today):
    r = raw(record)
    until = record.get("snooze_until")
    return (record.get("dest") == route.OPPORTUNITIES and r is not None and r >= threshold
            and record.get("user_status") in ("new", "to_apply")
            and not (until and today.isoformat() < until))


def order(records, today):
    return sorted(records, key=lambda r: (0 if deadline_soon(r, today) else 1, -raw(r), r["id"]))


def company_key(record):
    company = judge_mod._company(record)
    if judge_mod.company_missing(company):
        return ("__none__", record["id"])  # a posting with no company is its own group
    return normalize_key_component(company) or ("__none__", record["id"])


def cap_per_company(records, per_company=PER_COMPANY):
    seen, out = {}, []
    for r in records:
        k = company_key(r)
        if seen.get(k, 0) >= per_company:
            continue
        seen[k] = seen.get(k, 0) + 1
        out.append(r)
    return out


def select(records, rules, today, exclude=()):
    """-> (queue ids, top ids)."""
    scoring, sl = rules["scoring"], rules["shortlist"]
    pool = [r for r in records if r["id"] not in exclude and eligible(r, scoring["shortlist_threshold"], today)]
    picked = cap_per_company(order(pool, today))
    queue = [r["id"] for r in picked[: sl["deepcheck_size"]]]
    return queue, queue[: sl["shortlist_size"]]


def refresh_top(records, rules, today, queue_ids):
    """--refresh: the provisional top again, from this week's queue only,
    with the records as they are now (verdicts, closed listings, new facts)."""
    by_id = {r["id"]: r for r in records}
    pool = [by_id[i] for i in queue_ids if i in by_id
            and eligible(by_id[i], rules["scoring"]["shortlist_threshold"], today)]
    return [r["id"] for r in cap_per_company(order(pool, today))][: rules["shortlist"]["shortlist_size"]]


# -------------------------------------------------------------- history

def read_ids(path):
    """[(number, id)] from a shortlist file, in order."""
    out, number = [], None
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = _HEAD_RE.match(line)
                if m:
                    number = int(m.group(1))
                    continue
                m = _ID_RE.match(line.strip())
                if m and number is not None:
                    out.append((number, m.group(1)))
                    number = None
    except OSError:
        return []
    return out


def history(history_dir):
    """{week: [ids]} from Shortlists/<YYYY>-W<ww>.md."""
    out = {}
    try:
        names = sorted(os.listdir(history_dir))
    except OSError:
        return out
    for name in names:
        m = _WEEK_FILE_RE.match(name)
        if m:
            out[f"{m.group(1)}-W{m.group(2)}"] = [i for _, i in read_ids(os.path.join(history_dir, name))]
    return out


def history_snoozes(history_dir, verdict_ids, today):
    """{id: ISO date}: postings shown in two weekly shortlists (weeks before
    the current ISO week) with no verdict at all, snoozed for 30 days from
    the Sunday of the second week. Appearances during a snooze do not count."""
    current = iso_week(today)
    weeks_by_id = {}
    for week, ids in history(history_dir).items():
        if week >= current:
            continue
        for i in set(ids):
            weeks_by_id.setdefault(i, []).append(week)
    out = {}
    for pid, weeks in weeks_by_id.items():
        if pid in verdict_ids:
            continue
        count, until = 0, None
        for week in sorted(weeks):
            if until and week_sunday(week) < until:
                continue
            count += 1
            if count >= APPEARANCES_TO_SNOOZE:
                until, count = week_sunday(week) + timedelta(days=APPEARANCE_SNOOZE_DAYS), 0
        if until and today < until:
            out[pid] = until.isoformat()
    return out


# --------------------------------------------------------------- queue

def load_queue(path):
    return util.load_json(path, default={}) or {}


def write_queue(path, queue):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    util.atomic_write(path, json.dumps(queue, ensure_ascii=False, indent=1))


def results_count(results_dir, ids):
    return sum(1 for i in ids if os.path.isfile(os.path.join(results_dir, f"{i}.json")))


# --------------------------------------------------------------- render

def _days_ago(ts, today):
    try:
        return (today - datetime.fromisoformat(ts).date()).days
    except (TypeError, ValueError):
        return None


def _eligibility_line(facts):
    yr = facts.get("year_requirement")
    if not yr or yr == "not_stated":
        return "year requirement not stated"
    quote = facts.get("year_quote")
    return f'{yr} — "{quote}"' if quote else yr


def _pay_line(facts):
    if facts.get("pay_text"):
        return facts["pay_text"]
    if facts.get("pay_monthly_sgd"):
        return f"S${facts['pay_monthly_sgd']:g}/month"
    return "not stated"


def _start_line(facts):
    start = facts.get("start_month") or facts.get("start_text") or "start not stated"
    weeks = facts.get("duration_weeks")
    dur = f"{weeks:g} weeks" if isinstance(weeks, (int, float)) and not isinstance(weeks, bool) else (
        facts.get("duration_text") or "duration not stated")
    return f"{start}; {dur}"


def block(number, record, today):
    facts, checked = judge_mod.effective_facts(record)  # Phase 5: deep-check values win

    def mark(field):
        return " (checked)" if field in checked else ""

    j = record.get("judge") or {}
    link = (record.get("sources") or [{}])[0].get("url")
    d = route._deadline(record)
    if d:
        deadline = d + mark("deadline")
    else:
        n = _days_ago(record.get("posted_at") or record.get("first_seen"), today)
        deadline = f"none stated (seen {n} days ago)" if n is not None else "none stated"
    listing = record.get("listing") or {}
    status = listing.get("status") or "unknown"
    if listing.get("checked_at"):
        status += f" (checked {listing['checked_at'][:10]})"
    official = (record.get("deepcheck") or {}).get("official_url")
    score = f"{j.get('score')}" + (f" (raw {j.get('raw_score')})" if j.get("raw_score") != j.get("score") else "")
    lines = [
        f"### {number}. {facts.get('role') or record.get('raw_title') or '—'} — "
        f"{facts.get('company') or record.get('company') or 'company not stated'}",
        "",
        f"- {facts.get('kind') or '—'} · score {score}",
    ]
    lines += [f"- {reason}" for reason in (j.get("reasons") or [])]
    lines += [
        f"- Eligibility: {_eligibility_line(facts)}{mark('year_requirement')}",
        f"- Pay: {_pay_line(facts)}{mark('pay_text')}",
        f"- Start: {_start_line(facts)}",
        f"- Deadline: {deadline}",
        f"- Listing: {status}",
        f"- Link: {link or 'no link'}",
    ]
    if official and official != link:
        lines.append(f"- Official link (checked): {official}")
    lines += [
        f"- id: `{record['id']}`",
    ]
    return "\n".join(lines)


def counts(records):
    shown = [r for r in records if route.in_tables(r)]
    return {"opportunities": sum(1 for r in shown if r["dest"] == route.OPPORTUNITIES),
            "watchlist": sum(1 for r in shown if r["dest"] == route.WATCHLIST),
            "quarantined": sum(1 for r in shown if r["dest"] == route.NEEDS_REVIEW
                               and (r.get("judge") or {}).get("verdict") == "quarantine")}


def render(week, built_at, top_ids, queue_ids, records, today):
    by_id = {r["id"]: r for r in records}
    out = ["---", "type: opportunity-shortlist", f"week: {week}", "---", "",
           f"# Shortlist — {week}", "",
           f"Built {built_at[:16].replace('T', ' ')} SGT by the scout. Provisional top "
           f"{len(top_ids)} of a deep-check queue of {len(queue_ids)}; it can change after the deep check.", ""]
    shown = [i for i in top_ids if i in by_id]
    if not shown:
        out += ["No posting reaches the shortlist threshold this week.", ""]
    for n, pid in enumerate(shown, 1):
        out += [block(n, by_id[pid], today), ""]
    c = counts(records)
    out += ["---", "",
            f"Opportunities {c['opportunities']} · Watchlist {c['watchlist']} · Quarantined {c['quarantined']}", "",
            REPLY_LINE, ""]
    return "\n".join(out)


def write(shortlist_path, history_dir, week, text):
    util.atomic_write(shortlist_path, text)
    os.makedirs(history_dir, exist_ok=True)
    util.atomic_write(os.path.join(history_dir, f"{week}.md"), text)


def resolve_number(shortlist_path, number):
    """Posting id for shortlist number `number` in the current Shortlist.md, or None."""
    for n, pid in read_ids(shortlist_path):
        if n == number:
            return pid
    return None


def board_entries(shortlist_path, records):
    """board.json "shortlist": [{number, id, reasons}] from the current Shortlist.md."""
    by_id = {r["id"]: r for r in records}
    out = []
    for n, pid in read_ids(shortlist_path):
        j = (by_id.get(pid) or {}).get("judge") or {}
        out.append({"number": n, "id": pid, "reasons": list(j.get("reasons") or [])})
    return out


# ------------------------------------------------------------ build/run

def build(records, rules, now, queue_path, shortlist_path, history_dir, refresh=False):
    """Builds (or, with refresh, re-picks) this week's shortlist and writes
    queue.json, Shortlist.md and the week's history file. Returns the queue dict."""
    today = now.date()
    week = iso_week(today)
    queue = load_queue(queue_path)
    if refresh and queue.get("week") == week:
        queue["top"] = refresh_top(records, rules, today, queue.get("queue") or [])
    else:
        q, top = select(records, rules, today)
        queue = {"week": week, "built_at": now.isoformat(timespec="seconds"), "queue": q, "top": top,
                 "sent_at": None}
    write_queue(queue_path, queue)
    write(shortlist_path, history_dir, week,
          render(week, queue["built_at"], queue["top"], queue["queue"], records, today))
    return queue

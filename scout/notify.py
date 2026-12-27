"""
Phase 2 — Telegram digest delivery (proposal §4.6 Phase 2 / §2: "the
outbound Telegram path already exists and is proven. Digest delivery
reuses it."). Reuses the same bot/credentials and send_message() shape as
Sync/Watchdog/watchdog.py — a small function is duplicated here rather
than imported, since watchdog.py is a standalone script (its own argparse
main, its own monitor logic) with no shared library boundary to import
against; every other Opportunity Scout module already re-implements a
canvas_sync.py/watchdog.py pattern locally for the same reason (see
util.py's module docstring).

Credentials, added 12 Sep 2026 (the user asked to split digests from the
watchdog's heartbeats, into a separate Telegram topic in the same
forum-style supergroup rather than a second bot): bot_token/chat_id are
read from Sync/Watchdog/.telegram — same bot, same group, never
duplicated into a second file — but thread_id is read from this folder's
own Sync/Opportunities/.telegram, so the scout's topic can be set up (and
changed) independently of the watchdog's, without touching its config.
load_credentials() merges the two; see its docstring for exactly how a
still-blank thread_id is handled (queued, never sent to the wrong place).

Delivery rules, all from rules.md's "Delivery (Phase 2)" section:
  - one message per run, only if something new scored >= score_threshold
  - at most max_items_per_message items per message, one line each
  - quiet hours: queue, never drop
  - hard cap max_pushes_per_day
  - Watchlist items are never pushed individually — a once-a-week roundup
    line instead (Sunday, SGT)

All state this module needs across runs (which ids have already been
pushed, which are queued waiting for quiet hours/cap to clear, today's
push count, last roundup date) lives in the "digest" key of
.scout_state.json — scout.py owns reading/writing that file; this module
only receives and returns the "digest" sub-dict, exactly like it receives
and returns records. No file I/O here except the one HTTP call to
Telegram.
"""
import os
import json
from datetime import date, datetime, timedelta, timezone

import util

SGT = timezone(timedelta(hours=8))


def _read_kv_file(path):
    """key=value lines -> {key: value}, blank/comment lines ignored.
    Returns {} — never raises — for a missing file or path, so an
    unconfigured piece of credentials degrades to 'nothing sent' rather
    than crashing scout.py's run."""
    out = {}
    if not path:
        return out
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        return {}
    return out


def _keychain_secret(service, account=os.environ.get("VAULT_KEYCHAIN_ACCOUNT", "vault-tools")):
    """Read one secret from the macOS Keychain. Returns None, never raises."""
    try:
        import subprocess
        out = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True, text=True, timeout=10)
        if out.returncode != 0:
            return None
        return out.stdout.strip() or None
    except Exception:
        return None


def load_credentials(shared_path=None, topic_path=None):
    """shared_path: Sync/Watchdog/.telegram — bot_token + chat_id, the bot
    and group the scout's digests already share with watchdog heartbeats.
    topic_path: Sync/Opportunities/.telegram — this module's OWN
    thread_id, kept in a separate file precisely so it can be set up (and
    later changed) without touching the watchdog's config at all. A
    non-blank key in topic_path always wins over shared_path (in practice
    that's only ever thread_id, since bot_token/chat_id have no reason to
    live there).

    A thread_id that's present but blank (the file exists, ready for
    the user to fill in once he's created the topic, per Control/controls.md)
    is treated exactly like a missing one here — the caller
    (build_and_send_digest / watchlist_roundup) requires bot_token,
    chat_id, AND thread_id all present before it will actually send,
    so an unset topic means digests queue (never drop, never land in the
    wrong topic) until the id is filled in."""
    creds = _read_kv_file(shared_path)
    creds.update({k: v for k, v in _read_kv_file(topic_path).items() if v})
    if creds.get("bot_token") == "keychain":
        creds["bot_token"] = _keychain_secret("vault-telegram-bot-token") or ""
    return creds


def _telegram_api(token, method, params, _send_fn=None):
    url = f"https://api.telegram.org/bot{token}/{method}"
    body = json.dumps(params).encode()
    send = _send_fn or (lambda u, b: util.http_post(u, b, headers={"Content-Type": "application/json"}))
    return send(url, body)


def send_message(token, chat_id, text, thread_id=None, _send_fn=None):
    """Mirrors watchdog.py's send_message() exactly (proposal: reuse the
    existing, proven outbound path). Returns False without raising if
    token/chat_id are missing — an unconfigured bot must never crash a
    scout run, same contract as the watchdog's own version. A send that
    fails also returns False: the caller keeps the message for the next run."""
    if not token or not chat_id:
        return False
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    if thread_id:
        params["message_thread_id"] = thread_id
    try:
        _telegram_api(token, "sendMessage", params, _send_fn=_send_fn)
    except (RuntimeError, OSError) as e:
        print(f"telegram: not sent, will retry next run ({str(e).replace(token, '***')[:200]})")
        return False
    return True


def _parse_hhmm(text, default):
    try:
        h, m = (text or "").strip().split(":")
        return int(h), int(m)
    except (ValueError, AttributeError):
        return default


def in_quiet_hours(now, start_text, end_text):
    """start_text/end_text: 'HH:MM' strings from rules.md (quiet_hours_
    start/end). Handles the overnight wrap (23:00 -> 08:00) — a malformed
    value falls back to the proposal's own defaults rather than disabling
    quiet hours entirely (an always-on digest at 3am is a worse failure
    mode than a slightly-wrong quiet window)."""
    sh, sm = _parse_hhmm(start_text, (23, 0))
    eh, em = _parse_hhmm(end_text, (8, 0))
    start = now.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end = now.replace(hour=eh, minute=em, second=0, microsecond=0)
    if start <= end:
        return start <= now < end
    return now >= start or now < end  # wraps midnight


def _new_state(state):
    state = dict(state or {})
    state.setdefault("pending_ids", [])
    state.setdefault("notified_ids", [])
    state.setdefault("pushes", {"date": None, "count": 0})
    state.setdefault("watchlist_roundup", {"last_date": None})
    return state


def _today(now):
    return now.date().isoformat()


def format_digest(records_by_id, ids, max_items):
    """records_by_id: {id: record}. ids: the ones to include, already the
    full pending set (may exceed max_items — the rest are summarised in
    the footer, per §4.6: 'footer +N more in the vault'). One line each:
    score, role, company, deadline, link."""
    ordered = sorted(ids, key=lambda i: (records_by_id[i].get("score") or 0), reverse=True)
    shown, rest = ordered[:max_items], ordered[max_items:]
    lines = ["New opportunities:"]
    for _id in shown:
        rec = records_by_id[_id]
        link = None
        if rec.get("sources"):
            link = rec["sources"][0].get("url")
        deadline = rec.get("deadline") or "no deadline stated"
        lines.append(
            f"{rec.get('score')} | {rec.get('role') or rec.get('raw_title')} @ "
            f"{rec.get('company') or 'unknown company'} — {deadline} — {link or 'no link'}"
        )
    if rest:
        lines.append(f"+{len(rest)} more in the vault")
    return "\n".join(lines)


def _credentials_complete(creds):
    """bot_token + chat_id + thread_id must ALL be present. Unlike
    send_message()/watchdog.py's own usage (where a blank thread_id
    legitimately means 'post to General or a direct chat'), the scout's
    whole point here is a topic separate from the watchdog's — so until
    the user creates that topic and fills its id into Sync/Opportunities/
    .telegram, sending is treated as not-yet-configured at all, exactly
    like a missing bot_token would be. Nothing gets silently posted to
    the wrong place (General, or worse, reusing the watchdog's topic)."""
    return bool(creds.get("bot_token") and creds.get("chat_id") and creds.get("thread_id"))


def build_and_send_digest(records, rules, creds, digest_state, now=None, _send_fn=None):
    """records: this run's enriched records that routed to Opportunities.md
    (route.OPPORTUNITIES). rules: scout.load_rules()'s dict (needs
    score_threshold, max_items_per_message, max_pushes_per_day,
    quiet_hours_start/end). creds: notify.load_credentials()'s dict.
    digest_state: the "digest" sub-dict from .scout_state.json (or {} on
    first run). Returns (sent: bool, new_digest_state: dict) — scout.py
    persists new_digest_state back into .scout_state.json regardless of
    whether a message was actually sent (pending/queued ids still need
    saving)."""
    now = now or datetime.now(SGT)
    state = _new_state(digest_state)
    threshold = rules.get("delivery", {}).get("score_threshold", 60)
    max_items = rules.get("delivery", {}).get("max_items_per_message", 6)
    max_pushes = rules.get("delivery", {}).get("max_pushes_per_day", 3)

    by_id = {r["id"]: r for r in records}
    already_known = set(state["pending_ids"]) | set(state["notified_ids"])
    newly_qualifying = [
        r["id"] for r in records
        if r["id"] not in already_known and (r.get("score") or 0) >= threshold
    ]
    state["pending_ids"] = list(dict.fromkeys(state["pending_ids"] + newly_qualifying))

    if not state["pending_ids"]:
        return False, state

    today = _today(now)
    if state["pushes"].get("date") != today:
        state["pushes"] = {"date": today, "count": 0}

    if not _credentials_complete(creds):
        return False, state  # topic not set up yet — queued, never dropped or misrouted
    if in_quiet_hours(now, rules.get("delivery", {}).get("quiet_hours_start"), rules.get("delivery", {}).get("quiet_hours_end")):
        return False, state  # queued, not dropped — pending_ids already holds it
    if state["pushes"]["count"] >= max_pushes:
        return False, state  # daily cap reached — still queued for tomorrow

    # records referenced by pending ids might not all be in this run's
    # `records` (an id could have been queued from an earlier run) — only
    # format what we can still resolve; anything else stays pending rather
    # than being silently dropped from the message.
    resolvable = [i for i in state["pending_ids"] if i in by_id]
    if not resolvable:
        return False, state
    text = format_digest(by_id, resolvable, max_items)
    sent = send_message(creds.get("bot_token"), creds.get("chat_id"), text, thread_id=creds.get("thread_id"), _send_fn=_send_fn)
    if not sent:
        return False, state  # send failed despite complete-looking credentials — stays queued

    state["notified_ids"] = list(dict.fromkeys(state["notified_ids"] + resolvable))[-2000:]  # unbounded growth guard
    state["pending_ids"] = [i for i in state["pending_ids"] if i not in resolvable]
    state["pushes"]["count"] += 1
    return True, state


def watchlist_roundup(watchlist_records, digest_state, now=None, creds=None, _send_fn=None):
    """Sunday-only summary line (§4.6: 'Watchlist items are never pushed —
    they get a Sunday roundup line'). Counts records whose first_seen
    falls in the past 7 days. Sends at most once per Sunday (tracked by
    date, so a scout run that happens to fire twice on the same Sunday
    doesn't double-push)."""
    now = now or datetime.now(SGT)
    state = _new_state(digest_state)
    roundup = state["watchlist_roundup"]
    today = _today(now)
    if now.weekday() != 6 or roundup.get("last_date") == today:  # Monday=0 ... Sunday=6
        return False, state

    cutoff = now - timedelta(days=7)
    count = 0
    for rec in watchlist_records:
        try:
            seen = datetime.fromisoformat(rec.get("first_seen", ""))
        except (ValueError, TypeError):
            continue
        if seen >= cutoff:
            count += 1

    creds = creds or {}
    text = f"Watchlist roundup: {count} new item(s) this week — see Watchlist.md" if count else None
    roundup["last_date"] = today
    state["watchlist_roundup"] = roundup
    if not text:
        return False, state
    if not _credentials_complete(creds):
        # topic not set up yet -- this Sunday's roundup is skipped, not
        # queued (a stale weekly count next Sunday isn't worth carrying
        # state for); it will simply start working once thread_id is set.
        return False, state
    sent = send_message(creds.get("bot_token"), creds.get("chat_id"), text, thread_id=creds.get("thread_id"), _send_fn=_send_fn)
    return sent, state


# ------------------------------------------------------------ scout v2
# Phase 4 (proposal 2026-11-16-scout-v2 §4.9): the per-run digest and the
# Sunday round-up are not used under v2. Two messages remain: the weekly
# shortlist and an urgent push. Both wait during quiet hours and while the
# topic's credentials are incomplete (queued, never dropped or misrouted).
# State lives in .scout_state.json's "v2_notify" key; scout.py owns that
# file and passes the sub-dict in and out.

TELEGRAM_MAX = 4000


def shortlist_ready(queue, results, now):
    """§4.9 timing: send when deep-check results exist for at least half the
    queue, or 24 hours after the queue was built, whichever comes first.
    Never twice for one week, never for an empty top."""
    if not queue or queue.get("sent_at") or not queue.get("top"):
        return False
    q = queue.get("queue") or []
    if q and results * 2 >= len(q):
        return True
    try:
        built = datetime.fromisoformat(queue["built_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return now >= built + timedelta(hours=24)


def format_shortlist(queue, records_by_id, counts, reply_line):
    lines = [f"Scout shortlist {queue.get('week')}"]
    n = 0
    for pid in queue.get("top") or []:
        rec = records_by_id.get(pid)
        if rec is None:
            continue
        n += 1
        facts = rec.get("facts") or {}
        j = rec.get("judge") or {}
        link = (rec.get("sources") or [{}])[0].get("url") or "no link"
        deadline = (facts.get("deadline") if facts.get("deadline") not in (None, "unknown") else None) \
            or rec.get("deadline") or "no deadline stated"
        lines.append(f"{n}. {facts.get('role') or rec.get('raw_title')} — "
                     f"{facts.get('company') or rec.get('company') or 'company not stated'} "
                     f"(score {j.get('score')}; deadline {deadline})")
        lines.append(f"   {link}")
    lines.append(f"Opportunities {counts['opportunities']} · Watchlist {counts['watchlist']} · "
                 f"Quarantined {counts['quarantined']}")
    lines.append(reply_line)
    text = "\n".join(lines)
    return text[:TELEGRAM_MAX]


def _can_send(rules, creds, now):
    delivery = rules.get("delivery", {})
    if not _credentials_complete(creds):
        return False
    return not in_quiet_hours(now, delivery.get("quiet_hours_start"), delivery.get("quiet_hours_end"))


def send_shortlist(queue, results, records_by_id, counts, reply_line, rules, creds, now=None, _send_fn=None):
    """Returns True when the weekly shortlist was sent (the caller then sets
    queue["sent_at"])."""
    now = now or datetime.now(SGT)
    if not shortlist_ready(queue, results, now) or not _can_send(rules, creds, now):
        return False
    text = format_shortlist(queue, records_by_id, counts, reply_line)
    return send_message(creds.get("bot_token"), creds.get("chat_id"), text,
                        thread_id=creds.get("thread_id"), _send_fn=_send_fn)


def _month_overlaps(month, start, end):
    """'YYYY-MM' month overlaps [start, end] (the judge's timing reading)."""
    try:
        y, m = int(month[:4]), int(month[5:7])
        first = date(y, m, 1)
        last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
    except (TypeError, ValueError):
        return False
    return first <= end and last >= start


def urgent_reason(record, rules, availability, today):
    """Why an opportunities record is urgent, or None: score (raw) at least
    urgent_score, and a deadline within urgent_deadline_days, or a start in
    an availability window that begins within urgent_window_days."""
    sl = rules["shortlist"]
    j = record.get("judge") or {}
    raw = j.get("raw_score")
    if record.get("dest") != "opportunities" or raw is None or raw < sl["urgent_score"]:
        return None
    facts = record.get("facts") or {}
    d = facts.get("deadline") if facts.get("deadline") not in (None, "unknown") else record.get("deadline")
    if d:
        try:
            dd = date.fromisoformat(d[:10])
            if today <= dd <= today + timedelta(days=sl["urgent_deadline_days"]):
                return f"deadline {dd.isoformat()}"
        except ValueError:
            pass
    month = facts.get("start_month")
    if month:
        for w in availability or []:
            try:
                ws, we = date.fromisoformat(w["start"]), date.fromisoformat(w["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if today <= ws <= today + timedelta(days=sl["urgent_window_days"]) and _month_overlaps(month, ws, we):
                return f"starts {month}, in {w.get('label')} (begins {ws.isoformat()})"
    return None


def _new_v2_state(state):
    state = dict(state or {})
    state.setdefault("urgent_sent", {})  # {id: ISO time sent}
    return state


def urgent_counts(state, now):
    today = now.date()
    week = today.isocalendar()[:2]
    day_n = week_n = 0
    for ts in state["urgent_sent"].values():
        try:
            d = datetime.fromisoformat(ts).date()
        except (TypeError, ValueError):
            continue
        day_n += d == today
        week_n += d.isocalendar()[:2] == week
    return day_n, week_n


def send_urgent(records, rules, availability, creds, v2_state, now=None, _send_fn=None, is_shown=None):
    """At most one urgent push per call (the highest raw score first), within
    max_urgent_per_day and max_urgent_per_week; a posting is pushed once.
    is_shown(record) -> bool filters out dismissed, applied and snoozed ones.
    Returns (sent ids, new state)."""
    now = now or datetime.now(SGT)
    state = _new_v2_state(v2_state)
    sl = rules["shortlist"]
    today = now.date()
    cands = []
    for r in records:
        if r["id"] in state["urgent_sent"] or (is_shown and not is_shown(r)):
            continue
        why = urgent_reason(r, rules, availability, today)
        if why:
            cands.append((r, why))
    if not cands or not _can_send(rules, creds, now):
        return [], state
    day_n, week_n = urgent_counts(state, now)
    if day_n >= sl["max_urgent_per_day"] or week_n >= sl["max_urgent_per_week"]:
        return [], state
    cands.sort(key=lambda c: (-c[0]["judge"]["raw_score"], c[0]["id"]))
    rec, why = cands[0]
    facts = rec.get("facts") or {}
    link = (rec.get("sources") or [{}])[0].get("url") or "no link"
    text = (f"Scout urgent: {facts.get('role') or rec.get('raw_title')} — "
            f"{facts.get('company') or rec.get('company') or 'company not stated'} "
            f"(score {rec['judge'].get('score')}; {why})\n{link}\nid {rec['id']}")
    if not send_message(creds.get("bot_token"), creds.get("chat_id"), text[:TELEGRAM_MAX],
                        thread_id=creds.get("thread_id"), _send_fn=_send_fn):
        return [], state
    state["urgent_sent"][rec["id"]] = now.isoformat(timespec="seconds")
    return [rec["id"]], state

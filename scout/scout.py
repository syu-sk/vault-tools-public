#!/usr/bin/env python3
"""
Opportunity Scout — orchestrator.

Gathers internship/event candidates from the sources enabled in sources.md,
runs them through the rules-only sieve (L2), then — Phase 2 onward — feeds
a budget-capped backlog of un-enriched records through llm.py (L3) and
routes the results across Opportunities.md / Watchlist.md / Needs
Review.md (L4), sending a Telegram digest when something new clears the
score threshold. A background launchd job (see
com.example.opportunityscout.plist) invokes this every hour, but each source
only actually fetches once its own configured Cadence has elapsed (see
sources.md) — mirroring canvas_sync.py's schedule.md pattern, just keyed
per-source instead of per-script-wide time-of-day slots.

Run:  python3 scout.py            (normal — only fetches sources whose
                                    cadence has elapsed since last attempt;
                                    still runs the LLM/routing/digest steps
                                    every time, budget caps permitting)
      python3 scout.py --now      (force every enabled source to fetch
                                    immediately, ignoring cadence)
      python3 scout.py --dry-run  (no network, no file writes, no LLM
                                    calls, no Telegram — loads config and
                                    prints the plan only)

Exit code 0 = a successful run, including a quiet no-op when nothing was
due or nothing is enabled yet. Non-zero = something raised outside a
per-source try/except (should be rare — per-source failures are caught
and logged as that source's health, never crash the whole run; proposal
§8.10's 'silent-success trap' gotcha: a per-source failure updates
.scout_state.json, not just print, so the Watchdog can see it -- wired
up in Phase 5 via health_flag/last_run_completed below and the ## scout
block in ../Watchdog/monitors.md).
"""
import argparse
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import archive
import board
import dedupe
import deepcheck
import emit
import extract
import judge
import llm
import normalize
import notify
import playbook
import recheck
import route
import shortlist
import sieve
import stale
import textstore
import util
import verdicts
from fetchers import imap_gmail, json_api, telegram_user, vault_feed

SGT = timezone(timedelta(hours=8))

def _vault_root():
    """Where the Obsidian vault is. OBS_VAULT_ROOT wins; then
    the usual folders. Never raises."""
    import os as _os
    for _c in (_os.environ.get("OBS_VAULT_ROOT"),
               os.path.expanduser("~/vault"),
               _os.path.expanduser("~/Documents/vault")):
        if _c and _os.path.isdir(_c):
            return _os.path.abspath(_c)
    return os.path.expanduser("~/vault")

VAULT_ROOT = _vault_root()
DATA_DIR = os.path.join(VAULT_ROOT, "Sync", "Opportunities")
SOURCES_PATH = os.path.join(DATA_DIR, "sources.md")
RULES_PATH = os.path.join(DATA_DIR, "rules.md")
PROFILE_PATH = os.path.join(DATA_DIR, "profile.md")
STATE_PATH = os.path.join(DATA_DIR, ".scout_state.json")
CANDIDATES_PATH = os.path.join(DATA_DIR, "candidates.jsonl")
LOG_PATH = os.path.join(DATA_DIR, ".scout.log")
# Phase 5: how many CONSECUTIVE failed attempts a single source needs
# before the watchdog integration below calls it out by name (matches
# the Watchdog's own error_grace_checks=3 default in monitors.md --
# proposal's own words: 'reusing the 3-consecutive-bad-checks debounce
# so it can't flap like the sync did').
FAILURE_STREAK_ALERT = 3
# Same bot, same group as the health watchdog — bot_token/chat_id live in
# its file and are never duplicated. thread_id is the scout's OWN, in its
# own file, so its topic can be set up independently (added 12 Sep 2026 at
# the user's request to split digests from watchdog heartbeats into a
# separate topic rather than a second bot — see notify.py's docstring).
WATCHDOG_TELEGRAM_PATH = os.path.join(VAULT_ROOT, "Sync", "Watchdog", ".telegram")
OPPORTUNITIES_TELEGRAM_PATH = os.path.join(DATA_DIR, ".telegram")

OPPORTUNITIES_ROOT = os.path.join(VAULT_ROOT, "Opportunities")
OPPORTUNITIES_PATH = os.path.join(OPPORTUNITIES_ROOT, "Opportunities.md")
WATCHLIST_PATH = os.path.join(OPPORTUNITIES_ROOT, "Watchlist.md")
NEEDS_REVIEW_PATH = os.path.join(OPPORTUNITIES_ROOT, "Needs Review.md")
ARCHIVE_ROOT = os.path.join(OPPORTUNITIES_ROOT, "Archive")

# scout v2 data files live beside candidates.jsonl, so a test that points
# CANDIDATES_PATH at a temp directory gets its own copies.
def data_path(name):
    return os.path.join(os.path.dirname(CANDIDATES_PATH), name)


def texts_path():
    return data_path("texts.jsonl")  # §4.3


def opp_path(name):
    """A file beside Opportunities.md (Phase 4: Shortlist.md, Shortlists/,
    Applications.md). Follows OPPORTUNITIES_PATH, so tests that move the
    tables move these too."""
    return os.path.join(os.path.dirname(OPPORTUNITIES_PATH), name)


def v2_paths():
    """Phase 4 data files (§4.1)."""
    return {"verdicts": data_path("verdicts.jsonl"), "learned": data_path("learned.json"),
            "queue": data_path(os.path.join("deepcheck", "queue.json")),
            "results": data_path(os.path.join("deepcheck", "results")),
            "shortlist": opp_path("Shortlist.md"), "history": opp_path("Shortlists"),
            "applications": opp_path("Applications.md")}

# Test injection for the v2 extraction step: callable(prompt) -> model
# text. None means the real provider (llm.call_provider).
EXTRACT_CALL_FN = None
# Test injection for the Phase 5 re-check: callable(url) -> bytes. None
# means the real network (util.http_get).
RECHECK_FETCH_FN = None

# Functions that mark this run's vault_feed lines as read; called once the records are saved.
FEED_COMMITS = []

FETCHERS = {
    "imap_gmail": imap_gmail.fetch,
    "json_api": json_api.fetch,
    "telegram_user": telegram_user.fetch,  # Phase 3, 2026-09-16
    # scout v2 Phase 6: a JSON-lines feed in the vault (the campus feed);
    # VAULT_ROOT is read at call time so tests can move it
    "vault_feed": lambda source_id, target: vault_feed.fetch(source_id, target, vault_root=VAULT_ROOT, defer=FEED_COMMITS),
    # rss, html are later phases — a sources.md row of one of those types
    # is loaded but simply can't run yet (see run_source).
}

SOURCES_COLUMNS = ["Enabled", "ID", "Type", "Target", "Cadence", "Notes"]


def load_sources(path=None):
    """Parses sources.md's registry table. Returns [] (not an exception) on
    a missing/malformed file or header mismatch — a corrupted config
    degrades to 'nothing enabled' rather than killing the run, per the
    proposal's config-parsing gotcha (§8.6). path defaults to the module
    global SOURCES_PATH, read at call time (not bound at def time) so
    tests can monkeypatch scout.SOURCES_PATH before calling."""
    if path is None:
        path = SOURCES_PATH
    rows = util.parse_table(util.extract_list_lines(path))
    if not rows or rows[0] != SOURCES_COLUMNS:
        return []
    sources = []
    for cells in rows[1:]:
        if len(cells) != len(SOURCES_COLUMNS):
            continue
        d = dict(zip(SOURCES_COLUMNS, cells))
        sources.append({
            "enabled": d["Enabled"].strip().lower() == "yes",
            "id": d["ID"].strip(),
            "type": d["Type"].strip(),
            "target": d["Target"].strip(),
            "cadence_seconds": util.parse_cadence(d["Cadence"]),
        })
    return sources


def load_rules(path=None):
    """Parses rules.md's hard-filter sections plus (Phase 2) the budget
    cap / delivery / provider sections. Missing sections default to inert-
    but-safe values — a bad edit must never silently kill the run (§8.6)
    nor silently spend LLM budget or push notifications (an absent budget
    cap defaults to 0, not unlimited)."""
    if path is None:
        path = RULES_PATH
    sections = util.parse_sections(path)

    budget_kv = util.parse_kv(sections.get("budget caps", []))
    delivery_kv = util.parse_kv(sections.get("delivery (phase 2)", []))
    provider_kv = util.parse_kv(sections.get("llm provider", []))

    def _int(kv, key, default):
        try:
            return int(kv.get(key, default))
        except (TypeError, ValueError):
            return default

    def _num(kv, key, default):
        v = kv.get(key)
        if v is None:
            return default
        try:
            return int(v)
        except ValueError:
            try:
                return float(v)
            except ValueError:
                return default

    # scout v2 §4.6: new sections. Every key has the proposal's value as
    # its default, so a missing section never breaks a run.
    pipeline_kv = util.parse_kv(sections.get("pipeline", []))

    def _bullets_or(name, default):
        if name not in sections:
            return list(default)
        return util.parse_bullets(sections[name])

    title_requirements = {}
    for line in _bullets_or("source title requirements", V2_DEFAULTS["source_title_requirements"]):
        if ":" in line:
            sid, pattern = line.split(":", 1)
            if sid.strip() and pattern.strip():
                title_requirements[sid.strip()] = pattern.strip()

    def _kv_section(name, defaults):
        kv = util.parse_kv(sections.get(name, []))
        out = {}
        for key, default in defaults.items():
            out[key] = _num(kv, key, default) if isinstance(default, (int, float)) else kv.get(key, default)
        return out

    return {
        "exclude_title_patterns": sieve.compile_patterns(
            util.parse_bullets(sections.get("exclude — title keywords", []))
        ),
        # Phase 5 amendment: company names that read like a recruitment agency
        "agency_name_patterns": sieve.compile_patterns(util.parse_bullets(sections.get("agency names", []))),
        "exclude_companies": util.parse_bullets(sections.get("exclude — companies", [])),
        "include_hint_patterns": sieve.compile_patterns(
            util.parse_bullets(sections.get("include — hint keywords", []))
        ),
        "budget": {
            "max_llm_items_per_run": _int(budget_kv, "max_llm_items_per_run", 0),
            "max_llm_calls_per_day": _int(budget_kv, "max_llm_calls_per_day", 0),
        },
        "delivery": {
            "score_threshold": _int(delivery_kv, "score_threshold", 60),
            "max_items_per_message": _int(delivery_kv, "max_items_per_message", 6),
            "max_pushes_per_day": _int(delivery_kv, "max_pushes_per_day", 3),
            "quiet_hours_start": delivery_kv.get("quiet_hours_start", "23:00"),
            "quiet_hours_end": delivery_kv.get("quiet_hours_end", "08:00"),
        },
        "llm_provider": provider_kv.get("provider", "none"),
        "pipeline": pipeline_kv.get("pipeline", "v1"),
        "model": pipeline_kv.get("model", "gemini-3.5-flash-lite"),
        "extract": {
            "max_chars_per_item": _int(pipeline_kv, "max_chars_per_item", 12000),
            "max_chars_per_call": _int(pipeline_kv, "max_chars_per_call", 45000),
            "max_items_per_call": _int(pipeline_kv, "max_items_per_call", 6),
        },
        "source_title_requirements": title_requirements,
        "trusted_sources": _bullets_or("trusted sources", V2_DEFAULTS["trusted_sources"]),
        "scam_patterns": _bullets_or("scam patterns", V2_DEFAULTS["scam_patterns"]),
        "scoring": _kv_section("scoring", V2_DEFAULTS["scoring"]),
        "shortlist": _kv_section("shortlist", V2_DEFAULTS["shortlist"]),
        "staleness": _kv_section("staleness", V2_DEFAULTS["staleness"]),
    }


V2_DEFAULTS = {
    "source_title_requirements": ["govtech_careersgov: intern|attachment|trainee|apprentice"],
    "trusted_sources": ["mycareersfuture", "govtech_careersgov", "campus_feed"],
    "scam_patterns": [
        "registration fee|training fee|deposit required",
        "commission[- ]only|commission[- ]based only",
        "recruit (your )?(friends|downline)",
        "send (us )?(your )?(nric|bank account|singpass)",
        "(telegram|whatsapp) (me|us) (only|to apply)",
    ],
    "scoring": {
        "kind_step": 6, "domain_step": 6, "skill_have": 4, "skill_learning": 2,
        "skill_missing": -3, "elig_eligible": 10, "elig_unclear": 0,
        "timing_fits": 15, "timing_clash": -8, "pay_reference_monthly_sgd": 1500,
        "pay_hours_per_month": 176, "pay_scale": 10, "pay_min_points": -30,
        "pay_max_points": 15, "location_free_km": 5, "location_power": 2,
        "location_coef": 0.09, "location_min_points": -20, "agency_penalty": -10,
        "company_prefer": 10, "company_unrecognised": -10, "company_missing": -15, "field_match": 0, "field_mismatch": -35, "trust_bonus": 5, "weak_flag": -25, "preview_only": -5,
        "deepcheck_verified": 5, "show_threshold": 55, "watch_threshold": 50,
        "shortlist_threshold": 65,
    },
    "shortlist": {
        "shortlist_weekday": "sun", "shortlist_size": 5, "deepcheck_size": 8,
        "urgent_score": 75, "urgent_deadline_days": 5, "urgent_window_days": 30,
        "max_urgent_per_day": 1, "max_urgent_per_week": 3,
    },
    "staleness": {
        "listed_source_gone_days": 4,
        "unlisted_source_max_age_days": 30,
        "repeat_reread_days": 14,
    },
}


def load_profile(path=None):
    """Plain-text profile passed into every LLM prompt (proposal §4.3's
    'scored against profile.md, which is passed in the prompt'). Reuses
    extract_list_lines() to strip frontmatter/comments — the LLM only
    needs the substantive lines, not YAML or editorial notes. Missing
    file degrades to an empty string (llm.py still runs, just scores
    against no stated preferences — better than crashing the run)."""
    if path is None:
        path = PROFILE_PATH
    return "\n".join(util.extract_list_lines(path))


def due(source, state, forced):
    if forced:
        return True
    last = state.get("sources", {}).get(source["id"], {}).get("last_attempt")
    if not last:
        return True
    try:
        elapsed = (datetime.now(SGT) - datetime.fromisoformat(last)).total_seconds()
    except ValueError:
        return True
    return elapsed >= source["cadence_seconds"]


def commit_feeds():
    """Marks the feed lines of this run as read. Call only after their records are saved: a run that stops
    earlier reads them again next time."""
    while FEED_COMMITS:
        FEED_COMMITS.pop(0)()


def run_source(source):
    """Returns (raw_items, error). Never raises — an unimplemented fetcher
    type or a fetch failure both degrade to a logged per-source error."""
    fn = FETCHERS.get(source["type"])
    if fn is None:
        return [], f"no fetcher implemented yet for type '{source['type']}'"
    try:
        return fn(source["id"], source["target"]), None
    except Exception as e:
        return [], f"{type(e).__name__}: {e}"


COMPACT_THRESHOLD_BYTES = 10 * 1024 * 1024


def compact_candidates_if_large(path=None, threshold=None):
    """candidates.jsonl is append-only and only the last line per
    canonical_key is ever read (see load_existing_by_key). When the file
    passes the threshold, rewrite it keeping exactly those last lines.
    Returns the number of records kept, or None if nothing was done.
    Best-effort: any error leaves the original file untouched."""
    if path is None:
        path = CANDIDATES_PATH
    if threshold is None:
        threshold = COMPACT_THRESHOLD_BYTES
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < threshold:
            return None
        latest = load_existing_by_key(path)
        if not latest:
            return None
        tmp = path + ".compact.tmp"
        with open(tmp, "w") as f:
            for rec in latest.values():
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        return len(latest)
    except Exception:
        return None


def load_existing_by_key(path=None):
    """Rebuilds the canonical_key -> latest-record-seen index from history.
    A corrupted line is skipped, never a crashed load — append-only files
    accumulate exactly this kind of risk over time. Later lines win on a
    repeated key, so this also doubles as the Phase 2 enrichment index:
    once an enriched version of a record is appended, it becomes the
    latest state for that key."""
    if path is None:
        path = CANDIDATES_PATH
    existing = {}
    if not os.path.isfile(path):
        return existing
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                existing[rec["canonical_key"]] = rec
            except Exception:
                continue
    return existing


def select_backlog(existing_by_key, rules, calls_used_today):
    """Picks which un-enriched records (llm_pass is None) get sent to
    llm.py this run, respecting both budget caps in rules.md: never more
    than max_llm_items_per_run items, and never enough items to push this
    run's call count over max_llm_calls_per_day (llm.py batches 8/call).
    Archived/dismissed records are never enriched — no point spending
    budget on something already filtered out or hand-dismissed. Sorted by
    prescore (falls back to 0) desc, then first_seen asc, so nothing
    genuinely promising waits behind older filler and nothing waits
    forever either. Over-budget items are simply left with llm_pass: None
    — picked up automatically next run (§4.3: 'never silently dropped')."""
    batch_size = llm.DEFAULT_BATCH_SIZE
    max_items = rules["budget"]["max_llm_items_per_run"]
    max_calls = rules["budget"]["max_llm_calls_per_day"]
    calls_remaining = max(0, max_calls - calls_used_today)
    items_allowed_by_calls = calls_remaining * batch_size
    cap = max(0, min(max_items, items_allowed_by_calls))
    if cap == 0:
        return []

    candidates = [
        r for r in existing_by_key.values()
        if r.get("llm_pass") is None and r.get("status") not in ("archived", "dismissed")
    ]
    candidates.sort(key=lambda r: (-r.get("_prescore", 0), r.get("first_seen", "")))
    return candidates[:cap]


def select_extract_backlog(existing_by_key, max_items):
    """scout v2 §4.4 backlog: records with facts null and fewer than two
    failed extraction attempts, not archived or dismissed; full-text
    records first, then most recently seen first."""
    if max_items <= 0:
        return []
    candidates = [
        r for r in existing_by_key.values()
        if ((r.get("facts") is None and int(r.get("extract_attempts") or 0) < extract.MAX_ATTEMPTS)
            or r.get("reextract"))   # agency tag amendment: re-read, keeping facts until then
        and r.get("status") not in ("archived", "dismissed")
    ]
    candidates.sort(key=lambda r: r.get("last_seen") or "", reverse=True)
    candidates.sort(key=lambda r: 0 if r.get("has_full_text") else 1)
    return candidates[:max_items]


def run_v2_extraction(existing_by_key, rules, calls_remaining, errors=None):
    """Phase 1 of scout v2: spend what is left of today's call budget on
    extracting facts from the backlog. Nothing is routed from these facts
    yet. Returns (updated_records, calls_made)."""
    provider = rules["llm_provider"]
    if provider == "none" or calls_remaining <= 0:
        return [], 0
    backlog = select_extract_backlog(existing_by_key, rules["budget"]["max_llm_items_per_run"])
    if not backlog:
        return [], 0
    # Work on copies: the MyCareersFuture detail fetch also rewrites the
    # v1 raw_text, which this step must not change.
    batch = [dict(r) for r in backlog]
    json_api.enrich_details(batch)
    texts = {}
    for rec, original in zip(batch, backlog):
        rec["raw_text"] = original.get("raw_text")
        known_deadline = rec.pop("_known_deadline", None)
        if known_deadline:
            rec["deadline"] = known_deadline  # used when the text itself states none (route._deadline)
        stored = textstore.get(rec["id"])
        if stored:
            texts[rec["id"]] = stored
        else:
            # A record from before Phase 1 with no stored text: extract
            # from its 1,200-character preview (the user's choice, 3 Dec 2026).
            texts[rec["id"]] = rec.get("raw_text") or ""
            rec["has_full_text"] = False
    out, calls = extract.extract(
        batch, texts, provider, settings=rules["extract"],
        max_calls=calls_remaining, _call_fn=EXTRACT_CALL_FN, errors=errors,
    )
    # Agency tag amendment: a flagged record is re-read once. New facts
    # replace the old; a failed re-read keeps what it had. Either way the
    # flag goes.
    before = {r["id"]: r for r in backlog if r.get("reextract")}
    for rec in out:
        old = before.get(rec["id"])
        if old is None:
            continue
        if rec.get("extract_pass") == old.get("extract_pass"):
            for k in ("facts", "extract_pass", "extract_attempts", "extract_flags"):
                rec[k] = old.get(k)
        rec.pop("reextract", None)
    return out, calls


# --------------------------------------------------------------- scout v2
# Phase 2 (§4.2, §4.5, §4.8): judge, route, board, persistence.

TRACKED_FIELDS = ("facts", "judge.verdict", "judge.score", "dest", "user_status", "listing.status", "dup_of",
                  "reextract")


def tracked_signature(rec):
    """§4.2: a candidates.jsonl line is appended only when a record is
    created or one of these changes."""
    j = rec.get("judge") or {}
    return json.dumps([rec.get("facts"), j.get("verdict"), j.get("score"), rec.get("dest"),
                       rec.get("user_status"), (rec.get("listing") or {}).get("status"),
                       rec.get("dup_of"), rec.get("posted_at"),
                       [s.get("url") for s in rec.get("sources") or []]] + ([True] if rec.get("reextract") else []), sort_keys=True)


def apply_seen(existing_by_key):
    """§4.2: each record's last_seen comes from .seen.json when present
    there (the later of the two, so a rollback never moves it back)."""
    seen = util.load_json(data_path(".seen.json"), default={})
    for rec in existing_by_key.values():
        ts = seen.get(rec.get("id"))
        if isinstance(ts, str) and ts > (rec.get("last_seen") or ""):
            rec["last_seen"] = ts


def write_seen(existing_by_key):
    util.atomic_write(data_path(".seen.json"), json.dumps(
        {r["id"]: r.get("last_seen") for r in existing_by_key.values() if r.get("id")}, sort_keys=True))


def load_v2_context(rules):
    """Everything the judge needs besides the records. No network."""
    pb = playbook.load(data_path("playbook.md"))
    pb["places"] = playbook.load_places(data_path("places.md"))
    learned = util.load_json(data_path("learned.json"), default={})
    listed = stale.listed_source_ids(load_sources())
    return pb, learned, listed


def prepare_v2(existing_by_key, rules, now, write):
    """Phase 4 inputs: the latest verdict per posting, learned.json rebuilt
    from them (written only when `write`), the playbook, listed sources and
    the shortlist's two-appearance snoozes. Returns
    (pb, learned, listed, latest, snoozes)."""
    paths = v2_paths()
    latest = verdicts.load_latest(paths["verdicts"])
    by_id = {r["id"]: r for r in existing_by_key.values()}
    learned = verdicts.compute_learned(by_id, latest)
    if write:
        verdicts.write_learned(paths["learned"], learned)
    pb, _file_learned, listed = load_v2_context(rules)
    snoozes = shortlist.history_snoozes(paths["history"], set(latest), now.date())
    return pb, learned, listed, latest, snoozes


def judge_all(existing_by_key, rules, pb, learned, listed_ids, now, latest=None, snoozes=None):
    """Judges and routes every record from stored facts. Pure apart from
    reading the text store. Returns (records, archive_reasons): records
    are copies carrying judge, dest, dup_of, listing and user_status.
    latest (Phase 4): {id: latest verdict line}; when given, user_status
    and snooze_until come from the verdicts (and snoozes)."""
    today = now.date()
    texts = textstore.load_all()
    checks = deepcheck.load_all(v2_paths()["results"])  # Phase 5
    records = [dict(r) for r in existing_by_key.values()]
    stale_by_id = {r["id"]: stale.stale_reason(r, listed_ids, rules["staleness"], now) for r in records}
    results = {}
    for rec in records:
        rec.setdefault("listing", {"status": "unknown", "checked_at": None})
        if rec["id"] in checks and (checks[rec["id"]].get("checked_at") or "") >= (rec.get("reposted_at") or ""):
            deepcheck.apply_to_record(rec, checks[rec["id"]])
        if latest is None:
            rec["user_status"] = route.user_status(rec)
        rec["_full_text"] = texts.get(rec["id"]) or rec.get("raw_text") or ""
        result = judge.judge(rec, pb, rules, learned, today)
        rec.pop("_full_text", None)
        results[rec["id"]] = result
        rec["judge"] = dict(result, judged_at=now.isoformat(timespec="seconds"),
                            playbook_hash=pb["playbook_hash"])
    if latest is not None:
        verdicts.apply_to_records(records, latest, today, snoozes)
    # Duplicates after judging: the primary is chosen by raw_score (Phase 3 amendment A).
    groupable = [r for r in records if r.get("facts") and r.get("status") != "archived"
                 and not stale_by_id[r["id"]]]
    dups = dedupe.assign(groupable, rules["trusted_sources"])
    reasons = {}
    for rec in records:
        rec["dup_of"] = dups.get(rec["id"])
        rec["dest"] = route.destination(rec, results[rec["id"]], rules["scoring"], today, stale_by_id[rec["id"]])
        if rec["dest"] == route.ARCHIVED:
            if (rec.get("listing") or {}).get("status") == "closed":
                reasons[rec["id"]] = "closed at the source"
            elif route.deadline_passed(rec, today):
                reasons[rec["id"]] = "deadline passed"
            else:
                reasons[rec["id"]] = stale_by_id[rec["id"]] or "archived"
    records.sort(key=lambda r: r["id"])
    return records, reasons


def run_recheck(existing_by_key, queue, sources, now, fetch=None):
    """Phase 5: re-check this week's queued postings natively (recheck.py).
    Sets listing on the stored records in place. Returns {id: status}."""
    by_id = {r["id"]: r for r in existing_by_key.values()}
    return recheck.run(by_id, queue, sources, now.isoformat(timespec="seconds"), fetch=fetch or RECHECK_FETCH_FN)


def write_v2(records, reasons, snapshot, pb, now, latest=None, notes=None):
    """Rebuild the three tables, write board.json and append changed
    records. Phase 4 (when latest is given): an `applied` verdict adds its
    row to Applications.md once; board.json carries the current shortlist.
    Returns (table counts, lines appended); notes (a list) gets one line
    per Applications.md row added or table not found."""
    paths = v2_paths()
    force = [pid for pid, line in (latest or {}).items() if line["verdict"] == "no"]
    counts = route.write_tables(records, {
        route.OPPORTUNITIES: OPPORTUNITIES_PATH,
        route.WATCHLIST: WATCHLIST_PATH,
        route.NEEDS_REVIEW: NEEDS_REVIEW_PATH,
    }, ARCHIVE_ROOT, now.date(), archive_reasons=reasons, force_remove=force)
    if latest is not None:
        for rec in records:
            if (latest.get(rec["id"]) or {}).get("verdict") == "applied":
                added = verdicts.append_application(paths["applications"], rec, now.date())
                if added and notes is not None:
                    notes.append(f"applications: added {rec['id']}")
                elif added is None and notes is not None:
                    notes.append("applications: no table found in Applications.md; row not added")
    sl = shortlist.board_entries(paths["shortlist"], records) if latest is not None else None
    board.write(data_path("board.json"), records, pb["playbook_hash"], now.isoformat(timespec="seconds"), sl)
    changed = [r for r in records if snapshot.get(r["canonical_key"]) != tracked_signature(r)]
    if changed:
        util.append_jsonl(CANDIDATES_PATH, changed)
    return counts, len(changed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--now", action="store_true", help="ignore cadence, fetch every enabled source")
    parser.add_argument("--dry-run", action="store_true", help="no network, no file writes, no LLM, no Telegram — print the plan")
    args = parser.parse_args(argv)

    sources = load_sources()
    enabled = [s for s in sources if s["enabled"]]

    if args.dry_run:
        rules = load_rules()
        print(f"DRY RUN: {len(sources)} source(s) configured, {len(enabled)} enabled. No network, no files touched.")
        for s in sources:
            flag = "enabled" if s["enabled"] else "disabled"
            print(f"  - {s['id']} ({s['type']}, {flag}, every {s['cadence_seconds']}s): {s['target']}")
        print(f"  LLM provider: {rules['llm_provider']}; budget {rules['budget']}")
        return 0

    if not enabled:
        print("OK: 0 sources enabled — nothing to do (flip a row to Enabled: yes in sources.md when ready).")
        return 0

    state = util.load_json(STATE_PATH, default={"sources": {}})
    state.setdefault("sources", {})
    # Drop state for sources that are no longer rows in sources.md (for
    # example the old combined gmail_alerts row, split on 2026-09-14).
    # Otherwise the dashboard lists a dead source as OK forever.
    configured_ids = {s["id"] for s in sources}
    for stale_id in [k for k in state["sources"] if k not in configured_ids]:
        del state["sources"][stale_id]
    rules = load_rules()
    llm.GEMINI_MODEL = rules["model"]
    textstore.configure(texts_path())
    compact_candidates_if_large()
    existing_by_key = load_existing_by_key()
    textstore.compact_if_large({r.get("id") for r in existing_by_key.values()})
    v2 = rules["pipeline"] == "v2"
    snapshot = {}
    if v2:
        apply_seen(existing_by_key)
        snapshot = {k: tracked_signature(r) for k, r in existing_by_key.items()}

    to_run = [s for s in enabled if due(s, state, args.now)]
    if not to_run:
        print(f"OK: 0 of {len(enabled)} enabled source(s) due this run.")
        return 0

    kept_records = []
    history_records = []
    outcomes = []
    now_iso = datetime.now(SGT).isoformat(timespec="seconds")

    for source in to_run:
        raw_items, error = run_source(source)
        entry = state["sources"].setdefault(source["id"], {})
        entry["last_attempt"] = now_iso
        if error:
            entry["last_error"] = error
            # Phase 5: streak of consecutive failures, reset the moment a
            # run succeeds -- the watchdog rollup below alerts once this
            # crosses FAILURE_STREAK_ALERT, same "don't flap on one bad
            # check" spirit as the Watchdog's own error_grace_checks.
            entry["consecutive_failures"] = entry.get("consecutive_failures", 0) + 1
            outcomes.append(f"{source['id']}: ERROR ({error})")
            continue
        entry["last_success"] = now_iso
        entry["consecutive_failures"] = 0
        entry.pop("last_error", None)

        records = [normalize.normalize(item) for item in raw_items]
        kept, history, stats = sieve.sieve(records, rules, existing_by_key)
        kept_records.extend(kept)
        if not v2:
            # under v2, write_v2() appends created and changed records (§4.2)
            history_records.extend(history)
        outcomes.append(
            f"{source['id']}: OK (fetched {len(raw_items)}, new {stats['new']}, "
            f"merged {stats['merged']}, filtered {stats['filtered']}, kept {stats['kept']})"
        )

    if history_records:
        util.append_jsonl(CANDIDATES_PATH, history_records)
    if kept_records and not v2:
        # Phase 1 behaviour preserved: a freshly-kept record is visible
        # immediately with score: null, before it's ever reached llm.py —
        # route_records() below moves it elsewhere once it's enriched,
        # this run or a later one.
        emit.upsert(OPPORTUNITIES_PATH, kept_records)
    if not v2:
        commit_feeds()

    # ---- Phase 2: LLM enrichment, budget-capped -------------------------
    llm_budget_state = state.get("llm_budget", {"date": None, "calls_today": 0})
    today = datetime.now(SGT).date().isoformat()
    if llm_budget_state.get("date") != today:
        llm_budget_state = {"date": today, "calls_today": 0, "v2_calls_today": 0}

    # Under v2 the old LLM step does not run; extraction gets the budget.
    backlog = [] if v2 else select_backlog(existing_by_key, rules, llm_budget_state["calls_today"])
    enriched_records = []
    if backlog:
        # 2026-09-14: for any backlog record with a source that has a real
        # job-details endpoint (currently just mycareersfuture), fetch its
        # full description (appended to raw_text) and, when the source
        # states one, its real structured deadline — deliberately done
        # here (the orchestrator), not inside llm.py, which proposal §4.0
        # forbids from fetching on its own. Scoped to just this run's
        # already budget-capped backlog, never every record fetch()
        # returns, so this can never turn into ~100 extra API calls a
        # cycle against an unofficial endpoint. See
        # fetchers/json_api.py's enrich_details() docstring.
        json_api.enrich_details(backlog)
        profile_text = load_profile()
        enriched_records = llm.enrich(backlog, profile_text, provider=rules["llm_provider"])
        calls_made = 0 if rules["llm_provider"] == "none" else math.ceil(len(backlog) / llm.DEFAULT_BATCH_SIZE)
        llm_budget_state["calls_today"] += calls_made
        for rec in enriched_records:
            # A source's own real deadline (stashed by enrich_details() as
            # _known_deadline) always wins over the LLM's guess — llm.enrich()
            # just unconditionally overwrote `deadline` with whatever the model
            # claimed (or None), so this has to happen AFTER that call, not
            # before it. util.append_jsonl() strips the leading-underscore key
            # before anything reaches candidates.jsonl.
            known_deadline = rec.pop("_known_deadline", None)
            if known_deadline:
                rec["deadline"] = known_deadline
            existing_by_key[rec["canonical_key"]] = rec
        util.append_jsonl(CANDIDATES_PATH, enriched_records)

    # ---- scout v2 Phase 1: extraction with what is left of the budget ----
    calls_left = max(0, rules["budget"]["max_llm_calls_per_day"] - llm_budget_state["calls_today"])
    extract_errors = []
    extracted, v2_calls = run_v2_extraction(existing_by_key, rules, calls_left, extract_errors)
    if extract_errors:
        state["extract_failures"] = state.get("extract_failures", 0) + 1
        state["extract_last_error"] = extract_errors[-1]
        outcomes.append(f"extract: model call failed ({extract_errors[-1]})")
    elif v2_calls:
        state["extract_failures"] = 0
        state["extract_last_error"] = None
    llm_budget_state["calls_today"] += v2_calls
    llm_budget_state["v2_calls_today"] = llm_budget_state.get("v2_calls_today", 0) + v2_calls
    if extracted:
        for rec in extracted:
            existing_by_key[rec["canonical_key"]] = rec
        if not v2:
            util.append_jsonl(CANDIDATES_PATH, extracted)
        ok_facts = sum(1 for r in extracted if r.get("facts") is not None)
        outcomes.append(f"extract: {ok_facts}/{len(extracted)} with facts ({v2_calls} call(s))")
    state["llm_budget"] = llm_budget_state

    # ---- scout v2 Phase 2: judge, route, board (pipeline: v2 only) -------
    if v2:
        now_dt = datetime.now(SGT)
        pb, learned, listed, latest, snoozes = prepare_v2(existing_by_key, rules, now_dt, write=True)
        v2_records, reasons = judge_all(existing_by_key, rules, pb, learned, listed, now_dt, latest, snoozes)
        p4 = v2_paths()
        queue = shortlist.load_queue(p4["queue"])
        if shortlist.due(queue, now_dt.date(), rules["shortlist"]["shortlist_weekday"]):
            queue = shortlist.build(v2_records, rules, now_dt, p4["queue"], p4["shortlist"], p4["history"])
            outcomes.append(f"shortlist: built {queue['week']} ({len(queue['top'])} of {len(queue['queue'])} queued)")
        # ---- scout v2 Phase 5: native re-check of the queued postings ----
        if queue.get("queue") and queue.get("week") == shortlist.iso_week(now_dt.date()):
            answered = run_recheck(existing_by_key, queue, sources, now_dt)
            if answered:
                closed = [i for i, st in answered.items() if st == "closed"]
                outcomes.append(f"recheck: {len(answered)} answered, {len(closed)} closed")
                v2_records, reasons = judge_all(existing_by_key, rules, pb, learned, listed, now_dt, latest, snoozes)
                if set(closed) & set(queue.get("top") or []) and not queue.get("sent_at"):
                    queue = shortlist.build(v2_records, rules, now_dt, p4["queue"], p4["shortlist"], p4["history"],
                                            refresh=True)
                    outcomes.append("shortlist: refreshed after the re-check")
        notes = []
        counts, appended = write_v2(v2_records, reasons, snapshot, pb, now_dt, latest, notes)
        write_seen(existing_by_key)
        commit_feeds()
        outcomes.append(
            f"v2: opportunities {counts['opportunities']}, watchlist {counts['watchlist']}, "
            f"needs review {counts['needs_review']} ({appended} record line(s) written)"
        )
        outcomes.extend(notes)

        # ---- scout v2 Phase 4: weekly shortlist message and urgent push ----
        creds = notify.load_credentials(WATCHDOG_TELEGRAM_PATH, OPPORTUNITIES_TELEGRAM_PATH)
        by_id = {r["id"]: r for r in v2_records}
        results = shortlist.results_count(p4["results"], queue.get("queue") or [])
        if notify.send_shortlist(queue, results, by_id, shortlist.counts(v2_records), shortlist.REPLY_LINE,
                                 rules, creds, now_dt):
            queue["sent_at"] = now_dt.isoformat(timespec="seconds")
            shortlist.write_queue(p4["queue"], queue)
            outcomes.append(f"shortlist: sent {queue['week']}")
        sent, state["v2_notify"] = notify.send_urgent(
            v2_records, rules, pb.get("availability"), creds, state.get("v2_notify", {}), now_dt,
            is_shown=lambda r: route.in_tables(r) and not verdicts.is_snoozed(r, now_dt.date()))
        if sent:
            outcomes.append(f"urgent: sent {sent[0]}")

    score_threshold = rules["delivery"]["score_threshold"]
    if enriched_records:
        route.route_records(enriched_records, {
            "opportunities": OPPORTUNITIES_PATH,
            "watchlist": WATCHLIST_PATH,
            "needs_review": NEEDS_REVIEW_PATH,
        }, score_threshold=score_threshold)

    # ---- Phase 2: Telegram digest + Watchlist roundup -------------------
    # Under v2 the per-run digest and the Sunday round-up are removed
    # (§4.9); the shortlist messages arrive in Phase 4.
    if not v2:
        creds = notify.load_credentials(WATCHDOG_TELEGRAM_PATH, OPPORTUNITIES_TELEGRAM_PATH)
        opportunities_this_run = [
            r for r in enriched_records
            if route.decide(r, score_threshold=score_threshold) == route.OPPORTUNITIES
        ]
        sent, digest_state = notify.build_and_send_digest(
            opportunities_this_run, rules, creds, state.get("digest", {})
        )
        state["digest"] = digest_state
        if sent:
            outcomes.append("digest: sent")

        watchlist_this_run = [
            r for r in enriched_records
            if route.decide(r, score_threshold=score_threshold) == route.WATCHLIST
        ]
        roundup_sent, digest_state2 = notify.watchlist_roundup(watchlist_this_run, state["digest"], creds=creds)
        state["digest"] = digest_state2
        if roundup_sent:
            outcomes.append("watchlist roundup: sent")

    # ---- Phase 5: watchdog health rollup ---------------------------------
    # A single flat field the Watchdog's existing declarative monitors.md
    # engine can scan via content_error_file/content_error_pattern -- no
    # watchdog.py code changes needed, reusing the exact pattern it
    # already uses for every other sync (proposal: "reusing the 3-
    # consecutive-bad-checks debounce"). Recomputed fresh from current
    # state on every run, so it self-clears the moment conditions recover
    # -- nothing here accumulates or needs separate clearing logic.
    alerts = []
    for sid, entry in state["sources"].items():
        streak = entry.get("consecutive_failures", 0)
        if streak >= FAILURE_STREAK_ALERT:
            alerts.append(f"{sid} has failed {streak}x in a row (last: {entry.get('last_error', '?')})")
    if state.get("extract_failures", 0) >= FAILURE_STREAK_ALERT:
        alerts.append(f"reading postings has failed {state['extract_failures']}x in a row "
                      f"(last: {state.get('extract_last_error') or '?'})")
    budget_cap = rules["budget"]["max_llm_calls_per_day"]
    # scout v2 Phase 1 (the user's choice, 3 Dec 2026): only the old path's
    # own calls count here. v2 extraction spending the leftover budget is
    # expected and must not raise a watchdog alert.
    v1_calls_today = llm_budget_state["calls_today"] - llm_budget_state.get("v2_calls_today", 0)
    if v2:
        # Under v2 extraction is the main path: alert when the cap is
        # reached while postings still wait for extraction.
        short = bool(budget_cap and llm_budget_state["calls_today"] >= budget_cap
                     and select_extract_backlog(existing_by_key, 1))
    else:
        short = bool(budget_cap and v1_calls_today >= budget_cap)
    if short:
        alerts.append(f"LLM daily budget exhausted ({llm_budget_state['calls_today']}/{budget_cap} calls today)")
    state["health_flag"] = ("ALERT: " + "; ".join(alerts)) if alerts else None
    # Proof-of-life for the orchestrator itself, decoupled from whether any
    # individual source succeeded (that's what health_flag is for) --
    # updates every time main() reaches this point, i.e. every run where
    # at least one source was due, matching canvas_sync.py's own
    # last_synced precedent but for a multi-source, multi-cadence script.
    state["last_run_completed"] = now_iso

    util.atomic_write(STATE_PATH, json.dumps(state, indent=2))

    # ---- Phase 5: archive sweep -------------------------------------------
    # Cheap and idempotent -- see archive.py's own docstring for why this
    # runs every real run rather than only monthly (only candidates.jsonl
    # rotation is pinned to a monthly cadence by the proposal, not this).
    archived_count = archive.sweep_expired(
        {
            "Opportunities": OPPORTUNITIES_PATH,
            "Watchlist": WATCHLIST_PATH,
            "Needs Review": NEEDS_REVIEW_PATH,
        },
        ARCHIVE_ROOT,
    )
    if archived_count:
        outcomes.append(f"archive: swept {archived_count} expired row(s)")

    ok_count = sum(1 for o in outcomes if ": OK" in o)
    # proposal §4.6 Phase 1: '.scout.log one line per source per run' --
    # one timestamped line per outcomes entry (per-source OK/ERROR, plus any
    # digest/roundup send notices appended above). A logging failure here
    # must never crash a real run, so it is best-effort like append_jsonl.
    try:
        util.append_lines(LOG_PATH, [f"{now_iso} {o}" for o in outcomes])
    except Exception:
        pass
    print(f"OK: {ok_count}/{len(to_run)} source(s) ran cleanly this pass ({'; '.join(outcomes)}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

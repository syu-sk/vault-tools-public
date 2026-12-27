"""
L1 — raw fetcher output -> the canonical record schema (proposal §4.1).
Deterministic, no network, no LLM.
"""
import hashlib
import re
from datetime import datetime, timedelta, timezone

import sanitize
import textstore

SGT = timezone(timedelta(hours=8))


def now_iso():
    # Timestamp rule, non-negotiable per proposal §4.1: ISO 8601, always
    # +08:00. .sync_state.json mixing UTC and local time is flagged there
    # as an easy 8-hour bug — do not repeat it here.
    return datetime.now(SGT).isoformat(timespec="seconds")


def normalize_key_component(s):
    """lowercase, strip punctuation and common legal/seniority suffixes —
    used to build canonical_key."""
    s = (s or "").lower()
    s = re.sub(r"[^\w\s]", " ", s)
    for suffix in (" pte ltd", " ltd", " limited", " inc", " llc", " pte"):
        s = s.replace(suffix, "")
    return re.sub(r"\s+", " ", s).strip()


def make_id(canonical_key):
    return hashlib.sha256(canonical_key.encode()).hexdigest()[:16]


def build_canonical_key(company, title, location):
    """proposal §4.1 defines canonical_key as company|title|location, but
    company/location are L3 (LLM-extracted) fields that don't exist yet for
    a fuzzy-text source at this point in the pipeline (L1 runs before L3;
    see §4.0's layer order) — flagged as an open design question in the
    proposal's implementation log rather than silently resolved here. This
    falls back to title-only when company/location are unknown, which is
    the common case for every source Phase 1 actually ships (Gmail alert
    subject lines, MyCareersFuture listings pre-enrichment)."""
    parts = [normalize_key_component(company), normalize_key_component(title), normalize_key_component(location)]
    joined = "|".join(p for p in parts if p)
    return joined or normalize_key_component(title)


# A channel marks a posting by editing one line in above it. Compared with only the
# letters of the line, so "**🔥 BUMPED 🔥**" is "bumped".
CLOSED_MARKERS = {"closed", "position closed", "filled", "position filled", "expired"}
REPEAT_MARKERS = {"bumped", "bump", "repost", "reposted"}


def split_marker(title, text):
    """(title, text, closed) without a leading marker line. The title becomes the
    next line that is not a marker; a text with nothing after the marker is left alone."""
    lines = (text or "").strip().splitlines()
    if not lines or lines[0].strip() != (title or "").strip():
        return title, text, False
    closed, i = False, 0
    while i < len(lines):
        words = " ".join(re.sub(r"[\W\d_]+", " ", lines[i]).lower().split())
        if words and words not in CLOSED_MARKERS | REPEAT_MARKERS:
            break
        closed = closed or words in CLOSED_MARKERS
        i += 1
    if i == 0 or i == len(lines):
        return title, text, False
    return lines[i].strip(), "\n".join(lines[i:]), closed


def normalize(raw):
    """raw: dict with at minimum {source_id, raw_title, raw_text,
    fetched_at}, optionally {url, company, location} when the source's own
    structure already labelled them (never paid for with an LLM call, per
    proposal §4.3). Returns one canonical record; type/role/deadline/
    eligibility/score/why stay null for L3 to fill in once llm.py exists
    (Phase 2) — Phase 1 emits rows with score: null by design."""
    # §11 Phase 4 review: sign-in tokens never reach storage
    raw = sanitize.clean_item(raw)
    full_text = raw.get("full_text")
    if full_text is None:
        full_text = raw.get("raw_text") or ""
    raw_title, full_text, closed = split_marker(raw.get("raw_title") or "", full_text)
    raw_text = split_marker(raw.get("raw_title") or "", raw.get("raw_text") or "")[1][:1200]
    canonical_key = build_canonical_key(raw.get("company"), raw_title, raw.get("location"))
    ts = raw.get("fetched_at") or now_iso()
    record = {
        "id": make_id(canonical_key),
        "canonical_key": canonical_key,
        "first_seen": ts,
        "last_seen": ts,
        # when the source says it was posted; None for sources that only list what is open
        "posted_at": min(raw["posted_at"], ts) if raw.get("posted_at") else None,
        "sources": [{"source_id": raw["source_id"], "url": raw.get("url"), "seen": ts}],
        "raw_title": raw_title,
        "raw_text": raw_text,
        "type": None,
        "company": raw.get("company"),
        "role": None,
        "location": raw.get("location"),
        "mode": None,
        "period": None,
        "salary": None,
        "deadline": None,
        "eligibility": None,
        "elig_conf": None,
        "score": None,
        "why": None,
        "flags": [],
        "status": "new",
        "llm_pass": None,
        # scout v2 §4.2 keys used from Phase 1 on
        "schema": 2,
        "has_full_text": bool(raw.get("has_full_text", True)),
        "facts": None,
        "extract_pass": None,
        "extract_attempts": 0,
        "extract_flags": [],
    }
    if closed:
        record["listing"] = {"status": "closed", "checked_at": ts, "by": "marker"}
    if not raw.get("url"):
        record["flags"].append("no_link")
    record["_full_text"] = full_text[:textstore.TEXT_CAP]  # stored by store_text() once merged
    return record


def store_text(record_id, full_text):
    """scout v2 §4.3: keep the complete text. A stored text that already begins with
    this one (a MyCareersFuture description appended by json_api.enrich_details) is
    kept rather than cut back to the search-result lines on the next fetch."""
    stored = textstore.get(record_id)
    if full_text and not (stored and stored.startswith(full_text)):
        textstore.put(record_id, full_text)


def _days_between(earlier, later):
    try:
        return (datetime.fromisoformat(later) - datetime.fromisoformat(earlier)).total_seconds() / 86400
    except (TypeError, ValueError):
        return 0


def _reread(record, new):
    """Treat the record as a new posting: its facts are extracted again. Verdicts
    are kept elsewhere by id, so a posting the user turned down stays down."""
    record.update(facts=None, extract_pass=None, extract_attempts=0, extract_flags=[], deadline=None,
                  listing={"status": "unknown", "checked_at": None}, raw_text=new["raw_text"],
                  has_full_text=new["has_full_text"], reposted_at=new["last_seen"])
    record.pop("reextract", None)
    record.pop("deepcheck", None)


def _ended(record, today):
    if (record.get("listing") or {}).get("status") == "closed":
        return True
    facts = record.get("facts") or {}
    d = facts.get("deadline") if facts.get("deadline") not in (None, "unknown") else record.get("deadline")
    return bool(d) and d[:10] < today


def merge(existing, new, reread_days=14):
    """Same canonical_key seen again. The same posting (same link) only bumps
    last_seen. A later posting with another link takes over the link and the text,
    and is read again when the old one had ended or was reread_days or more ago.
    An older posting still in the source's window changes nothing."""
    source = new["sources"][0]
    mine = next((s for s in existing["sources"] if s["source_id"] == source["source_id"]), None)
    text = new.pop("_full_text", "")
    dated = new.get("posted_at")
    before = (existing.get("posted_at") or existing.get("first_seen")) if dated else existing.get("last_seen")
    now = dated or new["last_seen"]
    existing["last_seen"] = new["last_seen"]
    if mine is None:
        existing["sources"].append(source)
        same = True
    elif source.get("url") or mine.get("url"):
        same = source.get("url") == mine.get("url")
    else:
        same = text.split() == textstore.get(existing["id"]).split()
    later = now > (before or "")
    if not same and not later:
        return existing
    if dated and later:
        existing["posted_at"] = dated
    if not same:
        if _ended(existing, new["last_seen"][:10]) or _days_between(before, now) >= reread_days or not source.get("url"):
            _reread(existing, new)
        mine.update(url=source.get("url"), seen=source["seen"])
    elif new.get("has_full_text") and not existing.get("has_full_text"):
        # scout v2: a record first seen as a preview gains full text when a
        # source later supplies it
        existing["has_full_text"] = True
    marker = (new.get("listing") or {}).get("status") == "closed"
    if marker and mine is not None:
        existing["listing"] = dict(new["listing"])
    elif same and mine is not None and (existing.get("listing") or {}).get("by") == "marker":
        existing["listing"] = {"status": "unknown", "checked_at": None}  # the channel took the mark off
    if mine is not None or not textstore.get(existing["id"]):
        store_text(existing["id"], text)
    return existing

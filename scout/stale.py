"""
Scout v2 staleness (proposal 2026-11-16-scout-v2 §4.8).

A source is "listed" when its fetcher returns the complete current listing
each time (json_api sources) and "unlisted" otherwise (email alerts,
Telegram, the campus feed). A listed-source record not seen for
listed_source_gone_days is stale ("no longer listed"). An unlisted-source
record older than unlisted_source_max_age_days since first_seen, with no
future deadline, is stale. Pure: the caller supplies `now`.
"""
from datetime import datetime

LISTED_TYPES = {"json_api"}


def listed_source_ids(sources):
    """sources: scout.load_sources() output -> ids of listed sources."""
    return {s["id"] for s in sources if s.get("type") in LISTED_TYPES}


def _parse(ts):
    try:
        return datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


def _future_deadline(record, now):
    facts = record.get("facts") or {}
    for d in (facts.get("deadline"), record.get("deadline")):
        if d and d != "unknown":
            try:
                if datetime.fromisoformat(d).date() >= now.date():
                    return True
            except ValueError:
                continue
    return False


def stale_reason(record, listed_ids, staleness, now):
    """Returns a short reason when the record is stale, else None."""
    source_ids = {s.get("source_id") for s in record.get("sources") or []}
    if source_ids & listed_ids:
        last = _parse(record.get("last_seen"))
        if last is None:
            return None
        days = (now - last).total_seconds() / 86400
        if days >= staleness["listed_source_gone_days"]:
            return f"no longer listed (last seen {int(days)} days ago)"
        return None
    first = _parse(record.get("posted_at") or record.get("first_seen"))
    if first is None:
        return None
    days = (now - first).total_seconds() / 86400
    if days > staleness["unlisted_source_max_age_days"] and not _future_deadline(record, now):
        return f"older than {staleness['unlisted_source_max_age_days']} days with no future deadline"
    return None

"""
Scout v2 native re-check (proposal 2026-11-16-scout-v2 §4.9, Phase 5). No AI.

For the postings in this week's deep-check queue:
  - MyCareersFuture: fetch the job by its uuid (GET /v2/jobs/<uuid>); a 404
    or a status other than open sets listing.status closed, an open status
    sets it open.
  - Greenhouse sources (a json_api source whose Target is on
    boards-api.greenhouse.io): absent from the current listing means
    closed, present means open.
  - Every other posting stays unknown and goes to the deep check.

A failed request changes nothing (the posting stays unknown, so the deep
check covers it; the next hourly run tries again). A posting is re-checked
once per queue: when its listing.checked_at is older than the queue's
built_at, or empty.
"""
import json
import re

import sanitize
import util
from fetchers import json_api

MCF = "mycareersfuture"
GREENHOUSE_HOST = "boards-api.greenhouse.io"


def mcf_status(url, fetch=None):
    """'open', 'closed', or None when unknown (no uuid, a failed request,
    no status in the reply)."""
    uid = json_api._mcf_uuid_from_url(url)
    if not uid:
        return None
    getter = fetch or util.http_get
    try:
        raw = getter(json_api.DETAIL_FETCHERS[MCF]["detail_url"](uid))
    except RuntimeError as e:
        return "closed" if re.match(r"HTTP 404\b", str(e)) else None
    except Exception:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    status = json_api._dig(data, ("status", "jobStatus")) if isinstance(data, dict) else None
    if not isinstance(status, str) or not status.strip():
        return None
    return "open" if status.strip().lower() == "open" else "closed"


def greenhouse_source_ids(sources):
    """{source_id: target} for json_api sources on Greenhouse's board API."""
    return {s["id"]: s["target"] for s in sources
            if s.get("type") == "json_api" and GREENHOUSE_HOST in (s.get("target") or "")}


def greenhouse_urls(source_id, target, fetch=None):
    """The cleaned URLs in a Greenhouse source's current listing, or None
    when the listing cannot be fetched."""
    try:
        items = json_api.fetch(source_id, target, _fetch_fn=fetch)
    except Exception:
        return None
    return {sanitize.clean_url(i["url"]) for i in items if i.get("url")}


def due(record, built_at):
    checked = (record.get("listing") or {}).get("checked_at")
    return not checked or checked < built_at


def run(records_by_id, queue, sources, now_iso, fetch=None):
    """Re-checks the queued postings that are due. Sets record["listing"]
    in place for each answered one. Returns {id: "open"|"closed"}."""
    built_at = queue.get("built_at") or ""
    greenhouse = greenhouse_source_ids(sources)
    listings = {}
    answered = {}
    for pid in queue.get("queue") or []:
        rec = records_by_id.get(pid)
        if rec is None or not due(rec, built_at):
            continue
        status = None
        for s in rec.get("sources") or []:
            sid = s.get("source_id")
            if sid == MCF:
                status = mcf_status(s.get("url"), fetch)
            elif sid in greenhouse:
                if sid not in listings:
                    listings[sid] = greenhouse_urls(sid, greenhouse[sid], fetch)
                if listings[sid] is not None:
                    status = "open" if sanitize.clean_url(s.get("url")) in listings[sid] else "closed"
            if status:
                break
        if status:
            rec["listing"] = {"status": status, "checked_at": now_iso}
            answered[pid] = status
    return answered

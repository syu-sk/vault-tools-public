"""
Scout v2 board (proposal 2026-11-16-scout-v2 §4.5): writes board.json,
the machine-readable current state the future dashboard reads. Contract
documented in Sync/Opportunities/DATA_CONTRACT.md.
"""
import json
import re

import judge as judge_mod
import route
import util

DESTS = ("opportunities", "watchlist", "needs_review", "hidden", "archived")


def build(records, playbook_hash, generated_at, shortlist=None):
    """shortlist (Phase 4): [{number, id, reasons}] for the current
    Shortlist.md; the dashboard matches entries to items by id."""
    items = []
    counts = {d: 0 for d in DESTS}
    for r in records:
        dest = r.get("dest")
        if dest in counts:
            counts[dest] += 1
        facts = r.get("facts") or {}
        j = r.get("judge") or {}
        link = (r.get("sources") or [{}])[0].get("url")
        # untrusted: only an http(s) link reaches the dashboard (audit 12 Dec 2026)
        if not (isinstance(link, str) and re.match(r"https?://", link.strip(), re.IGNORECASE)):
            link = None
        items.append({
            "id": r["id"],
            "kind": judge_mod.effective_facts(r)[0].get("kind"),
            "role": facts.get("role") or r.get("raw_title"),
            "company": facts.get("company") or r.get("company"),
            "link": link,
            "dest": dest,
            "verdict": j.get("verdict"),
            "score": j.get("score"),
            "raw_score": j.get("raw_score"),
            "components": j.get("components") or [],
            "facts": r.get("facts"),
            "listing": r.get("listing") or {"status": "unknown", "checked_at": None},
            "user_status": route.user_status(r),
            "first_seen": r.get("first_seen"),
            "last_seen": r.get("last_seen"),
        })
    items.sort(key=lambda i: (-i["raw_score"] if i["raw_score"] is not None else float("inf"), i["id"]))
    out = {"generated_at": generated_at, "playbook_hash": playbook_hash, "counts": counts, "items": items}
    if shortlist is not None:
        out["shortlist"] = shortlist
    return out


def write(path, records, playbook_hash, generated_at, shortlist=None):
    util.atomic_write(path, json.dumps(build(records, playbook_hash, generated_at, shortlist),
                                       ensure_ascii=False, indent=1))

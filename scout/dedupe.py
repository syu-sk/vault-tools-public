"""
Scout v2 duplicates (proposal 2026-11-16-scout-v2 §4.8).

After extraction, records sharing the same normalised company|role (from
their facts, via normalize.normalize_key_component) form a group. A group
never spans different kind values. The primary is the one with the
highest judge raw_score (Phase 3 amendment A); ties, and records not yet
judged, fall back to a trusted source first, then the earliest
first_seen. The others get dup_of.
"""
import judge as judge_mod
from normalize import normalize_key_component


def group_key(record):
    facts = record.get("facts") or {}
    company = normalize_key_component(facts.get("company") or record.get("company"))
    role = normalize_key_component(facts.get("role"))
    kind = judge_mod.effective_facts(record)[0].get("kind")
    if not (company and role and kind):
        return None
    return (kind, company, role)


def assign(records, trusted_sources):
    """records: the records eligible for grouping. Returns {id: dup_of id
    or None} for each of them."""
    trusted = set(trusted_sources or [])
    groups = {}
    for r in records:
        key = group_key(r)
        if key is not None:
            groups.setdefault(key, []).append(r)
    out = {r["id"]: None for r in records}
    for members in groups.values():
        if len(members) < 2:
            continue

        def rank(r):
            raw = (r.get("judge") or {}).get("raw_score")
            is_trusted = any(s.get("source_id") in trusted for s in r.get("sources") or [])
            return (-raw if raw is not None else float("inf"), 0 if is_trusted else 1,
                    r.get("first_seen") or "", r["id"])

        primary = min(members, key=rank)
        for r in members:
            if r is not primary:
                out[r["id"]] = primary["id"]
    return out

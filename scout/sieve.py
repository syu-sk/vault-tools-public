"""
L2 — dedupe, hard filters, prescore (proposal §4.3). Deterministic,
Python-only; nothing here calls an LLM. Budget-cap logic (max_llm_items_
per_run / max_llm_calls_per_day) belongs to Phase 2 once llm.py exists —
Phase 1 has nothing to cap.
"""
import re

from normalize import merge, store_text


def compile_patterns(keywords):
    """Each rules.md keyword line is compiled directly as a case-insensitive
    regex — plain words like 'senior' are valid regex as-is, and rules.md
    already documents that a line like '\\d+\\+ years' is meant literally as
    a pattern, not a literal string."""
    out = []
    for k in keywords:
        k = k.strip()
        if not k:
            continue
        try:
            out.append(re.compile(k, re.I))
        except re.error:
            continue  # a malformed pattern is skipped, not a crashed run
    return out


def matches_any(text, patterns):
    return any(p.search(text or "") for p in patterns)


def hard_filter(record, rules):
    """Returns (keep: bool, reason: str|None)."""
    if matches_any(record.get("raw_title"), rules["exclude_title_patterns"]):
        return False, "excluded title keyword"
    company = (record.get("company") or "").lower()
    if company and any(c.lower() in company for c in rules["exclude_companies"]):
        return False, "excluded company"
    if record.get("status") in ("dismissed", "archived"):
        return False, "already dismissed/archived"
    # scout v2 §4.6 "Source title requirements", applied from the cutover
    if rules.get("pipeline") == "v2":
        sources = record.get("sources") or []
        sid = sources[0].get("source_id") if sources else None
        pattern = (rules.get("source_title_requirements") or {}).get(sid)
        if pattern:
            try:
                if not re.search(pattern, record.get("raw_title") or "", re.I):
                    return False, "title does not meet the source's requirement"
            except re.error:
                pass
    return True, None


def prescore(record, rules):
    """Cheap keyword prescore (count of include-hint matches in title+text).
    NOT the LLM score field (stays null until Phase 2) — used only to order
    a run's kept items and, later, to prioritise the LLM budget cap."""
    text = f"{record.get('raw_title', '')} {record.get('raw_text', '')}"
    return sum(1 for p in rules["include_hint_patterns"] if p.search(text))


def dedupe_and_merge(new_records, existing_by_key, reread_days=14):
    """existing_by_key: {canonical_key: record}, mutated in place. Returns
    (fresh_records, merged_records) — fresh_records are the ones not
    already known by canonical_key; merged_records are existing records
    that just picked up a new source (their last_seen/sources changed, so
    they're worth a fresh candidates.jsonl history line too)."""
    fresh, merged_records = [], []
    for rec in new_records:
        key = rec["canonical_key"]
        if key in existing_by_key:
            merged_records.append(merge(existing_by_key[key], rec, reread_days))
        else:
            store_text(rec["id"], rec.pop("_full_text", ""))
            existing_by_key[key] = rec
            fresh.append(rec)
    return fresh, merged_records


def sieve(raw_records, rules, existing_by_key):
    """Full L2 pass: dedupe+merge against history, then hard-filter the
    genuinely new ones. A filtered record is marked status: archived rather
    than dropped outright. Returns (kept_records, history_records, stats):
      - kept_records: pass emit.upsert() with these (visible tables only).
      - history_records: fresh + merged records, all of which must be
        persisted to candidates.jsonl (§11.10 — the sieve marks, never
        deletes — everything ever seen stays in candidates.jsonl), whether
        or not they made it past the hard filter.
    """
    fresh, merged_records = dedupe_and_merge(
        raw_records, existing_by_key, (rules.get("staleness") or {}).get("repeat_reread_days", 14))
    kept, filtered = [], 0
    for rec in fresh:
        ok, _reason = hard_filter(rec, rules)
        if ok:
            rec["_prescore"] = prescore(rec, rules)
            kept.append(rec)
        else:
            rec["status"] = "archived"
            filtered += 1
    kept.sort(key=lambda r: r.get("_prescore", 0), reverse=True)
    history_records = fresh + merged_records
    stats = {"new": len(fresh), "merged": len(merged_records), "filtered": filtered, "kept": len(kept)}
    return kept, history_records, stats

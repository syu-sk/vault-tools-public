"""
Phase 2 routing — decides which of Opportunities.md / Watchlist.md /
Needs Review.md a record belongs in, and moves it there, removing it from
the other two if it used to live in one of them (a record's destination
can change run to run as enrichment resolves flags or the user's profile
changes).

Not named in the proposal's file list explicitly (§5 only names emit.py
among the L4 modules) — this is the implementation chat's own addition,
flagged as such, to keep emit.py itself a thin table-patcher and put the
actual "why does this record go here" decision somewhere it can be read
and tested on its own. It leans entirely on emit.py's upsert()/remove(),
never touches a file directly.

Routing rules, derived from §4.5's file descriptions and §4.3's
eligibility-confidence rule (not literally spelled out as an algorithm in
the proposal, since routing wasn't detailed to that level — flagged in
the implementation log):

  - Any flags present (needs_review, no_link, scam_suspect, ...) ->
    Needs Review.md. This matches §4.5's own description of that file
    ("LLM couldn't parse it, or flags present") and §4.6 Phase 4b's
    explicit statement that a bare no_link flag alone is meant to route
    there.
  - elig_conf low -> Needs Review.md regardless of score (already folded
    into flags by llm.py's validation, so this is really the same branch
    as above, kept here as an explicit second check in case a record
    reaches routing with that field set but no flag). A low-confidence
    GUESS is a genuinely riskier case than a clean "nothing stated".
  - eligibility unknown (and no other flags, and not low-confidence) ->
    routed by `score` against `score_threshold` instead of an automatic
    Needs Review. 2026-09-16 (the user's call, proposal §12 log): three live
    runs showed ~80% of real postings come back eligibility: unknown, by
    design (rules.md: "unknown: nothing stated -- never guessed") --
    that's mostly full-time-shaped listings that never state a year
    constraint at all, not internship postings that genuinely need
    triage. `score` already reflects the LLM's relevance judgment against
    the full profile (year included -- see llm.py's SYSTEM_PREAMBLE), so
    it's a better fallback signal than treating "unknown" itself as a red
    flag. the user's explicit caveat on adopting this: score_threshold is a
    single rules.md value, not an adaptive one -- revisit it periodically
    against real routing outcomes rather than treating 60 as permanently
    correct (see rules.md's own comment on this).
  - eligibility any_year -> Opportunities.md ("ACTIVE + Y1-eligible", §4.5
    — the user is Y1 now, so any_year is eligible today).
  - eligibility penultimate/final_year/grad -> Watchlist.md ("penultimate-
    only / future cycles", §4.5 — not actionable for a Y1 student yet).
  - anything else (score/eligibility still null — never enriched, e.g.
    SCOUT_LLM_PROVIDER=none) -> Needs Review.md is wrong (nothing failed),
    but Opportunities.md is also wrong (score: null there is Phase 1's own
    documented state, per §6's Phase 1 acceptance criterion) — such a
    record is left untouched, in whichever file it's already in, rather
    than routed at all. route_records() only decides for records that
    actually went through llm.py this run.
"""
import os

import emit

NEEDS_REVIEW = "needs_review"
OPPORTUNITIES = "opportunities"
WATCHLIST = "watchlist"

# Mirrors rules.md's own "Delivery (Phase 2)" default (scout.py's
# load_rules() falls back to the same 60 when the section/key is
# missing) -- used only when a caller doesn't pass an explicit
# score_threshold (e.g. a test, or a future tool run outside scout.py's
# main()). 2026-09-16: this value now double-duties as the routing bar
# for eligibility: unknown records, not just the Telegram digest bar --
# the user's explicit ask when this was decided: treat 60 as something to
# periodically re-check against real routing outcomes, not a fixed
# constant to set and forget.
DEFAULT_SCORE_THRESHOLD = 60


def decide(record, score_threshold=DEFAULT_SCORE_THRESHOLD):
    """Returns one of NEEDS_REVIEW/OPPORTUNITIES/WATCHLIST, or None if the
    record hasn't been through enrichment yet (llm_pass is still None) —
    meaning: don't route this one at all this run. score_threshold gates
    the eligibility: unknown fallback below — pass rules.md's actual
    configured value (rules["delivery"]["score_threshold"]) rather than
    relying on the module default wherever rules are already loaded."""
    if record.get("llm_pass") is None:
        return None
    if record.get("flags"):
        return NEEDS_REVIEW
    elig = record.get("eligibility")
    conf = record.get("elig_conf")
    if conf == "low":
        return NEEDS_REVIEW
    if elig in (None, "unknown"):
        # 2026-09-16: no longer an automatic Needs Review -- score is the
        # fallback signal for the common case of a posting that simply
        # never states a year constraint (see module docstring above).
        score = record.get("score")
        if isinstance(score, int) and not isinstance(score, bool) and score >= score_threshold:
            return OPPORTUNITIES
        return NEEDS_REVIEW
    if elig == "any_year":
        return OPPORTUNITIES
    if elig in ("penultimate", "final_year", "grad"):
        return WATCHLIST
    return NEEDS_REVIEW  # unrecognised value slipped past validation — surface it, never hide it


def route_records(records, paths, score_threshold=DEFAULT_SCORE_THRESHOLD):
    """records: enriched records (llm.py output) to (re-)route this run.
    paths: {"opportunities": path, "watchlist": path, "needs_review": path}.
    score_threshold: passed straight through to decide() -- callers that
    already loaded rules.md should pass rules["delivery"]["score_threshold"]
    rather than rely on the module default.
    For each record with a decided destination: upsert into that file,
    remove its id from the other two (a no-op if it was never there, and a
    no-op if the existing row there is Status: dismissed — emit.remove()
    already protects that). Records with no decision (not yet enriched)
    are left alone entirely."""
    by_destination = {OPPORTUNITIES: [], WATCHLIST: [], NEEDS_REVIEW: []}
    for rec in records:
        dest = decide(rec, score_threshold=score_threshold)
        if dest is not None:
            by_destination[dest].append(rec)

    all_dests = (OPPORTUNITIES, WATCHLIST, NEEDS_REVIEW)
    for dest in all_dests:
        recs = by_destination[dest]
        if recs:
            emit.upsert(paths[dest], recs)
        other_ids = [
            r["id"] for other in all_dests if other != dest for r in by_destination[other]
        ]
        # only the ids that landed in some OTHER destination this run need
        # removing from dest — a record whose destination didn't change
        # this run was never touched, so there's nothing to remove for it.
        if other_ids:
            emit.remove(paths[dest], other_ids)

    return {dest: [r["id"] for r in recs] for dest, recs in by_destination.items()}


# =========================================================================
# Scout v2 routing (proposal 2026-11-16-scout-v2 §4.5 Step 6). The v1
# functions above stay for rollback (§9: setting pipeline: v1 re-routes
# with the old rules).
# =========================================================================

import archive  # noqa: E402  (v2 only)
import judge as judge_mod  # noqa: E402

V2_TABLES = (OPPORTUNITIES, WATCHLIST, NEEDS_REVIEW)
HIDDEN = "hidden"
ARCHIVED = "archived"
TABLE_LABELS = {OPPORTUNITIES: "Opportunities", WATCHLIST: "Watchlist", NEEDS_REVIEW: "Needs Review"}


def _deadline(record):
    facts = judge_mod.effective_facts(record)[0]  # Phase 5: a checked deadline wins
    d = facts.get("deadline")
    if d and d != "unknown":
        return d
    return record.get("deadline")


def deadline_passed(record, today):
    d = _deadline(record)
    if not d:
        return False
    try:
        from datetime import date as _date
        return _date.fromisoformat(d[:10]) < today
    except ValueError:
        return False


def destination(record, result, scoring, today, stale=None):
    """§4.5 Step 6, in table order. result: judge.judge() output; stale:
    stale.stale_reason() output."""
    listing = (record.get("listing") or {}).get("status")
    if listing == "closed" or deadline_passed(record, today) or stale:
        return ARCHIVED
    verdict = result.get("verdict")
    if verdict == "blocked" or record.get("dup_of"):
        return HIDDEN
    if verdict == "quarantine" or "extract_failed" in (record.get("extract_flags") or []):
        return NEEDS_REVIEW
    # Phase 3 amendment A: thresholds compare the unclamped raw_score.
    score = result.get("raw_score", result.get("score"))
    if verdict == "not_yet" and score is not None and score >= scoring["watch_threshold"]:
        return WATCHLIST
    if verdict in ("eligible", "unclear") and score is not None and score >= scoring["show_threshold"]:
        return OPPORTUNITIES
    return HIDDEN


def user_status(record):
    if record.get("user_status"):
        return record["user_status"]
    return "dismissed" if record.get("status") == "dismissed" else "new"


def in_tables(record):
    """dest is one of the three tables and the user has not dismissed or
    applied (those are removed from the tables whatever the dest)."""
    return record.get("dest") in V2_TABLES and user_status(record) not in ("dismissed", "applied")


def row_record(record):
    """Adapter: a v2 record -> the keys emit.render_row reads."""
    facts = judge_mod.effective_facts(record)[0]
    j = record.get("judge") or {}
    return {
        "id": record["id"],
        "sources": record.get("sources") or [],
        "score": j.get("score"),
        "role": facts.get("role") or record.get("raw_title"),
        "company": facts.get("company") or record.get("company"),
        "type": facts.get("kind"),
        "salary": facts.get("pay_text"),
        "deadline": _deadline(record),
        "eligibility": facts.get("year_requirement"),
        "why": judge_mod.why_cell(j, facts) if j else None,
        "status": user_status(record),
        "first_seen": record.get("first_seen"),
    }


def write_tables(records, paths, archive_dir, today, archive_reasons=None, force_remove=()):
    """Rebuilds the three tables from v2 records (each carrying judge and
    dest). Rows of records whose dest is archived move to
    Archive/<YYYY-MM>.md with the reason in the Why cell; every other row
    not wanted in a table is removed. emit keeps Status: dismissed rows,
    except the ids in force_remove (Phase 4: postings whose latest verdict
    is "no", so the dismissal is on record). Returns {table: row count written}."""
    archive_reasons = archive_reasons or {}
    by_id = {r["id"]: r for r in records}
    wanted = {t: [r for r in records if r.get("dest") == t and in_tables(r)] for t in V2_TABLES}

    to_archive = []
    for t in V2_TABLES:
        rows, prefix = emit.parse_table(paths[t])
        if prefix is None:
            continue
        for row_id, row in rows.items():
            rec = by_id.get(row_id)
            if rec is not None and rec.get("dest") == ARCHIVED and row.get("Status") != "dismissed":
                row = dict(row)
                row["Why"] = archive_reasons.get(row_id) or "archived"
                to_archive.append((TABLE_LABELS[t], row_id, row))
    if to_archive:
        label_to_table = {v: k for k, v in TABLE_LABELS.items()}
        for label in {e[0] for e in to_archive}:
            emit.remove(paths[label_to_table[label]], [e[1] for e in to_archive if e[0] == label])
        archive.append_rows_with_reason(archive_dir, to_archive, today)

    counts = {}
    for t in V2_TABLES:
        emit.upsert(paths[t], [row_record(r) for r in wanted[t]])
        rows, prefix = emit.parse_table(paths[t])
        keep = {r["id"] for r in wanted[t]}
        emit.remove(paths[t], [i for i in rows if i not in keep])
        emit.remove(paths[t], [i for i in rows if i not in keep and i in set(force_remove)], force=True)
        rows, prefix = emit.parse_table(paths[t])
        if prefix is not None:
            emit.write_table(paths[t], rows, prefix, order=raw_score_order(wanted[t]))
        counts[t] = len(wanted[t])
    return counts


def raw_score_order(records):
    """Phase 3 amendment A: table rows run highest raw_score first, ties
    by id. Returns the ids in that order."""
    def key(r):
        raw = (r.get("judge") or {}).get("raw_score")
        return (-raw if raw is not None else float("inf"), r["id"])
    return [r["id"] for r in sorted(records, key=key)]

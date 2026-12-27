#!/usr/bin/env python3
"""
Opportunity Scout v2 command-line tool (proposal 2026-11-16-scout-v2 §4.9).

Subcommands (Phase 2, then Phase 4):
  playbook-check          list problems in playbook.md (exit 1 if any)
  rejudge [--report]      re-judge and re-route every record from stored
                          facts; no network, no model. Writes the tables,
                          board.json and changed records only when rules.md
                          says pipeline: v2; under v1 it only computes.
  explain <id>            facts, quotes, score components, destination
  calibration-sample      20 postings: the top 8, 8 nearest the show
                          threshold, 4 hidden with the highest scores
  verdict <n|id> <apply|applied|later|no> [--reason R] [--note TEXT]
                          record one verdict in verdicts.jsonl (the only
                          writer); n is a number in the current Shortlist.md.
                          It takes effect on the next run or rejudge.
  shortlist [--refresh]   build this week's shortlist (queue.json,
                          Shortlist.md, Shortlists/<week>.md) if there is
                          none yet, else re-render it; --refresh re-picks
                          the top from this week's queue. Prints it.
  deepcheck-queue         (Phase 5) print, as a JSON array, up to eight
                          postings of this week's queue that still need the
                          deep check: id, role, company, link, source and
                          which facts are missing
  deepcheck-ingest --file PATH
                          (Phase 5) validate deep-check results (a JSON
                          array, one object, or one object per line) and
                          store each valid one in deepcheck/results/<id>.json.
                          Exit 1 if any was rejected. Run rejudge and
                          shortlist --refresh after.
  sanitize-links          one-time cleanup (§11 Phase 4 review): clean every
                          URL in candidates.jsonl, texts.jsonl, Archive/*.md
                          and any other .md/.jsonl file under Opportunities/
                          or Sync/Opportunities/ holding a sign-in token. Only
                          URLs change. Prints counts only; run rejudge after.
  reextract-agency-tags [--dry-run]
                          agency tag amendment: flag live postings tagged as
                          from a recruitment agency that came from a LinkedIn
                          alert or name a preferred company, so the hourly run
                          re-reads them with the current prompt. No model call
                          here. --dry-run lists them and writes nothing.

  retry-failed [--dry-run]
                          (17 Dec 2026 small fix) queue live postings whose
                          extraction failed twice (no facts) for one more
                          read by the hourly run, through the same one-shot
                          reextract flag. --dry-run lists them only.

Finds the vault through scout.py's _vault_root(). Needs no Keychain, no
Telegram, no Gmail and no Gemini, so it also runs in a Cowork sandbox.

Run: python3 -B scout_cli.py <subcommand>
"""
import argparse
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import deepcheck  # noqa: E402
import judge  # noqa: E402
import playbook  # noqa: E402
import route  # noqa: E402
import sanitize  # noqa: E402
import scout  # noqa: E402
import shortlist  # noqa: E402
import textstore  # noqa: E402
import verdicts  # noqa: E402

_vault_root = scout._vault_root
DESTS = ("opportunities", "watchlist", "needs_review", "hidden", "archived")
QUOTE_FOR = {"kind": "kind_quote", "deadline": "deadline_quote", "year_requirement": "year_quote",
             "residency_requirement": "residency_quote", "experience_years_min": "experience_quote"}


def _context(now=None, write=False):
    """write: rebuild learned.json too (only when the caller will write,
    i.e. under pipeline v2)."""
    rules = scout.load_rules()
    textstore.configure(scout.texts_path())
    existing = scout.load_existing_by_key()
    scout.apply_seen(existing)
    now = now or datetime.now(scout.SGT)
    pb, learned, listed, latest, snoozes = scout.prepare_v2(existing, rules, now, write)
    records, reasons = scout.judge_all(existing, rules, pb, learned, listed, now, latest, snoozes)
    return rules, pb, existing, records, reasons, now, latest


def _table_paths():
    return [scout.OPPORTUNITIES_PATH, scout.WATCHLIST_PATH, scout.NEEDS_REVIEW_PATH]


def _migrate():
    """Phase 4 migration: dismissed table rows -> no verdicts (once)."""
    return verdicts.migrate_dismissed(_table_paths(), scout.v2_paths()["verdicts"],
                                      datetime.now(scout.SGT).isoformat(timespec="seconds"))


def _line(r):
    facts = r.get("facts") or {}
    j = r.get("judge") or {}
    score, raw = j.get("score"), j.get("raw_score")
    return (f"[{score if score is not None else '—':>3}, raw {raw if raw is not None else '—':>3}] {facts.get('kind') or '—'} | "
            f"{facts.get('role') or r.get('raw_title') or '—'} | {facts.get('company') or r.get('company') or '—'} | "
            f"{r.get('dest')} | {'; '.join(j.get('reasons') or []) or '—'}")


def _raw(r):
    """Phase 3 amendment A: rankings use the unclamped raw_score."""
    return r["judge"]["raw_score"]


def report(records, rules, pb, now, pipeline):
    out = [f"Rejudge report — {now.isoformat(timespec='seconds')}, pipeline {pipeline}, playbook {pb['playbook_hash']}"]
    counts = {d: sum(1 for r in records if r.get("dest") == d) for d in DESTS}
    out.append("Destinations: " + ", ".join(f"{d} {counts[d]}" for d in DESTS))
    shown = [r for r in records if route.in_tables(r)]
    out.append("Rows the tables would hold: " + ", ".join(
        f"{t} {sum(1 for r in shown if r['dest'] == t)}" for t in route.V2_TABLES))
    verdicts = {}
    for r in records:
        v = (r.get("judge") or {}).get("verdict")
        verdicts[v] = verdicts.get(v, 0) + 1
    out.append("Verdicts: " + ", ".join(f"{k} {v}" for k, v in sorted(verdicts.items(), key=lambda kv: str(kv[0]))))
    out.append("")
    out.append("Top 20 (Opportunities and Watchlist, by raw score):")
    top = sorted([r for r in shown if r["dest"] in ("opportunities", "watchlist")],
                 key=lambda r: (-_raw(r), r["id"]))[:20]
    for i, r in enumerate(top, 1):
        out.append(f"{i:2}. {_line(r)}")
    v1_hi = [r for r in records if isinstance(r.get("score"), int) and r["score"] >= 60]
    out.append("")
    out.append(f"Postings that scored 60 or more under v1: {len(v1_hi)}. Now: " + ", ".join(
        f"{d} {sum(1 for r in v1_hi if r.get('dest') == d)}" for d in DESTS))
    return "\n".join(out)


def cmd_playbook_check(args):
    problems = playbook.check(scout.data_path("playbook.md"))
    if not problems:
        print("OK: playbook.md has no problems.")
        return 0
    for p in problems:
        print(f"- {p}")
    print(f"{len(problems)} problem(s).")
    return 1


def cmd_rejudge(args):
    v2 = scout.load_rules()["pipeline"] == "v2"
    migrated = _migrate() if v2 else 0
    rules, pb, existing, records, reasons, now, latest = _context(write=v2)
    if v2:
        snapshot = {}
        for r in scout.load_existing_by_key().values():
            snapshot[r["canonical_key"]] = scout.tracked_signature(r)
        notes = []
        counts, appended = scout.write_v2(records, reasons, snapshot, pb, now, latest, notes)
        print(f"OK: rejudged {len(records)} records; tables: " +
              ", ".join(f"{k} {v}" for k, v in counts.items()) + f"; {appended} record line(s) written.")
        if migrated:
            print(f"Migrated {migrated} dismissed table row(s) to no verdicts.")
        for n in notes:
            print(n)
    else:
        print(f"OK: rejudged {len(records)} records. pipeline is {rules['pipeline']}: nothing written.")
    if args.report:
        print()
        print(report(records, rules, pb, now, rules["pipeline"]))
    return 0


def _find(records, ident):
    if ident.isdigit() and len(ident) <= 2:
        pid = shortlist.resolve_number(scout.v2_paths()["shortlist"], int(ident))
        if pid is None:
            return None
        ident = pid
    exact = [r for r in records if r["id"] == ident]
    if exact:
        return exact[0]
    pref = [r for r in records if r["id"].startswith(ident)]
    return pref[0] if len(pref) == 1 else None


def cmd_explain(args):
    rules, pb, existing, records, reasons, now, latest = _context()
    rec = _find(records, args.id)
    if rec is None:
        print(f"No posting with id {args.id!r}.")
        return 1
    facts = rec.get("facts")
    j = rec["judge"]
    link = (rec.get("sources") or [{}])[0].get("url")
    print(f"{rec['id']}  {rec.get('raw_title')}")
    print(f"link: {link or '—'}")
    print(f"sources: {', '.join(s.get('source_id', '?') for s in rec.get('sources') or [])}; "
          f"first seen {rec.get('first_seen')}; last seen {rec.get('last_seen')}; "
          f"full text: {rec.get('has_full_text')}")
    print(f"extraction: {rec.get('extract_pass') or 'not yet'}; attempts {rec.get('extract_attempts') or 0}; "
          f"flags {rec.get('extract_flags') or []}")
    print()
    if facts:
        print("Facts:")
        for k in sorted(facts):
            if k.endswith("_quote"):
                continue
            q = facts.get(QUOTE_FOR.get(k, ""))
            print(f"  {k}: {json.dumps(facts[k], ensure_ascii=False)}" + (f'   quote: "{q}"' if q else ""))
    else:
        print("Facts: none yet.")
    print()
    print(f"Verdict: {j['verdict']}   Score: {j['score']} (raw {j.get('raw_score')})")
    for c in j["components"]:
        print(f"  {c['points']:+4d}  {c['name']}: {c['detail']}")
    print(f"Reasons: {'; '.join(j['reasons']) or '—'}")
    print(f"Flags: {', '.join(j['flags']) or '—'}")
    dc = rec.get("deepcheck")
    if dc:
        checked = scout.judge.effective_facts(rec)[1]
        print(f"Deep check ({dc.get('checked_at')}): still open {dc.get('still_open')}; "
              f"overrides {', '.join(checked) or 'nothing'}; official link {dc.get('official_url') or '—'}")
    print(f"Duplicate of: {rec.get('dup_of') or '—'}   Listing: {(rec.get('listing') or {}).get('status')}   "
          f"User status: {rec.get('user_status')}" +
          (f" (snoozed until {rec['snooze_until']})" if rec.get("snooze_until") else ""))
    v = latest.get(rec["id"])
    if v:
        print(f"Latest verdict: {v['verdict']}" + (f" ({v['reason']})" if v.get("reason") else "") +
              f" on {v['ts'][:10]} via {v['via']}" + (f': "{v["note"]}"' if v.get("note") else ""))
    print(f"Destination: {rec['dest']}" + (f" ({reasons[rec['id']]})" if rec["id"] in reasons else "")
          + ("" if route.in_tables(rec) or rec["dest"] not in route.V2_TABLES else " (not shown: dismissed or applied)"))
    return 0


def calibration_sample(records, rules):
    """The top 8, the 8 nearest the show threshold, the 4 hidden with the
    highest scores, all by raw_score. Judged postings only; no posting
    appears twice."""
    judged = [r for r in records if (r.get("judge") or {}).get("raw_score") is not None]
    shown = sorted([r for r in judged if r.get("dest") in ("opportunities", "watchlist")],
                   key=lambda r: (-_raw(r), r["id"]))
    top = shown[:8]
    used = {r["id"] for r in top}
    threshold = rules["scoring"]["show_threshold"]
    near = sorted([r for r in judged if r["id"] not in used and r.get("dest") in ("opportunities", "watchlist", "hidden")],
                  key=lambda r: (abs(_raw(r) - threshold), -_raw(r), r["id"]))[:8]
    used |= {r["id"] for r in near}
    hidden = sorted([r for r in judged if r["id"] not in used and r.get("dest") == "hidden"],
                    key=lambda r: (-_raw(r), r["id"]))[:4]
    return top, near, hidden


def cmd_calibration_sample(args):
    rules, pb, existing, records, reasons, now, latest = _context()
    top, near, hidden = calibration_sample(records, rules)
    n = 0
    for title, group in (("Top 8", top), (f"8 nearest the show threshold ({rules['scoring']['show_threshold']})", near),
                         ("4 hidden with the highest scores", hidden)):
        print(f"## {title}")
        for r in group:
            n += 1
            link = (r.get("sources") or [{}])[0].get("url")
            print(f"{n:2}. {_line(r)}")
            print(f"    verdict {r['judge']['verdict']}; id {r['id']}; {link or 'no link'}")
        print()
    return 0


def cmd_verdict(args):
    """Validates and appends one verdict line. Never touches the tables."""
    target = args.target.strip()
    if target.isdigit() and len(target) <= 2:
        pid = shortlist.resolve_number(scout.v2_paths()["shortlist"], int(target))
        if pid is None:
            print(f"ERROR: no posting numbered {target} in the current Shortlist.md.")
            return 1
    else:
        pid = target
    existing = {r["id"]: r for r in scout.load_existing_by_key().values()}
    if pid not in existing:
        matches = [i for i in existing if i.startswith(pid)] if len(pid) >= 6 else []
        if len(matches) != 1:
            print(f"ERROR: no posting with id {pid!r}.")
            return 1
        pid = matches[0]
    try:
        line = verdicts.make_line(pid, args.verdict, args.reason, args.note, "cli")
    except verdicts.VerdictError as e:
        print(f"ERROR: {e}")
        return 1
    verdicts.append(scout.v2_paths()["verdicts"], line)
    rec = existing[pid]
    facts = rec.get("facts") or {}
    print(f"OK: recorded {line['verdict']}" + (f" ({line['reason']})" if line["reason"] else "") +
          f" for {pid} ({facts.get('role') or rec.get('raw_title')} — {facts.get('company') or rec.get('company') or '—'})."
          " It takes effect on the next run or rejudge.")
    return 0


def cmd_shortlist(args):
    rules = scout.load_rules()
    if rules["pipeline"] != "v2":
        print(f"ERROR: pipeline is {rules['pipeline']}; the shortlist needs pipeline: v2.")
        return 1
    _migrate()
    rules, pb, existing, records, reasons, now, latest = _context(write=True)
    p = scout.v2_paths()
    queue = shortlist.load_queue(p["queue"])
    week = shortlist.iso_week(now.date())
    if args.refresh or queue.get("week") != week:
        queue = shortlist.build(records, rules, now, p["queue"], p["shortlist"], p["history"], refresh=args.refresh)
    else:
        shortlist.write(p["shortlist"], p["history"], week,
                        shortlist.render(week, queue["built_at"], queue["top"], queue["queue"], records, now.date()))
    scout.board.write(scout.data_path("board.json"), records, pb["playbook_hash"], now.isoformat(timespec="seconds"),
                      shortlist.board_entries(p["shortlist"], records))
    with open(p["shortlist"], encoding="utf-8") as f:
        print(f.read())
    return 0


def cmd_deepcheck_queue(args):
    rules, pb, existing, records, reasons, now, latest = _context()
    p = scout.v2_paths()
    queue = shortlist.load_queue(p["queue"])
    week = shortlist.iso_week(now.date())
    if queue.get("week") != week:
        print(f"note: the queue is for {queue.get('week') or 'no week'}, not {week}", file=sys.stderr)
    items = deepcheck.queue_items(queue, {r["id"]: r for r in records}, deepcheck.load_all(p["results"]))
    print(json.dumps(items, ensure_ascii=False, indent=1))
    return 0


def cmd_deepcheck_ingest(args):
    try:
        objs = deepcheck.parse_file(args.file)
    except OSError as e:
        print(f"ERROR: cannot read {args.file}: {e.strerror}")
        return 1
    known = {r["id"] for r in scout.load_existing_by_key().values()}
    now = datetime.now(scout.SGT)
    results_dir = scout.v2_paths()["results"]
    stored = rejected = 0
    for n, obj in enumerate(objs, 1):
        label = obj.get("id") if isinstance(obj, dict) and isinstance(obj.get("id"), str) else f"item {n}"
        label = label if label in known else f"item {n}"
        try:
            result, warnings = deepcheck.validate(obj, known, now)
        except deepcheck.DeepCheckError as e:
            rejected += 1
            print(f"REJECTED {label}: {e}")
            continue
        deepcheck.store(results_dir, result)
        stored += 1
        print(f"OK {result['id']}: still open {result['still_open']}" +
              "".join(f"; {w}" for w in warnings))
    print(f"{stored} stored, {rejected} rejected. Next: scout_cli.py rejudge, then scout_cli.py shortlist --refresh.")
    return 1 if rejected or not objs else 0


def _token_roots():
    return [os.path.dirname(scout.OPPORTUNITIES_PATH), os.path.dirname(scout.CANDIDATES_PATH)]


def cmd_sanitize_links(args):
    changed = {}
    changed[scout.CANDIDATES_PATH] = sanitize.rewrite_jsonl(scout.CANDIDATES_PATH)
    changed[scout.texts_path()] = sanitize.rewrite_jsonl(scout.texts_path(), texts_store=True)
    if os.path.isdir(scout.ARCHIVE_ROOT):
        for name in sorted(os.listdir(scout.ARCHIVE_ROOT)):
            if name.endswith(".md"):
                path = os.path.join(scout.ARCHIVE_ROOT, name)
                changed[path] = sanitize.rewrite_text_file(path)
    for path in sorted(sanitize.count_in_tree(_token_roots())):
        if path in changed:
            continue
        if path.endswith(".jsonl"):
            changed[path] = sanitize.rewrite_jsonl(path)
        elif path.endswith(".md"):
            changed[path] = sanitize.rewrite_text_file(path)
    textstore.configure(textstore.PATH)  # drop any cached index
    for path, n in changed.items():
        if n:
            print(f"{os.path.relpath(path, scout.VAULT_ROOT)}: {n} line(s) changed")
    left = sanitize.count_in_tree(_token_roots())
    for path, n in sorted(left.items()):
        print(f"still holding a token: {os.path.relpath(path, scout.VAULT_ROOT)} ({n})")
    print(f"otpToken count: {sum(left.values())}")
    return 0


def reextract_targets(records, pb):
    """Agency tag amendment: live postings extraction tagged as from a
    recruitment agency that came from a LinkedIn alert or name a preferred
    company."""
    out = []
    for r in records:
        facts = r.get("facts") or {}
        if facts.get("poster") != "recruitment_agency":
            continue
        if r.get("dest") == "archived" or r.get("status") in ("archived", "dismissed"):
            continue
        first = (r.get("sources") or [{}])[0].get("source_id")
        company = facts.get("company") or r.get("company") or ""
        if first == "linkedin_alerts" or judge.first_company_match(pb.get("companies_prefer") or [], company):
            out.append(r)
    return sorted(out, key=lambda r: r["id"])


def cmd_reextract_agency_tags(args):
    rules, pb, existing, records, reasons, now, latest = _context()
    targets = reextract_targets(records, pb)
    for r in targets:
        company = (r.get("facts") or {}).get("company") or r.get("company") or "—"
        print(f"{r['id']}  {r.get('dest')}  {company} | {r.get('raw_title') or '—'}")
    if args.dry_run:
        print(f"{len(targets)} posting(s) would be queued for re-extraction (dry run: nothing written).")
        return 0
    for r in targets:
        r["reextract"] = True
    if targets:
        scout.util.append_jsonl(scout.CANDIDATES_PATH, targets)
    print(f"{len(targets)} postings queued for re-extraction; the hourly run re-reads them within "
          f"the daily budget (about {-(-len(targets) // 6)} calls).")
    return 0


def retry_failed_targets(records):
    """Live postings with no facts after two failed extraction attempts."""
    out = []
    for r in records:
        if r.get("facts") is not None or "extract_failed" not in (r.get("extract_flags") or []):
            continue
        if r.get("dest") == "archived" or r.get("status") in ("archived", "dismissed"):
            continue
        out.append(r)
    return sorted(out, key=lambda r: r["id"])


def cmd_retry_failed(args):
    rules, pb, existing, records, reasons, now, latest = _context()
    targets = retry_failed_targets(records)
    for r in targets:
        print(f"{r['id']}  {r.get('dest')}  {r.get('company') or '—'} | {r.get('raw_title') or '—'}")
    if args.dry_run:
        print(f"{len(targets)} posting(s) would be queued for one more extraction (dry run: nothing written).")
        return 0
    for r in targets:
        r["reextract"] = True
    if targets:
        scout.util.append_jsonl(scout.CANDIDATES_PATH, targets)
    print(f"{len(targets)} postings queued for one more extraction; the hourly run reads them within "
          f"the daily budget (about {-(-len(targets) // 6)} calls).")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("playbook-check")
    p = sub.add_parser("rejudge")
    p.add_argument("--report", action="store_true")
    p = sub.add_parser("explain")
    p.add_argument("id")
    sub.add_parser("calibration-sample")
    p = sub.add_parser("verdict")
    p.add_argument("target", help="shortlist number (1-5) or posting id")
    p.add_argument("verdict", choices=verdicts.VERDICTS)
    p.add_argument("--reason", choices=verdicts.REASONS)
    p.add_argument("--note")
    p = sub.add_parser("shortlist")
    p.add_argument("--refresh", action="store_true")
    sub.add_parser("deepcheck-queue")
    p = sub.add_parser("deepcheck-ingest")
    p.add_argument("--file", required=True)
    sub.add_parser("sanitize-links")
    p = sub.add_parser("reextract-agency-tags")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("retry-failed")
    p.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    return {
        "playbook-check": cmd_playbook_check,
        "rejudge": cmd_rejudge,
        "explain": cmd_explain,
        "calibration-sample": cmd_calibration_sample,
        "verdict": cmd_verdict,
        "shortlist": cmd_shortlist,
        "deepcheck-queue": cmd_deepcheck_queue,
        "deepcheck-ingest": cmd_deepcheck_ingest,
        "sanitize-links": cmd_sanitize_links,
        "reextract-agency-tags": cmd_reextract_agency_tags,
        "retry-failed": cmd_retry_failed,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())

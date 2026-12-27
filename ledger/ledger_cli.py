#!/usr/bin/env python3
"""ledger_cli.py: the only writer of VAULT/Ledger/ops.jsonl.

Proposal 2026-11-16-ledger-and-briefs §4.2. Subcommands:

  check                         verify the hash chain; rebuild items in memory and
                                compare with items.json (exit 1 on any difference)
  rebuild                       rewrite items.json and every generated page
  apply --file B [--dry-run]    validate and apply a batch of proposed operations
  add "<text>" --date D [...]   manual create by the user (level 1)
  undo <op_id>                  append the inverse of an operation
  done <item id> | skip <item id>
  changes [--since X] [--json]  operations since an op_id, ISO time or -Nd
  expand-timetable              class items from the timetable and calendar
  answer <qid> yes|no [--always] resolve a held question (--always writes a standing order)
  ack <key> | unack <key>       acknowledgements the brief does not repeat
  agenda [--from D --to D] [--json]  the merged agenda (D: today, +N, -N or YYYY-MM-DD)
  patterns [--propose] [--dry-run]   recurring Canvas deadlines
  exam-sheets                   regenerate Schedule/Exams.md

apply, add, done, skip and patterns --propose go through the policy (§4.5):
each operation is applied, held as a question in Ledger/held.json, or rejected.

Every command that changes state rewrites items.json and the generated
pages afterwards. Exit codes: 0 ok, 1 error or check failure, 2 ledger busy.

Run: /usr/local/bin/python3 -B ledger_cli.py <command>
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ledger  # noqa: E402
import policy  # noqa: E402
import views  # noqa: E402

BATCH_HELP = """\
Batch file format (JSON):
{
  "batch_id": "brief-2026-11-17T07:02",
  "proposed_by": "secretary",
  "operations": [
    {"type": "create",
     "item": {"kind": "event", "module": null, "title": "UHC closure", "date": "2026-11-18",
              "start": null, "end": null, "venue": "UHC", "obligation": "optional",
              "unknowns": ["start"]},
     "facts": ["Operational details are image-only"],
     "source": {"type": "email", "ref": "<[Key]>", "from_name": "University Health Centre",
                "from_kind": "university_office", "received": "2026-11-12T00:03:00+08:00"}},
    {"type": "update", "item_id": "3fa9c2d1e0b7", "fields": {"venue": "Hall A"},
     "source": {...}},
    {"type": "set_status", "item_id": "9b1e44a07c52", "status": "cancelled",
     "names": {"module": "BA1001", "session_type": "Tutorial", "date": "2026-11-09"},
     "reason": "Cancelled for Deepavali", "source": {...}},
    {"type": "add_fact", "item_id": "c07d5512aa31", "text": "Pens allowed ...", "source": {...}}
  ]
}
kind: class exam assessment deadline event admin holiday expected
status: active cancelled moved done skipped superseded
source.type: email manual timetable calendar canvas notes scout migration
source.from_kind (email): module_staff university_office student_group employer vendor system unknown
update fields: title date start end venue module obligation unknowns
Dates are YYYY-MM-DD, times HH:MM (24 h). Never invent a date, time or venue;
list what is missing in "unknowns". The source level is computed by the tool.
"""


def _print(obj) -> None:
    print(json.dumps(obj, indent=1, ensure_ascii=False))


def _write(lg: ledger.Ledger, make_specs, dry_run: bool = False):
    """Run make_specs(items) -> (specs, extra) under the lock and commit."""
    with lg.lock():
        text, ops = lg.load()
        items = ledger.replay(ops)
        specs, extra = make_specs(items)
        new_text, new_ops = lg.append(text, specs)
        all_items = ledger.replay(ledger.verify_chain(new_text)[0])
        if not dry_run and new_ops:
            lg.commit(new_text)
    return new_ops, all_items, extra


def cmd_check(lg, args) -> int:
    problems = lg.check()
    if problems:
        for p in problems:
            print(p)
        return 1
    _, ops = lg.load()
    print(f"ok: {len(ops)} operations, chain intact, items.json matches")
    return 0


def cmd_rebuild(lg, args) -> int:
    with lg.lock():
        text, ops = lg.load()
        lg.write_outputs(text, ops)
        for path, empty in ((lg.held_path, "[]\n"), (lg.acks_path, "{}\n"), (lg.orders_path, ledger.ORDERS_HEAD)):
            if not path.exists():
                ledger.atomic_write(path, empty)
    print(f"rebuilt from {len(ops)} operations")
    return 0


def _routed(lg: ledger.Ledger, make, dry_run: bool = False) -> dict:
    """make(items, ops, held, orders) -> (specs, questions, rejected). Applies the
    specs, records the questions and returns the §4.11 result."""
    with lg.lock():
        text, ops = lg.load()
        items = ledger.replay(ops)
        held = ledger.read_held(lg.held_path)
        orders = ledger.read_orders(lg.orders_path)
        specs, questions, rejected = make(items, ops, held, orders)
        new_text, new_ops = lg.append(text, specs)
        all_items = ledger.replay(ledger.verify_chain(new_text)[0])
        if not dry_run:
            if questions:
                ledger.atomic_write(lg.held_path, ledger.dump_json(held + questions))
            if new_ops:
                lg.commit(new_text)
    today = lg.today()
    return {
        "dry_run": dry_run,
        "applied": [{"op_id": None if dry_run else o["op_id"], "type": o["type"],
                     "item_id": o["item_id"], "summary": ledger.summarize(o, all_items)} for o in new_ops],
        "held": [{"question_id": q["id"], "text": q["text"], "options": q["options"],
                  "order_template": q.get("order_template")} for q in questions],
        "rejected": rejected,
        "clashes": ledger.clashes(all_items, today),
        "possible_duplicates": ledger.possible_duplicates(all_items, today),
    }


def _apply_batch(lg, batch: dict, actor: str, dry_run: bool) -> dict:
    def make(items, ops, held, orders):
        return lg.prepare(batch, items, actor, ops, held, orders)
    return _routed(lg, make, dry_run)


UNATTENDED_ENV = "VAULT_UNATTENDED"  # set by briefrun/brief_watch.py
INBOX_PAGE = Path("_CHATGPT") / "email_inbox.md"


def _bare_key(key: str) -> str:
    return key.strip().strip("<>")


def inbox_senders(vault: Path) -> dict:
    """{message key: (from_name, from_kind)} from the email inbox page. A key that
    appears in several entries keeps the weakest sender kind."""
    try:
        text = (Path(vault) / INBOX_PAGE).read_text(encoding="utf-8")
    except OSError:
        return {}
    out = {}
    for block in re.split(r"(?m)^(?=\[Header\]:)", text):
        m = re.search(r"(?m)^\[From\]:[ \t]*(.*)$", block)
        k = re.search(r"(?m)^\[Key\]:[ \t]*(.*)$", block)
        if not m or not k:
            continue
        name, _, kind = m.group(1).rpartition("|")
        sender = (name.strip(), kind.strip())
        for key in filter(None, map(_bare_key, k.group(1).split())):
            old = out.get(key)
            if old is None or (policy.level({"type": "email", "from_kind": sender[1]})
                               > policy.level({"type": "email", "from_kind": old[1]})):
                out[key] = sender
    return out


def bind_unattended(batch: dict, vault: Path) -> dict:
    """The batch of a run with no person present, with its sources checked: an
    email's sender comes from the inbox page, not from the batch, and any other
    claimed source (manual included) counts as notes. Weaker sources get their
    changes held as questions, so nothing is lost."""
    senders = inbox_senders(vault)
    ops = []
    for raw in batch.get("operations") or []:
        src = raw.get("source") if isinstance(raw, dict) else None
        if isinstance(src, dict):
            src = dict(src)
            if src.get("type") == "email":
                name, kind = senders.get(_bare_key(str(src.get("ref") or "")), (src.get("from_name"), "unknown"))
                src.update(from_name=name, from_kind=kind)
            elif src.get("type") in ledger.SOURCE_TYPES and src.get("type") != "scout":
                src["type"] = "notes"
            raw = dict(raw, source=src)
        ops.append(raw)
    return dict(batch, proposed_by="secretary", operations=ops)


def cmd_apply(lg, args) -> int:
    try:
        batch = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"error: cannot read batch file: {exc}", file=sys.stderr)
        return 1
    if not isinstance(batch, dict):
        print("error: batch file must be a JSON object", file=sys.stderr)
        return 1
    if os.environ.get(UNATTENDED_ENV):
        batch = bind_unattended(batch, lg.vault)
    actor = batch.get("proposed_by") or "secretary"
    if actor not in ledger.ACTORS:
        print(f"error: proposed_by {actor!r} is not one of {', '.join(ledger.ACTORS)}", file=sys.stderr)
        return 1
    _print(_apply_batch(lg, batch, actor, args.dry_run))
    return 0


def _manual_source(ref: str) -> dict:
    return {"type": "manual", "ref": ref, "from_name": "the user", "from_kind": None, "received": None}


def cmd_add(lg, args) -> int:
    item = {"kind": args.kind, "title": args.text, "date": args.date, "start": args.start,
            "end": args.end, "venue": args.venue, "module": args.module,
            "unknowns": args.unknown or []}
    if args.obligation:
        item["obligation"] = args.obligation
    batch = {"operations": [{"type": "create", "item": item, "facts": args.fact or [],
                             "source": _manual_source("ledger_cli.py add")}]}
    result = _apply_batch(lg, batch, "owner", False)
    _print(result)
    return 1 if result["rejected"] else 0


def _set_status(lg, item_id: str, status: str) -> int:
    batch = {"operations": [{"type": "set_status", "item_id": item_id, "status": status,
                             "source": _manual_source(f"ledger_cli.py {status}")}]}
    result = _apply_batch(lg, batch, "owner", False)
    _print(result)
    return 1 if result["rejected"] else 0


def cmd_done(lg, args) -> int:
    return _set_status(lg, args.item_id, "done")


def cmd_skip(lg, args) -> int:
    return _set_status(lg, args.item_id, "skipped")


def cmd_undo(lg, args) -> int:
    def make(items):
        _, ops = lg.load()
        spec = ledger.build_undo(ops, args.op_id)
        spec.update({"actor": "owner", "source": _manual_source("ledger_cli.py undo"),
                     "note": f"undo {args.op_id}"})
        return [spec], None
    new_ops, items, _ = _write(lg, make)
    op = new_ops[0]
    print(f"{op['op_id']}: {ledger.summarize(op, items)}")
    return 0


def cmd_expand(lg, args) -> int:
    def make(items):
        return ledger.expand_timetable_specs(lg.vault, items)
    new_ops, _, warnings = _write(lg, make)
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    created = sum(1 for o in new_ops if o["type"] == "create")
    print(f"{created} class items created, {len(new_ops) - created} cancelled for holidays")
    return 0


def _since_filter(ops: list[dict], since: str | None, now: _dt.datetime):
    """Index of the first op after `since`."""
    if not since:
        return 0
    if re.fullmatch(r"[0-9a-f]{12}", since):
        for i, o in enumerate(ops):
            if o["op_id"] == since:
                return i + 1
        raise ledger.LedgerError(f"no operation {since}")
    m = re.fullmatch(r"-(\d+)d", since)
    if m:
        cut = now - _dt.timedelta(days=int(m.group(1)))
    else:
        try:
            cut = _dt.datetime.fromisoformat(since)
        except ValueError:
            raise ledger.LedgerError(f"--since must be an op_id, an ISO time or -Nd, not {since!r}")
        if cut.tzinfo is None:
            cut = cut.replace(tzinfo=ledger.SGT)
    for i, o in enumerate(ops):
        if _dt.datetime.fromisoformat(o["ts"]) >= cut:
            return i
    return len(ops)


def changes(lg, since: str | None) -> dict:
    _, ops = lg.load()
    start = _since_filter(ops, since, lg._now())
    items = ledger.replay(ops)
    undone = ledger.effective_undone(ops)
    by_id = {o["op_id"]: o for o in ops}
    window = ops[start:]
    in_window = {o["op_id"] for o in window}

    def entry(o):
        return {"op_id": o["op_id"], "ts": o["ts"], "type": o["type"], "item_id": o["item_id"],
                "actor": o["actor"], "summary": ledger.summarize(o, items),
                "source": views.source_name(o.get("source")),
                "undo": f"ledger_cli.py undo {o['op_id']}"}

    applied = [entry(o) for o in window if o["type"] != "undo" and o["op_id"] not in undone]
    undone_list = []
    for target, by in undone.items():
        if by in in_window and target in by_id:
            e = entry(by_id[target])
            e["undone_by"] = by
            undone_list.append(e)
    held = []
    held_path = lg.dir / "held.json"
    if held_path.exists():
        try:
            cut_ts = window[0]["ts"] if window else None
            for q in json.loads(held_path.read_text(encoding="utf-8")) or []:
                if cut_ts is None or (q.get("asked") or "") >= cut_ts:
                    held.append(q)
        except (OSError, ValueError, TypeError):
            pass
    return {"since": since, "applied": applied, "held": held, "undone": undone_list}


def cmd_changes(lg, args) -> int:
    result = changes(lg, args.since)
    if args.json:
        _print(result)
        return 0
    for group in ("applied", "held", "undone"):
        rows = result[group]
        print(f"{group.capitalize()} ({len(rows)})")
        for r in rows:
            if group == "held":
                print(f"  {r.get('id')}: {r.get('text')}")
            else:
                extra = f" (undone by {r['undone_by']})" if group == "undone" else ""
                print(f"  {r['ts'][:16].replace('T', ' ')}  {r['op_id']}  {r['summary']} [{r['source']}]{extra}")
    return 0


def cmd_answer(lg, args) -> int:
    reply = args.reply
    with lg.lock():
        text, ops = lg.load()
        held = ledger.read_held(lg.held_path)
        q = next((x for x in held if x.get("id") == args.question_id), None)
        if q is None:
            raise ledger.LedgerError(f"no question {args.question_id}")
        if q.get("answered"):
            raise ledger.LedgerError(f"question {q['id']} was already answered {q['answered']}")
        template = q.get("order_template")
        if args.always and reply != "yes":
            raise ledger.LedgerError("--always goes only with yes")
        if args.always and not template:
            raise ledger.LedgerError(f"question {q['id']} has no standing-order template; answer without --always")
        pattern_q = bool(template) and template.get("kind") == "accept_pattern"
        message = f"{q['id']}: no; nothing changed"
        new_text = None
        if reply == "yes":
            spec = json.loads(json.dumps(q["op"]))
            spec["note"] = (spec.get("note") + "; " if spec.get("note") else "") + f"answer {q['id']}: yes"
            items = ledger.replay(ops)
            if spec["type"] == "create" and spec["item_id"] in items:
                spec["item_id"] = lg.new_id()
            new_text, new_ops = lg.append(text, [spec])
            all_items = ledger.replay(ledger.verify_chain(new_text)[0])
            message = f"{q['id']}: yes; {ledger.summarize(new_ops[0], all_items)} ({new_ops[0]['op_id']})"
            if (args.always or pattern_q) and template:
                existing = lg.orders_path.read_text(encoding="utf-8") if lg.orders_path.exists() else ledger.ORDERS_HEAD
                line = ledger.order_line(lg.today().isoformat(), template, q["id"])
                ledger.atomic_write(lg.orders_path, existing + line)
                message += f"; standing order {template['kind']} written"
        q["answered"] = reply
        q["answered_at"] = lg.now_iso()
        ledger.atomic_write(lg.held_path, ledger.dump_json(held))
        if new_text is not None:
            lg.commit(new_text)
    print(message)
    return 0


def cmd_ack(lg, args) -> int:
    with lg.lock():
        acks = ledger.read_acks(lg.acks_path)
        if args.key in acks:
            print(f"{args.key}: already acknowledged ({acks[args.key]})")
            return 0
        acks[args.key] = lg.now_iso()
        ledger.atomic_write(lg.acks_path, ledger.dump_json(acks))
    print(f"{args.key}: acknowledged")
    return 0


def cmd_unack(lg, args) -> int:
    with lg.lock():
        acks = ledger.read_acks(lg.acks_path)
        if args.key not in acks:
            print(f"{args.key}: was not acknowledged")
            return 0
        del acks[args.key]
        ledger.atomic_write(lg.acks_path, ledger.dump_json(acks))
    print(f"{args.key}: no longer acknowledged")
    return 0


def _day(value: str | None, today: _dt.date, default: int) -> _dt.date:
    if value is None:
        return today + _dt.timedelta(days=default)
    if value == "today":
        return today
    if re.fullmatch(r"[+-]\d+", value):
        return today + _dt.timedelta(days=int(value))
    if ledger.valid_date(value):
        return _dt.date.fromisoformat(value)
    raise ledger.LedgerError(f"date must be today, +N, -N or YYYY-MM-DD, not {value!r}")


def cmd_agenda(lg, args) -> int:
    _, ops = lg.load()
    items = ledger.replay(ops)
    today = lg.today()
    start, end = _day(args.from_, today, 0), _day(args.to, today, 7)
    days = ledger.build_agenda(lg.vault, items, ops, start, end)
    if args.json:
        _print(days)
        return 0
    for d in days:
        label = d["period"] or "no period"
        if d["week"] is not None:
            label += f", week {d['week']}"
        print(f"{d['date']} {_dt.date.fromisoformat(d['date']).strftime('%a')} ({label})")
        for e in d["entries"]:
            t = views.time_cell(e)
            flags = []
            if e["status"] != "active":
                flags.append(e["status"])
            if e.get("submitted") is not None:
                flags.append("submitted" if e["submitted"] else "not submitted")
            if e["unknowns"]:
                flags.append("not known: " + ", ".join(e["unknowns"]))
            venue = f" @ {e['venue']}" if e.get("venue") else ""
            extra = f" ({'; '.join(flags)})" if flags else ""
            title = e["title"] or ""
            if e.get("module") and not title.startswith(e["module"]):
                title = f"{e['module']} {title}"
            print(f"  {t:<20} [{e['kind']}] {title}{venue}{extra}")
    return 0


def cmd_patterns(lg, args) -> int:
    import patterns as pat

    def compute(items, orders):
        modules = ledger.semester_modules(lg.vault)
        rows, _ = ledger.read_timetable(lg.vault)
        return pat.plan(ledger.read_canvas(lg.vault, modules), items, rows, lg._now(), orders)

    if not args.propose:
        _, ops = lg.load()
        p = compute(ledger.replay(ops), ledger.read_orders(lg.orders_path))
        _print({"patterns": p["patterns"], "retired": p["retired"],
                "would_supersede": len(p["supersede"]), "would_propose": len(p["proposals"])})
        return 0
    info = {}

    def make(items, ops, held, orders):
        p = compute(items, orders)
        info.update(patterns=p["patterns"], retired=p["retired"])
        specs = p["supersede"] + p["proposals"]
        for s in specs:
            if s["item_id"] is None:
                s["item_id"] = lg.new_id()
        return lg.route([(s, s) for s in specs], items, ops, held, orders)

    result = _routed(lg, make, args.dry_run)
    result.update(info)
    _print(result)
    return 0


def cmd_exam_sheets(lg, args) -> int:
    with lg.lock():
        _, ops = lg.load()
        items = ledger.replay(ops)
        ledger.atomic_write(lg.vault / views.EXAMS, views.render_exams(items, ops, lg.today()))
    print(f"wrote {views.EXAMS}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ledger_cli.py", description="The vault ledger.")
    p.add_argument("--vault-root", type=Path, default=Path(ledger._vault_root()))
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="verify the chain and items.json")
    sub.add_parser("rebuild", help="rewrite items.json and the generated pages")
    a = sub.add_parser("apply", help="apply a batch of proposed operations",
                       epilog=BATCH_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--file", required=True)
    a.add_argument("--dry-run", action="store_true")
    d = sub.add_parser("add", help="manual create by the user (level 1)")
    d.add_argument("text")
    d.add_argument("--date", required=True, help="YYYY-MM-DD")
    d.add_argument("--start", help="HH:MM")
    d.add_argument("--end", help="HH:MM")
    d.add_argument("--venue")
    d.add_argument("--kind", default="event", choices=ledger.KINDS)
    d.add_argument("--module")
    d.add_argument("--obligation", choices=ledger.OBLIGATIONS,
                   help="default: required when --module is a timetable module, else optional")
    d.add_argument("--fact", action="append", help="a detail with no date of its own (repeatable)")
    d.add_argument("--unknown", action="append", choices=ledger.UNKNOWN_NAMES)
    u = sub.add_parser("undo", help="append the inverse of an operation")
    u.add_argument("op_id")
    for name in ("done", "skip"):
        s = sub.add_parser(name, help=f"mark an item {name}")
        s.add_argument("item_id")
    c = sub.add_parser("changes", help="operations since a point")
    c.add_argument("--since", help="op_id, ISO time, or -Nd")
    c.add_argument("--json", action="store_true")
    sub.add_parser("expand-timetable", help="class items from the timetable and calendar")
    q = sub.add_parser("answer", help="resolve a held question")
    q.add_argument("question_id")
    q.add_argument("reply", choices=("yes", "no"))
    q.add_argument("--always", action="store_true", help="also write the question's standing order")
    for name in ("ack", "unack"):
        k = sub.add_parser(name, help=f"{name} a key the brief should (not) repeat")
        k.add_argument("key")
    g = sub.add_parser("agenda", help="the merged agenda")
    g.add_argument("--from", dest="from_", help="today, +N, -N or YYYY-MM-DD (default today)")
    g.add_argument("--to", help="today, +N, -N or YYYY-MM-DD (default +7)")
    g.add_argument("--json", action="store_true")
    t = sub.add_parser("patterns", help="recurring Canvas deadlines")
    t.add_argument("--propose", action="store_true", help="propose expected items through the policy")
    t.add_argument("--dry-run", action="store_true")
    sub.add_parser("exam-sheets", help="regenerate Schedule/Exams.md")
    return p


COMMANDS = {
    "check": cmd_check, "rebuild": cmd_rebuild, "apply": cmd_apply, "add": cmd_add,
    "undo": cmd_undo, "done": cmd_done, "skip": cmd_skip, "changes": cmd_changes,
    "expand-timetable": cmd_expand, "answer": cmd_answer, "ack": cmd_ack, "unack": cmd_unack,
    "agenda": cmd_agenda, "patterns": cmd_patterns, "exam-sheets": cmd_exam_sheets,
}


def _join_since(argv: list[str]) -> list[str]:
    """Python 3.10's argparse reads `--since -7d` as two options; pass it
    as `--since=-7d` instead. The same for `--from -14` and `--to -1`, each
    keeping its own option name."""
    out, i = [], 0
    while i < len(argv):
        if argv[i] in ("--since", "--from", "--to") and i + 1 < len(argv) and argv[i + 1].startswith("-"):
            out.append(f"{argv[i]}={argv[i + 1]}")
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return out


def main(argv=None, lg=None) -> int:
    argv = _join_since(list(sys.argv[1:] if argv is None else argv))
    args = build_parser().parse_args(argv)
    lg = lg or ledger.Ledger(args.vault_root)
    try:
        return COMMANDS[args.command](lg, args)
    except ledger.LedgerBusy as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except ledger.LedgerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""study_cli.py — Study Engine v3 (proposal VAULT/Projects/Proposals/2026-11-16-study-engine-v3.md).

Commands: validate <module> · pick <module> [-n 5] [--archetype aNN] [--json] · log --file f.json ·
apply-attempt --file line.json · log-sheet <path> · readiness [<module>] [--json] ·
sheet <module> [-n 5] · export · stale <module>

Exit codes: 0 success, 1 validation problem (listed one per line), 2 usage.
Run: /usr/local/bin/python3 -B ~/vault-tools/study/study_cli.py <command> ...
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bank  # noqa: E402
import blueprint as bpmod  # noqa: E402
import check_answer  # noqa: E402
import mastery  # noqa: E402
import notes  # noqa: E402
import selection  # noqa: E402

SGT = mastery.SGT


class Problem(Exception):
    """A validation problem: printed one per line, exit code 1."""

    def __init__(self, lines):
        super().__init__("\n".join(lines))
        self.lines = list(lines)


def _vault_root() -> str:
    """Where the Obsidian vault is. OBS_VAULT_ROOT wins; then the Mac path. Never raises."""
    for c in (os.environ.get("OBS_VAULT_ROOT"), os.path.expanduser("~/vault")):
        if c and os.path.isdir(c):
            return os.path.abspath(c)
    return os.path.expanduser("~/vault")


def now_sgt() -> _dt.datetime:
    return _dt.datetime.now(SGT).replace(microsecond=0)


# ---------------------------------------------------------------- loading

class Module:
    def __init__(self, vault: Path, bp: bpmod.Blueprint, bp_errors: list[str], rep: bank.BankReport):
        self.vault, self.bp, self.bp_errors, self.rep = vault, bp, bp_errors, rep
        self.attempts = bank.load_attempts(bp)

    @property
    def qmap(self) -> dict[str, dict]:
        return {q["id"]: q for q in self.rep.questions if isinstance(q.get("id"), str)}


def load_module(vault: Path, code: str) -> Module:
    mods, dup = bpmod.find_modules(vault)
    path = mods.get(code)
    if path is None:
        raise Problem([f"no blueprint for module {code} (Study/<semester>/{code}/Blueprint.md)"] + dup)
    bp, errs = bpmod.load(path, vault)
    if bp is None:
        raise Problem(errs)
    errs = [e for e in dup if e.startswith(f"module code {code} ")] + errs
    return Module(vault, bp, errs, bank.validate(bp, vault))


def all_modules(vault: Path) -> list[Module]:
    mods, _dup = bpmod.find_modules(vault)
    out = []
    for code in sorted(mods):
        try:
            out.append(load_module(vault, code))
        except Problem:
            continue
    return out


# ---------------------------------------------------------------- outputs

def readiness_block(m: Module, today: _dt.date) -> dict:
    return mastery.readiness(m.bp, m.attempts, today)


def _fmt_day(iso: str | None) -> str:
    if not iso:
        return ""
    d = _dt.date.fromisoformat(iso)
    return f"{d.day} {d.strftime('%b')}"


def readiness_sentence(r: dict) -> str:
    prov = " (provisional blueprint)" if r["confidence"] == "low" else ""
    s = (f"**{r['readiness_pct']}%**{prov}, from {r['attempts']} attempt{'s' if r['attempts'] != 1 else ''} "
         f"covering {r['coverage']['tried']} of {r['coverage']['total']} question types.")
    s += f" Last practised {_fmt_day(r['last_attempt'])}." if r["last_attempt"] else " Not practised yet."
    return s


def _pct(x: float) -> str:
    return f"{x:g}%"


def write_readiness_md(m: Module, today: _dt.date, now: _dt.datetime) -> Path:
    r = readiness_block(m, today)
    lines = ["---", "type: study-readiness", f"module: {m.bp.module}", f"generated: {now.isoformat()}", "---",
             f"# {m.bp.module} — readiness", "", readiness_sentence(r), "",
             "| Question type | Basis | Marks share | Mastery | Marks at stake | Attempts |",
             "| --- | --- | --- | --- | --- | --- |"]
    for a in r["archetypes"]:
        mast = "not yet tried" if a["attempts"] == 0 else f"{round(a['mastery'] * 100)}%"
        lines.append(f"| {a['name']} | {a['basis']} | {_pct(a['share'])} | {mast} | "
                     f"{a['at_stake']:.1f} | {a['attempts']} |")
    p = m.bp.dir / "Readiness.md"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def export_path(vault: Path) -> Path:
    return Path(vault) / "Study" / "_export" / "study_v3.json"


def write_export(vault: Path, today: _dt.date, now: _dt.datetime) -> Path:
    mods = []
    for m in all_modules(vault):
        last = selection.last_attempts(m.attempts)
        qs = []
        for q in m.rep.live:
            d = bank.public(q)
            d["last_attempt"] = last[q["id"]].isoformat() if q["id"] in last else None
            qs.append(d)
        mods.append({"module": m.bp.module, "semester": m.bp.semester, "active": m.bp.active,
                     "blueprint": {"exam_format": m.bp.exam_format, "confidence": m.bp.confidence,
                                   "archetypes": [a.to_dict() for a in m.bp.archetypes]},
                     "questions": qs, "readiness": readiness_block(m, today)})
    p = export_path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"schema": 1, "generated_at": now.isoformat(), "modules": mods},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return p


def refresh(m: Module, today: _dt.date, now: _dt.datetime) -> None:
    m.attempts = bank.load_attempts(m.bp)
    write_readiness_md(m, today, now)
    write_export(m.vault, today, now)


# ---------------------------------------------------------------- logging

def module_of_question(vault: Path, qid: str) -> Module:
    mm = re.match(r"^([a-z0-9]+)-a\d{2}-\d{3}$", str(qid))
    if not mm:
        raise Problem([f"{qid}: not a question id"])
    mods, _ = bpmod.find_modules(vault)
    code = next((c for c in mods if c.lower() == mm.group(1)), None)
    if code is None:
        raise Problem([f"{qid}: no module {mm.group(1)}"])
    return load_module(vault, code)


def validate_attempts(vault: Path, items) -> list[tuple[Module, dict]]:
    if not isinstance(items, list) or not items:
        raise Problem(["the file must hold a non-empty list of attempts"])
    out, errs = [], []
    cache: dict[str, Module] = {}
    for i, a in enumerate(items, start=1):
        where = f"attempt {i}"
        if not isinstance(a, dict):
            errs.append(f"{where}: not an object")
            continue
        qid = a.get("question")
        try:
            code = str(qid).split("-")[0]
            m = cache.get(code) or module_of_question(vault, qid)
            cache[code] = m
        except Problem as p:
            errs.extend(f"{where}: {l}" for l in p.lines)
            continue
        q = m.qmap.get(qid)
        if q is None:
            errs.append(f"{where}: question {qid} does not exist")
            continue
        earned, avail = a.get("earned"), a.get("available")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (earned, avail)):
            errs.append(f"{where}: earned and available must be numbers")
            continue
        if avail != q["marks"]:
            errs.append(f"{where}: available is {avail}, the question has {q['marks']} marks")
        if not 0 <= earned <= avail:
            errs.append(f"{where}: earned must be between 0 and available")
        if a.get("archetype", q["archetype"]) != q["archetype"]:
            errs.append(f"{where}: archetype does not match the question")
        via = a.get("via")
        if via not in bank.VIA:
            errs.append(f"{where}: via must be one of {', '.join(bank.VIA)}")
        secs = a.get("seconds", 0)
        if not isinstance(secs, int) or isinstance(secs, bool) or not 0 <= secs <= 7200:
            errs.append(f"{where}: seconds must be a whole number from 0 to 7200")
        out.append((m, {"question": qid, "archetype": q["archetype"], "earned": earned, "available": avail,
                        "auto": bool(a.get("auto", False)), "seconds": secs, "via": via}))
    if errs:
        raise Problem(errs)
    return out


def log_attempts(vault: Path, items, now: _dt.datetime) -> int:
    pairs = validate_attempts(vault, items)
    groups: dict[str, tuple[Module, list]] = {}
    for m, a in pairs:
        groups.setdefault(m.bp.module, (m, []))[1].append({"ts": now.isoformat(), **a})
    for m, rows in groups.values():
        bank.append_attempts(m.bp, rows)
    for m, _ in groups.values():
        refresh(m, now.date(), now)
    return len(pairs)


def attempt_from_line(vault: Path, line: dict) -> dict:
    """A dashboard `attempt` line -> an attempt with the mark computed here (§4.8)."""
    if not isinstance(line, dict) or line.get("type") not in (None, "attempt"):
        raise Problem(["not an attempt line"])
    qid = line.get("question")
    m = module_of_question(vault, qid)
    q = m.qmap.get(qid)
    if q is None or q not in m.rep.live:
        raise Problem([f"question {qid} is not a live question"])
    has_r, has_t = "response" in line, "ticked" in line
    if q["type"] in bpmod.AUTO_TYPES:
        if not has_r or has_t:
            raise Problem([f"{qid}: an auto-checked question needs a response and no ticks"])
        earned, avail = check_answer.check(q, response=line["response"])
    else:
        if not has_t or has_r:
            raise Problem([f"{qid}: a self-marked question needs ticked criteria and no response"])
        try:
            earned, avail = check_answer.check(q, ticked=line["ticked"])
        except ValueError as exc:
            raise Problem([f"{qid}: {exc}"])
    return {"question": qid, "archetype": q["archetype"], "earned": earned, "available": avail,
            "auto": q["type"] in bpmod.AUTO_TYPES, "seconds": line.get("seconds", 0), "via": "dashboard"}


# ---------------------------------------------------------------- practice sheet

def _quote(text: str) -> list[str]:
    return [("> " + l) if l.strip() else ">" for l in str(text).splitlines()]


def _answer_text(q: dict) -> str:
    a = q.get("answer")
    if q["type"] == "matrix":
        return "; ".join(", ".join(r) for r in a)
    return str(a)


ANSWER_HINT = {
    "mcq": "Type the option letter.",
    "numeric": "Type a number or a fraction such as -3/2.",
    "matrix": "Type rows separated by ';' and entries by ',' (for example 1/3; 1).",
}


def render_sheet(m: Module, qs: list[dict], today: _dt.date) -> str:
    arch = m.bp.by_id()
    out = ["---", "type: study-practice", f"module: {m.bp.module}", f"date: {today.isoformat()}",
           f"questions: {json.dumps([q['id'] for q in qs])}", "---",
           f"# {m.bp.module} practice — {today.isoformat()}", "",
           "Answer under each question. Then open the solution: for questions without a hint, tick the "
           "criteria you met. Log it with `study_cli.py log-sheet <this file>`.", ""]
    for i, q in enumerate(qs, start=1):
        out += [f"## {i}. {arch[q['archetype']].name} ({q['marks']} marks)", "", str(q["prompt"]).strip(), ""]
        if q["type"] == "mcq":
            out += [f"- **{k}.** {v}" for k, v in q["options"].items()] + [""]
        if q["type"] in ANSWER_HINT:
            out += [f"*{ANSWER_HINT[q['type']]}*", ""]
        out += ["**Your answer:**", "", "", "> [!success]- Solution and mark scheme",
                f"> **Answer:** {_answer_text(q)}", ">"]
        out += _quote(str(q["solution"]).strip()) + [">"]
        out += [f"> - [ ] ({r['marks']}) {r['criterion']}" for r in q["rubric"]]
        out += [""]
    return "\n".join(out)


def write_sheet(m: Module, qs: list[dict], today: _dt.date) -> Path:
    d = m.vault / "Study" / "Practice"
    d.mkdir(parents=True, exist_ok=True)
    base = f"{today.isoformat()}-{m.bp.module}"
    p, k = d / f"{base}.md", 2
    while p.exists():
        p, k = d / f"{base}-{k}.md", k + 1
    p.write_text(render_sheet(m, qs, today), encoding="utf-8")
    return p


_TICK_RE = re.compile(r"^>\s*-\s*\[([ xX])\]\s*\((\d+)\)")


def read_sheet(vault: Path, path: Path) -> tuple[dict, list[dict]]:
    text = Path(path).read_text(encoding="utf-8")
    fm, body = notes.parse_frontmatter(text)
    if fm.get("type") != "study-practice":
        raise Problem([f"{path}: not a practice sheet"])
    if fm.get("logged"):
        raise Problem([f"{path}: already logged at {fm['logged']}"])
    ids = fm.get("questions")
    if not isinstance(ids, list):
        raise Problem([f"{path}: frontmatter has no questions list"])
    m = load_module(vault, str(fm.get("module", "")))
    blocks = re.split(r"^## (\d+)\. .*$", body, flags=re.M)
    by_num = {int(blocks[i]): blocks[i + 1] for i in range(1, len(blocks) - 1, 2)}
    items, errs = [], []
    for i, qid in enumerate(ids, start=1):
        q = m.qmap.get(qid)
        blk = by_num.get(i)
        if q is None or blk is None:
            errs.append(f"question {i} ({qid}): not found")
            continue
        typed = ""
        if "**Your answer:**" in blk:
            typed = blk.split("**Your answer:**", 1)[1].split("> [!success]-", 1)[0].strip()
        tick_lines = [l for l in blk.splitlines() if _TICK_RE.match(l)]
        ticked = [j for j, l in enumerate(tick_lines) if _TICK_RE.match(l).group(1) in "xX"]
        if q["type"] in bpmod.AUTO_TYPES:
            if not typed:
                continue
            resp = typed.split()[0].rstrip(".") if q["type"] == "mcq" else typed
            earned, avail = check_answer.check(q, response=resp)
            auto = True
        else:
            if not typed and not ticked:
                continue
            try:
                earned, avail = check_answer.check(q, ticked=ticked)
            except ValueError as exc:
                errs.append(f"question {i} ({qid}): {exc}")
                continue
            auto = False
        items.append({"question": qid, "archetype": q["archetype"], "earned": earned, "available": avail,
                      "auto": auto, "seconds": 0, "via": "sheet"})
    if errs:
        raise Problem(errs)
    return fm, items


def mark_sheet_logged(path: Path, now: _dt.datetime) -> None:
    text = Path(path).read_text(encoding="utf-8")
    text = text.replace("\n---\n", f"\nlogged: {now.isoformat()}\n---\n", 1)
    Path(path).write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- commands

def cmd_validate(vault, args, today, now):
    m = load_module(vault, args.module)
    probs = m.bp_errors + m.rep.errors
    for p in probs:
        print(p)
    n = len(m.rep.live)
    print(f"{n} live question{'s' if n != 1 else ''}")
    if m.rep.stale:
        print("recheck:")
        for qid, where, old, new in m.rep.stale:
            print(f"  {qid}  {where}  stored {old} now {new}")
    return 1 if probs else 0


def cmd_stale(vault, args, today, now):
    m = load_module(vault, args.module)
    for qid, where, old, new in m.rep.stale:
        print(f"{qid}  {where}  stored {old} now {new}")
    print(f"{len(m.rep.stale)} stale")
    return 0


def _picked(vault, module, n, archetype, today):
    m = load_module(vault, module)
    if m.bp_errors:
        raise Problem(m.bp_errors)
    return m, selection.pick(m.bp, m.rep.live, m.attempts, today, n=n, archetype=archetype)


def cmd_pick(vault, args, today, now):
    m, qs = _picked(vault, args.module, args.n, args.archetype, today)
    arch = m.bp.by_id()
    if args.json:
        print(json.dumps({"module": m.bp.module, "picked_at": now.isoformat(), "questions": [
            {"id": q["id"], "archetype": q["archetype"], "archetype_name": arch[q["archetype"]].name,
             "type": q["type"], "marks": q["marks"], "prompt": q["prompt"], "options": q.get("options")}
            for q in qs]}, ensure_ascii=False))
    else:
        for q in qs:
            print(f"{q['id']}  {arch[q['archetype']].name} ({q['marks']} marks, {q['type']})")
        print(f"{len(qs)} picked")
    return 0


def cmd_sheet(vault, args, today, now):
    m, qs = _picked(vault, args.module, args.n, None, today)
    if not qs:
        print("no questions to practise")
        return 0
    print(write_sheet(m, qs, today))
    return 0


def cmd_log(vault, args, today, now):
    try:
        items = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Problem([f"{args.file}: cannot read a JSON list ({exc.__class__.__name__})"])
    n = log_attempts(vault, items, now)
    print(f"logged {n} attempt(s)")
    return 0


def cmd_apply_attempt(vault, args, today, now):
    try:
        line = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Problem([f"{args.file}: cannot read JSON ({exc.__class__.__name__})"])
    a = attempt_from_line(vault, line)
    n = log_attempts(vault, [a], now)
    print(f"logged {n} attempt(s): {a['question']} {a['earned']}/{a['available']}")
    return 0


def cmd_log_sheet(vault, args, today, now):
    _fm, items = read_sheet(vault, Path(args.path))
    n = log_attempts(vault, items, now) if items else 0
    mark_sheet_logged(Path(args.path), now)
    print(f"logged {n} attempt(s)")
    return 0


def cmd_readiness(vault, args, today, now):
    mods = [load_module(vault, args.module)] if args.module else [m for m in all_modules(vault) if m.bp.active]
    blocks = [readiness_block(m, today) for m in mods]
    if args.json:
        print(json.dumps({"modules": blocks}, ensure_ascii=False))
        return 0
    if not blocks:
        print("Study: no active modules")
    for r in blocks:
        last = f", last practised {_fmt_day(r['last_attempt'])}" if r["last_attempt"] else ", not practised yet"
        prov = " (provisional blueprint)" if r["confidence"] == "low" else ""
        print(f"{r['module']} {r['readiness_pct']}%{prov} ({r['coverage']['tried']} of "
              f"{r['coverage']['total']} types tried){last}")
    return 0


def cmd_export(vault, args, today, now):
    for m in all_modules(vault):
        write_readiness_md(m, today, now)
    print(write_export(vault, today, now))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="study_cli.py", description="Study Engine v3")
    p.add_argument("--vault-root", type=Path, default=Path(_vault_root()))
    p.add_argument("--today", help=argparse.SUPPRESS)  # YYYY-MM-DD, for tests
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("validate"); s.add_argument("module")
    s = sub.add_parser("stale"); s.add_argument("module")
    s = sub.add_parser("pick"); s.add_argument("module"); s.add_argument("-n", type=int, default=5)
    s.add_argument("--archetype"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("sheet"); s.add_argument("module"); s.add_argument("-n", type=int, default=5)
    s = sub.add_parser("log"); s.add_argument("--file", required=True)
    s = sub.add_parser("apply-attempt"); s.add_argument("--file", required=True)
    s = sub.add_parser("log-sheet"); s.add_argument("path")
    s = sub.add_parser("readiness"); s.add_argument("module", nargs="?"); s.add_argument("--json", action="store_true")
    sub.add_parser("export")
    try:
        args = p.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    now = now_sgt()
    if args.today:
        try:
            d = _dt.date.fromisoformat(args.today)
        except ValueError:
            print("--today must be YYYY-MM-DD")
            return 2
        now = _dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=SGT)
    today = now.date()
    if getattr(args, "n", 1) is not None and getattr(args, "n", 1) < 1:
        print("-n must be at least 1")
        return 2
    cmd = {"validate": cmd_validate, "stale": cmd_stale, "pick": cmd_pick, "sheet": cmd_sheet,
           "log": cmd_log, "apply-attempt": cmd_apply_attempt, "log-sheet": cmd_log_sheet,
           "readiness": cmd_readiness, "export": cmd_export}[args.command]
    try:
        return cmd(Path(args.vault_root), args, today, now)
    except Problem as pr:
        for l in pr.lines:
            print(l)
        return 1


if __name__ == "__main__":
    sys.exit(main())

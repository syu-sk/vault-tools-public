"""bank.py — question bank and attempts of a module (Study Engine v3, proposal §4.2, §4.3, §4.8)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import blueprint as bpmod
import check_answer
import notes

_QID_RE = re.compile(r"^([a-z0-9]+)-(a\d{2})-(\d{3})$")
VIA = ("dashboard", "sheet", "marking-session")


@dataclass
class BankReport:
    questions: list[dict] = field(default_factory=list)   # every parsed question
    live: list[dict] = field(default_factory=list)        # servable
    errors: list[str] = field(default_factory=list)
    stale: list[tuple[str, str, str, str]] = field(default_factory=list)  # (id, note#section, stored, now)


def load_questions(module_dir: Path) -> tuple[list[dict], list[str]]:
    qs, errs = [], []
    bank = Path(module_dir) / "Bank"
    if not bank.is_dir():
        return qs, errs
    for p in sorted(bank.glob("*.jsonl")):
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                q = json.loads(line)
                if not isinstance(q, dict):
                    raise ValueError("not an object")
            except ValueError as exc:
                errs.append(f"Bank/{p.name} line {n}: not valid JSON ({exc})")
                continue
            q["_file"] = p.name
            qs.append(q)
    return qs, errs


def _question_problems(q: dict, bp: bpmod.Blueprint) -> list[str]:
    e = []
    arch = bp.by_id().get(q.get("archetype"))
    m = _QID_RE.match(str(q.get("id", "")))
    if not m:
        e.append("id must be <module>-<archetype>-<three digits>")
    elif m.group(1) != bp.module.lower() or m.group(2) != q.get("archetype"):
        e.append("id does not match the module and archetype")
    if arch is None:
        e.append(f"unknown archetype {q.get('archetype')!r}")
    elif not arch.examined:
        e.append(f"archetype {arch.id} is not examined")
    if q.get("_file") and q.get("archetype") and q["_file"] != f"{q['archetype']}.jsonl":
        e.append(f"is in Bank/{q['_file']}, not Bank/{q['archetype']}.jsonl")
    t = q.get("type")
    if t not in bpmod.TYPES:
        e.append(f"unknown type {t!r}")
    marks = q.get("marks")
    if not isinstance(marks, int) or isinstance(marks, bool) or marks <= 0:
        e.append("marks must be a positive integer")
    if not str(q.get("prompt", "")).strip():
        e.append("prompt is empty")
    if not str(q.get("solution", "")).strip():
        e.append("solution is empty")
    rubric = q.get("rubric")
    if not isinstance(rubric, list) or not rubric:
        e.append("rubric is empty")
    else:
        try:
            if any(not str(r["criterion"]).strip() for r in rubric):
                e.append("a rubric criterion is empty")
            if sum(int(r["marks"]) for r in rubric) != marks:
                e.append("rubric marks do not add up to the question's marks")
        except (KeyError, TypeError, ValueError):
            e.append("rubric entries need marks and criterion")
    if q.get("difficulty") not in (1, 2, 3):
        e.append("difficulty must be 1, 2 or 3")
    if q.get("origin") != "generated":
        e.append("origin must be 'generated' (past-paper questions are never stored in a bank)")
    if not isinstance(q.get("modelled_on", []), list):
        e.append("modelled_on must be a list")
    v = q.get("verified")
    if not isinstance(v, dict) or not all(str(v.get(k, "")).strip() for k in ("method", "by", "at")):
        e.append("no verified block (method, by, at)")
    if q.get("status") not in ("live", "retired"):
        e.append("status must be live or retired")
    srcs = q.get("sources")
    if not isinstance(srcs, list) or not srcs or not all(
            isinstance(s, dict) and s.get("note") and s.get("section") and s.get("hash") for s in srcs):
        e.append("sources must list note, section and hash")
    ans = q.get("answer")
    if t == "mcq":
        opts = q.get("options")
        if not isinstance(opts, dict) or len(opts) < 2:
            e.append("mcq needs options")
        elif ans not in opts:
            e.append("mcq answer is not among the options")
    elif t == "numeric":
        if check_answer.parse_number(ans) is None:
            e.append("numeric answer must be a number")
        tol = q.get("tolerance")
        if tol is not None and (not isinstance(tol, (int, float)) or isinstance(tol, bool) or tol < 0):
            e.append("tolerance must be a number of at least 0")
    elif t == "matrix":
        if (not isinstance(ans, list) or not ans
                or not all(isinstance(r, list) and r and len(r) == len(ans[0]) for r in ans)
                or not all(isinstance(x, str) and check_answer.parse_number(x) is not None
                           for r in ans for x in r)):
            e.append("matrix answer must be rows of equal length holding fractions as strings")
    elif t in bpmod.TYPES:
        if not str(ans or "").strip():
            e.append("model answer is empty")
    return e


def validate(bp: bpmod.Blueprint, vault: Path, questions: list[dict] | None = None) -> BankReport:
    rep = BankReport()
    if questions is None:
        questions, rep.errors = load_questions(bp.dir)
    rep.questions = questions
    ids: set[str] = set()
    cache: dict[str, dict | None] = {}
    for q in questions:
        qid = str(q.get("id", "?"))
        probs = _question_problems(q, bp)
        if qid in ids:
            probs.append("duplicate id")
        ids.add(qid)
        stale_here = []
        for s in q.get("sources") or []:
            if not isinstance(s, dict) or not s.get("note"):
                continue
            note = s["note"]
            if note not in cache:
                cache[note] = notes.section_hashes(vault, bp.semester, bp.module, note)
            hs = cache[note]
            if hs is None:
                probs.append(f"source note not found: {note}.md")
            elif s.get("section") not in hs:
                probs.append(f"no H2 heading {s.get('section')!r} in {note}.md")
            elif hs[s["section"]] != s.get("hash"):
                stale_here.append((qid, f"{note}#{s['section']}", str(s.get("hash")), hs[s["section"]]))
        rep.errors.extend(f"{qid}: {p}" for p in probs)
        if not probs and q.get("status") == "live":
            rep.live.append(q)
            rep.stale.extend(stale_here)
    return rep


def attempts_path(bp: bpmod.Blueprint) -> Path:
    return bp.dir / "attempts.jsonl"


def load_attempts(bp: bpmod.Blueprint) -> list[dict]:
    p = attempts_path(bp)
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def append_attempts(bp: bpmod.Blueprint, attempts: list[dict]) -> None:
    with attempts_path(bp).open("a", encoding="utf-8") as f:
        for a in attempts:
            f.write(json.dumps(a, ensure_ascii=False) + "\n")


def public(q: dict) -> dict:
    """The question without internal keys."""
    return {k: v for k, v in q.items() if not k.startswith("_")}

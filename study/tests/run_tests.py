#!/usr/bin/env python3
"""Study Engine v3 test suite (proposal 2026-11-16-study-engine-v3 §4.9, engine list).

Offline. Every test builds a throwaway vault in a temp folder; nothing touches the real vault.
Run: cd study && /usr/local/bin/python3 -B tests/run_tests.py
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))

import bank  # noqa: E402
import blueprint as bpmod  # noqa: E402
import check_answer  # noqa: E402
import mastery  # noqa: E402
import notes  # noqa: E402
import selection  # noqa: E402
import study_cli  # noqa: E402

SGT = mastery.SGT
TODAY = _dt.date(2026, 12, 14)
SEM, MOD = "Y9S9", "TST"

NOTE = """---
type: chapter-notes
---
# Chapter 1 - Alpha

*Builds on: nothing*

## 1.1 Lines
Lines are straight.

## 1.2 Planes
Planes are flat.

## 1.3 Extra
Extra topic.
"""

# Fixture note for test_sections_match_v2_hash. Expected values were produced by v2's
# study.parse_sections(text, 2) and sha6 on 12 Dec 2026 and are written in below.
V2_NOTE = """---
type: chapter-notes
---
# Chapter 9 - Test

*Builds on: nothing*

## 9.1 First Section {#first}
Text one.
```python
## not a heading
```
### Sub
More.

## 9.2 Second Section
Line A
Line B

## 9.2 Second Section
dup
"""
V2_EXPECTED = [("9.1 First Section", "f2c12d"), ("9.2 Second Section", "4276ee"),
               ("9.2 Second Section (2)", "9acca6")]

SRC = "Chapter 1 - Alpha#1.1 Lines"
ROWS = [
    # id, name, basis, sources, type, share, examined
    ("a01", "Pick the right fact", "papers", SRC, "mcq", "30", "yes"),
    ("a02", "Compute a number", "papers", "Chapter 1 - Alpha#1.2 Planes", "numeric", "25", "yes"),
    ("a03", "Compute a matrix", "papers", SRC, "matrix", "25", "yes"),
    ("a04", "Explain a method", "papers", SRC, "worked", "15", "yes"),
    ("a05", "Prove something", "papers", SRC, "worked", "0", "no"),
    ("a06", "Notes-only topic", "notes", "Chapter 1 - Alpha#1.3 Extra", "short", "5", "yes"),
]


def blueprint_text(rows=ROWS, active="true", confidence="high", module=MOD, semester=SEM) -> str:
    head = ("---\ntype: study-blueprint\nmodule: {m}\nsemester: {s}\nactive: {a}\nexam_format: test\n"
            "confidence: {c}\nupdated: 2026-12-12\n---\n# {m} — exam blueprint\n\n"
            "| Id | Archetype | Basis | Topics | Sources | Type | Marks share % | Seen in | Examined | Notes |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n").format(
        m=module, s=semester, a=active, c=confidence)
    body = "".join(f"| {r[0]} | {r[1]} | {r[2]} | t | {r[3]} | {r[4]} | {r[5]} | P1 | {r[6]} | |\n" for r in rows)
    return head + body


def section_hash(heading: str) -> str:
    return {s.heading: s.hash for s in notes.sections(NOTE)}[heading]


def make_q(arch: str, n: int, typ: str, **kw) -> dict:
    q = {"id": f"tst-{arch}-{n:03d}", "archetype": arch, "type": typ, "marks": 2, "difficulty": 2,
         "prompt": f"Question {arch} {n}", "solution": "Because.",
         "rubric": [{"marks": 1, "criterion": "Step one"}, {"marks": 1, "criterion": "Step two"}],
         "origin": "generated", "modelled_on": [],
         "sources": [{"note": "Chapter 1 - Alpha", "section": "1.1 Lines", "hash": section_hash("1.1 Lines")}],
         "verified": {"method": "derived", "by": "claude session", "at": "2026-12-12"}, "status": "live"}
    if typ == "mcq":
        q.update(options={"A": "x", "B": "y", "C": "z"}, answer="B")
    elif typ == "numeric":
        q.update(answer=1.5, tolerance=0.001)
        q["sources"] = [{"note": "Chapter 1 - Alpha", "section": "1.2 Planes", "hash": section_hash("1.2 Planes")}]
    elif typ == "matrix":
        q.update(answer=[["1/3"], ["-2"]])
    else:
        q.update(answer="A model answer.")
    q.update(kw)
    return q


def default_bank() -> list[dict]:
    qs = []
    for i in range(1, 4):
        qs.append(make_q("a01", i, "mcq"))
        qs.append(make_q("a02", i, "numeric"))
        qs.append(make_q("a03", i, "matrix"))
        qs.append(make_q("a04", i, "worked"))
    qs.append(make_q("a06", 1, "short", sources=[{"note": "Chapter 1 - Alpha", "section": "1.3 Extra",
                                                    "hash": section_hash("1.3 Extra")}]))
    return qs


class VaultCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="study-v3-test-"))
        self.vault = self.tmp
        nd = self.vault / "Documents" / SEM / MOD
        nd.mkdir(parents=True)
        (nd / "Chapter 1 - Alpha.md").write_text(NOTE, encoding="utf-8")
        self.mdir = self.vault / "Study" / SEM / MOD
        self.mdir.mkdir(parents=True)
        self.write_blueprint()
        self.write_bank(default_bank())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_blueprint(self, text=None):
        (self.mdir / "Blueprint.md").write_text(text or blueprint_text(), encoding="utf-8")

    def write_bank(self, qs):
        b = self.mdir / "Bank"
        if b.exists():
            shutil.rmtree(b)
        b.mkdir()
        for q in qs:
            with (b / f"{q['archetype']}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(q) + "\n")

    def bp(self):
        bp, errs = bpmod.load(self.mdir / "Blueprint.md", self.vault)
        return bp, errs

    def cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = study_cli.main(["--vault-root", str(self.vault), "--today", TODAY.isoformat(), *argv])
        return rc, buf.getvalue()

    def module(self):
        return study_cli.load_module(self.vault, MOD)

    def attempt(self, qid, earned, available=2, days_ago=0):
        ts = _dt.datetime.combine(TODAY - _dt.timedelta(days=days_ago), _dt.time(12), SGT).isoformat()
        return {"ts": ts, "question": qid, "archetype": qid.split("-")[1], "earned": earned,
                "available": available, "auto": True, "seconds": 30, "via": "sheet"}

    def write_attempts(self, rows):
        (self.mdir / "attempts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


# ------------------------------------------------------------------ blueprint

class BlueprintTests(VaultCase):
    def test_blueprint_valid_fixture(self):
        bp, errs = self.bp()
        self.assertEqual(errs, [])
        self.assertEqual(len(bp.archetypes), 6)
        self.assertTrue(bp.active)

    def test_blueprint_shares_must_sum_to_100(self):
        rows = list(ROWS)
        rows[0] = ("a01", "Pick", "papers", SRC, "mcq", "40", "yes")
        self.write_blueprint(blueprint_text(rows))
        _, errs = self.bp()
        self.assertTrue(any("sum to 110" in e for e in errs), errs)

    def test_blueprint_notes_rows_capped(self):
        # Many notes rows: the cap binds. Papers median is 20; a notes row of 21 is refused.
        rows = [("a01", "p1", "papers", SRC, "mcq", "20", "yes"),
                ("a02", "p2", "papers", SRC, "mcq", "20", "yes"),
                ("a03", "p3", "papers", SRC, "mcq", "20", "yes"),
                ("a04", "n1", "notes", SRC, "short", "21", "yes"),
                ("a05", "n2", "notes", SRC, "short", "19", "yes")]
        self.write_blueprint(blueprint_text(rows))
        _, errs = self.bp()
        self.assertTrue(any("equal shares" in e for e in errs), errs)
        self.assertTrue(any("more than 15" in e for e in errs), errs)
        self.assertTrue(any("above the papers median" in e for e in errs), errs)
        # Many small papers rows, five notes rows of 3 (total 15): cap does not bind, valid.
        rows = [(f"a{i:02d}", f"p{i}", "papers", SRC, "mcq", "8.5", "yes") for i in range(1, 11)]
        rows += [(f"a{i:02d}", f"n{i}", "notes", SRC, "short", "3", "yes") for i in range(11, 16)]
        self.write_blueprint(blueprint_text(rows))
        _, errs = self.bp()
        self.assertEqual(errs, [])
        # Few notes rows under a low median: capped at the median, valid.
        rows = [(f"a{i:02d}", f"p{i}", "papers", SRC, "mcq", "9.6", "yes") for i in range(1, 11)]
        rows += [("a11", "n1", "notes", SRC, "short", "2", "yes"), ("a12", "n2", "notes", SRC, "short", "2", "yes")]
        self.write_blueprint(blueprint_text(rows))
        _, errs = self.bp()
        self.assertEqual(errs, [])

    def test_blueprint_unknown_type_rejected(self):
        rows = list(ROWS)
        rows[0] = ("a01", "Pick", "papers", SRC, "essay", "30", "yes")
        self.write_blueprint(blueprint_text(rows))
        _, errs = self.bp()
        self.assertTrue(any("unknown type 'essay'" in e for e in errs), errs)

    def test_blueprint_unknown_basis_rejected(self):
        rows = list(ROWS)
        rows[0] = ("a01", "Pick", "tutorials", SRC, "mcq", "30", "yes")
        self.write_blueprint(blueprint_text(rows))
        _, errs = self.bp()
        self.assertTrue(any("unknown basis" in e for e in errs), errs)

    def test_blueprint_not_examined_excluded_from_sum(self):
        bp, errs = self.bp()
        self.assertEqual(errs, [])
        self.assertEqual(sum(a.share for a in bp.examined()), 100)
        self.assertNotIn("a05", [a.id for a in bp.examined()])

    def test_blueprint_missing_source_note_rejected(self):
        rows = list(ROWS)
        rows[0] = ("a01", "Pick", "papers", "Chapter 9 - Missing#1.1 Lines", "mcq", "30", "yes")
        self.write_blueprint(blueprint_text(rows))
        _, errs = self.bp()
        self.assertTrue(any("source note not found" in e for e in errs), errs)

    def test_blueprint_missing_source_heading_rejected(self):
        rows = list(ROWS)
        rows[0] = ("a01", "Pick", "papers", "Chapter 1 - Alpha#1.9 Nowhere", "mcq", "30", "yes")
        self.write_blueprint(blueprint_text(rows))
        _, errs = self.bp()
        self.assertTrue(any("no H2 heading '1.9 Nowhere'" in e for e in errs), errs)

    def test_duplicate_module_code_rejected(self):
        other = self.vault / "Study" / "Y9S8" / MOD
        other.mkdir(parents=True)
        (other / "Blueprint.md").write_text(blueprint_text(semester="Y9S8"), encoding="utf-8")
        rc, out = self.cli("validate", MOD)
        self.assertEqual(rc, 1)
        self.assertIn("more than one semester", out)

    def test_sections_match_v2_hash(self):
        got = [(s.heading, s.hash) for s in notes.sections(V2_NOTE)]
        self.assertEqual(got, V2_EXPECTED)


# ------------------------------------------------------------------ bank

class BankTests(VaultCase):
    def problems(self, q):
        bp, _ = self.bp()
        rep = bank.validate(bp, self.vault, [q])
        return rep

    def test_default_bank_valid(self):
        bp, _ = self.bp()
        rep = bank.validate(bp, self.vault)
        self.assertEqual(rep.errors, [])
        self.assertEqual(len(rep.live), 13)

    def test_bank_rejects_unverified(self):
        q = make_q("a01", 1, "mcq")
        del q["verified"]
        rep = self.problems(q)
        self.assertTrue(any("verified" in e for e in rep.errors))
        self.assertEqual(rep.live, [])

    def test_bank_rejects_non_generated_origin(self):
        rep = self.problems(make_q("a01", 1, "mcq", origin="past-paper:P1-A1"))
        self.assertTrue(any("origin" in e for e in rep.errors))

    def test_bank_rejects_missing_sources(self):
        rep = self.problems(make_q("a01", 1, "mcq", sources=[]))
        self.assertTrue(any("sources" in e for e in rep.errors))

    def test_bank_rejects_rubric_sum_mismatch(self):
        rep = self.problems(make_q("a01", 1, "mcq", marks=3))
        self.assertTrue(any("do not add up" in e for e in rep.errors))

    def test_bank_rejects_unknown_archetype(self):
        q = make_q("a01", 1, "mcq")
        q.update(archetype="a77", id="tst-a77-001")
        rep = self.problems(q)
        self.assertTrue(any("unknown archetype" in e for e in rep.errors))

    def test_bank_rejects_mcq_answer_not_in_options(self):
        rep = self.problems(make_q("a01", 1, "mcq", answer="D"))
        self.assertTrue(any("not among the options" in e for e in rep.errors))

    def test_validate_lists_stale_and_still_serves(self):
        p = self.vault / "Documents" / SEM / MOD / "Chapter 1 - Alpha.md"
        p.write_text(NOTE.replace("Lines are straight.", "Lines are straight and long."), encoding="utf-8")
        rc, out = self.cli("validate", MOD)
        self.assertEqual(rc, 0, out)
        self.assertIn("recheck:", out)
        self.assertIn("tst-a01-001  Chapter 1 - Alpha#1.1 Lines", out)
        self.assertIn("13 live questions", out)
        rc, out = self.cli("stale", MOD)
        self.assertIn("9 stale", out)  # a01, a03, a04 x3 use 1.1 Lines; a02 (1.2) and a06 (1.3) do not
        m = self.module()
        self.assertEqual(len(m.rep.live), 13)


# ------------------------------------------------------------------ answers

class CheckTests(unittest.TestCase):
    def test_check_mcq(self):
        q = make_q("a01", 1, "mcq")
        self.assertEqual(check_answer.check(q, "B"), (2, 2))
        self.assertEqual(check_answer.check(q, "b"), (2, 2))
        self.assertEqual(check_answer.check(q, "A"), (0, 2))
        self.assertEqual(check_answer.check(q, None), (0, 2))

    def test_check_numeric_tolerance(self):
        q = make_q("a02", 1, "numeric")
        self.assertEqual(check_answer.check(q, 1.5), (2, 2))
        self.assertEqual(check_answer.check(q, "3/2"), (2, 2))
        self.assertEqual(check_answer.check(q, 1.5014), (2, 2))
        self.assertEqual(check_answer.check(q, 1.502), (0, 2))
        q2 = dict(q, tolerance=None)
        del q2["tolerance"]
        self.assertEqual(check_answer.check(q2, "1.5009"), (2, 2))
        self.assertEqual(check_answer.check(dict(q, answer=0), "0.0005"), (2, 2))

    def test_check_matrix_fraction_forms(self):
        q = make_q("a03", 1, "matrix")
        self.assertEqual(check_answer.check(q, [["1/3"], ["-2"]]), (2, 2))
        self.assertEqual(check_answer.check(q, [["2/6"], ["-4/2"]]), (2, 2))
        self.assertEqual(check_answer.check(q, [["1/3"], ["-2.0"]]), (2, 2))
        self.assertEqual(check_answer.check(q, "1/3; -2"), (2, 2))
        self.assertEqual(check_answer.check(q, [["0.333"], ["-2"]]), (0, 2))

    def test_check_matrix_wrong_shape(self):
        q = make_q("a03", 1, "matrix")
        self.assertEqual(check_answer.check(q, [["1/3", "-2"]]), (0, 2))
        self.assertEqual(check_answer.check(q, [["1/3"]]), (0, 2))

    def test_check_unparseable_is_wrong_not_error(self):
        q = make_q("a03", 1, "matrix")
        self.assertEqual(check_answer.check(q, [["x"], ["-2"]]), (0, 2))
        self.assertEqual(check_answer.check(q, [["1/0"], ["-2"]]), (0, 2))
        self.assertEqual(check_answer.check(q, 42), (0, 2))
        self.assertEqual(check_answer.check(make_q("a02", 1, "numeric"), "abc"), (0, 2))

    def test_huge_numbers_are_not_numbers(self):
        # 23 Dec 2026: "1e999999999" used to hang the marker and "1e400" to crash it
        for text in ("1e301", "1e400", "1e-400", "1e999999999", "1e" + "9" * 5000, "9" * 400, "9" * 400 + "/2"):
            self.assertIsNone(check_answer.parse_number(text), text[:14])
            self.assertEqual(check_answer.check(make_q("a02", 1, "numeric"), text), (0, 2))
        self.assertEqual(check_answer.parse_number("1.5e3"), 1500)
        self.assertEqual(check_answer.parse_number("2e-300"), check_answer.Fraction(2, 10 ** 300))

    def test_check_rubric_ticks(self):
        q = make_q("a04", 1, "worked")
        self.assertEqual(check_answer.check(q, ticked=[1]), (1, 2))
        with self.assertRaises(ValueError):
            check_answer.check(q, ticked=[2])
        with self.assertRaises(ValueError):
            check_answer.check(q, ticked=[0, 0])


# ------------------------------------------------------------------ mastery and selection

def att(arch, earned, available, days_ago, q=None):
    ts = _dt.datetime.combine(TODAY - _dt.timedelta(days=days_ago), _dt.time(9), SGT).isoformat()
    return {"ts": ts, "question": q or f"tst-{arch}-001", "archetype": arch, "earned": earned,
            "available": available}


class MasteryTests(unittest.TestCase):
    def test_mastery_no_attempts(self):
        m, sd, n = mastery.estimate([], "a01", TODAY)
        self.assertEqual((m, n), (0.5, 0))
        self.assertAlmostEqual(sd, 0.2887, places=4)

    def test_mastery_hand_computed(self):
        # Ages 0, 45, 90 days -> weights 1, 0.5, 0.25. Fractions 1, 0.5, 0.
        # alpha = 1 + 1*1 + 0.5*0.5 + 0.25*0 = 2.25; beta = 1 + 0 + 0.5*0.5 + 0.25*1 = 1.5.
        # mean = 2.25 / 3.75 = 0.6; sd = sqrt(2.25*1.5 / (3.75^2 * 4.75)) = 0.224781...
        a = [att("a01", 2, 2, 0), att("a01", 1, 2, 45), att("a01", 0, 4, 90)]
        m, sd, n = mastery.estimate(a, "a01", TODAY)
        self.assertAlmostEqual(m, 0.6, places=9)
        self.assertAlmostEqual(sd, 0.224781, places=5)
        self.assertEqual(n, 3)

    def test_mastery_decay_halves_at_45_days(self):
        # Full marks 45 days ago: weight 0.5 -> alpha 1.5, beta 1 -> mean 0.6.
        m, _, _ = mastery.estimate([att("a01", 2, 2, 45)], "a01", TODAY)
        self.assertAlmostEqual(m, 1.5 / 2.5, places=9)
        m0, _, _ = mastery.estimate([att("a01", 2, 2, 0)], "a01", TODAY)
        self.assertAlmostEqual(m0, 2 / 3, places=9)


class SelectTests(VaultCase):
    def live(self):
        m = self.module()
        return m.bp, m.rep.live

    def test_select_prefers_high_stake(self):
        bp, live = self.live()
        got = selection.pick(bp, live, [], TODAY, n=2)
        self.assertEqual([q["archetype"] for q in got], ["a01", "a01"])  # share 30 is highest

    def test_select_two_per_archetype(self):
        bp, live = self.live()
        got = selection.pick(bp, live, [], TODAY, n=5)
        arch = [q["archetype"] for q in got]
        self.assertEqual(arch, ["a01", "a01", "a02", "a02", "a03"])
        self.assertTrue(all(arch.count(a) <= 2 for a in set(arch)))

    def test_select_single_archetype(self):
        bp, live = self.live()
        got = selection.pick(bp, live, [], TODAY, n=5, archetype="a04")
        self.assertEqual([q["id"] for q in got], ["tst-a04-001", "tst-a04-002", "tst-a04-003"])
        self.assertEqual(selection.pick(bp, live, [], TODAY, archetype="a05"), [])

    def test_select_skips_recent(self):
        bp, live = self.live()
        a = [att("a01", 2, 2, 2, q="tst-a01-001"), att("a01", 2, 2, 3, q="tst-a01-002")]
        got = selection.pick(bp, live, a, TODAY, n=5, archetype="a01")
        ids = [q["id"] for q in got]
        self.assertNotIn("tst-a01-001", ids)              # 2 days ago: skipped
        self.assertEqual(ids, ["tst-a01-003", "tst-a01-002"])  # never tried first, then oldest

    def test_select_never_serves_not_examined(self):
        q = make_q("a05", 1, "worked")
        qs = default_bank() + [q]
        self.write_bank(qs)
        bp, live = self.live()
        self.assertNotIn("tst-a05-001", [x["id"] for x in live])
        got = selection.pick(bp, live, [], TODAY, n=50)
        self.assertNotIn("a05", [x["archetype"] for x in got])

    def test_select_deterministic(self):
        bp, live = self.live()
        a = [att("a02", 1, 2, 10, q="tst-a02-002")]
        one = [q["id"] for q in selection.pick(bp, live, a, TODAY, n=5)]
        two = [q["id"] for q in selection.pick(bp, list(reversed(live)), a, TODAY, n=5)]
        self.assertEqual(one, two)


# ------------------------------------------------------------------ readiness, logging, sheets, export

class CliTests(VaultCase):
    def test_readiness_and_coverage(self):
        self.write_attempts([self.attempt("tst-a01-001", 2), self.attempt("tst-a02-001", 0)])
        rc, out = self.cli("readiness", MOD, "--json")
        self.assertEqual(rc, 0)
        r = json.loads(out)["modules"][0]
        self.assertEqual(r["coverage"], {"tried": 2, "total": 5})
        self.assertEqual(r["attempts"], 2)
        self.assertEqual(r["last_attempt"], TODAY.isoformat())
        # a01 mean 2/3, a02 1/3, others 0.5: 30*2/3 + 25/3 + 0.5*(25+15+5) = 20 + 8.33 + 22.5 = 50.83
        self.assertEqual(r["readiness_pct"], 51)
        self.assertEqual(r["archetypes"][0]["id"], "a02")  # most marks at stake first

    def test_readiness_active_only(self):
        other = self.vault / "Study" / SEM / "OLD"
        other.mkdir(parents=True)
        (self.vault / "Documents" / SEM / "OLD").mkdir(parents=True)
        shutil.copy(self.vault / "Documents" / SEM / MOD / "Chapter 1 - Alpha.md",
                    self.vault / "Documents" / SEM / "OLD" / "Chapter 1 - Alpha.md")
        (other / "Blueprint.md").write_text(blueprint_text(active="false", module="OLD"), encoding="utf-8")
        rc, out = self.cli("readiness")
        self.assertIn("TST 50% (0 of 5 types tried), not practised yet", out)
        self.assertNotIn("OLD", out)
        rc, out = self.cli("readiness", "OLD")
        self.assertIn("OLD", out)

    def test_readiness_provisional_label(self):
        self.write_blueprint(blueprint_text(confidence="low"))
        rc, out = self.cli("readiness", MOD)
        self.assertIn("(provisional blueprint)", out)
        self.cli("export")
        self.assertIn("(provisional blueprint)", (self.mdir / "Readiness.md").read_text(encoding="utf-8"))

    def test_log_validates_marks(self):
        f = self.tmp / "a.json"
        f.write_text(json.dumps([{"question": "tst-a01-001", "earned": 3, "available": 2, "auto": True,
                                  "seconds": 5, "via": "sheet"}]))
        rc, out = self.cli("log", "--file", str(f))
        self.assertEqual(rc, 1)
        self.assertIn("between 0 and available", out)
        f.write_text(json.dumps([{"question": "tst-a01-001", "earned": 1, "available": 4, "auto": True,
                                  "seconds": 5, "via": "sheet"}]))
        rc, out = self.cli("log", "--file", str(f))
        self.assertIn("the question has 2 marks", out)
        f.write_text(json.dumps([{"question": "tst-a01-999", "earned": 1, "available": 2, "via": "sheet"}]))
        rc, out = self.cli("log", "--file", str(f))
        self.assertIn("does not exist", out)
        self.assertFalse((self.mdir / "attempts.jsonl").exists())

    def test_log_appends_only(self):
        self.write_attempts([self.attempt("tst-a01-001", 2, days_ago=5)])
        before = (self.mdir / "attempts.jsonl").read_text(encoding="utf-8")
        f = self.tmp / "a.json"
        f.write_text(json.dumps([{"question": "tst-a02-001", "earned": 2, "available": 2, "auto": True,
                                  "seconds": 40, "via": "marking-session"}]))
        rc, out = self.cli("log", "--file", str(f))
        self.assertEqual(rc, 0, out)
        self.assertIn("logged 1 attempt(s)", out)
        after = (self.mdir / "attempts.jsonl").read_text(encoding="utf-8")
        self.assertTrue(after.startswith(before))
        last = json.loads(after.splitlines()[-1])
        self.assertEqual(last["archetype"], "a02")
        self.assertTrue(last["ts"].startswith(TODAY.isoformat()))
        self.assertTrue((self.mdir / "Readiness.md").exists())
        self.assertTrue(study_cli.export_path(self.vault).exists())

    def test_apply_attempt_computes_mark_itself(self):
        f = self.tmp / "line.json"
        f.write_text(json.dumps({"type": "attempt", "question": "tst-a03-001",
                                 "response": [["2/6"], ["-2"]], "seconds": 60, "earned": 0}))
        rc, out = self.cli("apply-attempt", "--file", str(f))
        self.assertEqual(rc, 0, out)
        a = json.loads((self.mdir / "attempts.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((a["earned"], a["available"], a["auto"], a["via"]), (2, 2, True, "dashboard"))
        f.write_text(json.dumps({"type": "attempt", "question": "tst-a04-001", "ticked": [1], "seconds": 10}))
        rc, out = self.cli("apply-attempt", "--file", str(f))
        self.assertEqual(rc, 0, out)
        a = json.loads((self.mdir / "attempts.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((a["earned"], a["auto"]), (1, False))

    def test_apply_attempt_rejects_bad_tick_index(self):
        f = self.tmp / "line.json"
        f.write_text(json.dumps({"type": "attempt", "question": "tst-a04-001", "ticked": [5], "seconds": 10}))
        rc, out = self.cli("apply-attempt", "--file", str(f))
        self.assertEqual(rc, 1)
        self.assertIn("out of range", out)
        f.write_text(json.dumps({"type": "attempt", "question": "tst-a01-001", "ticked": [0], "seconds": 10}))
        rc, out = self.cli("apply-attempt", "--file", str(f))
        self.assertEqual(rc, 1)
        self.assertFalse((self.mdir / "attempts.jsonl").exists())

    def test_sheet_format(self):
        rc, out = self.cli("sheet", MOD, "-n", "5")
        self.assertEqual(rc, 0, out)
        p = Path(out.strip())
        self.assertEqual(p.name, f"{TODAY.isoformat()}-{MOD}.md")
        text = p.read_text(encoding="utf-8")
        fm, body = notes.parse_frontmatter(text)
        self.assertEqual(fm["type"], "study-practice")
        self.assertEqual(fm["module"], MOD)
        self.assertEqual(fm["questions"], ["tst-a01-001", "tst-a01-002", "tst-a02-001", "tst-a02-002", "tst-a03-001"])
        self.assertIn("## 1. Pick the right fact (2 marks)", body)
        self.assertEqual(body.count("**Your answer:**"), 5)
        self.assertEqual(body.count("> [!success]- Solution and mark scheme"), 5)
        self.assertIn("> - [ ] (1) Step one", body)
        rc, out2 = self.cli("sheet", MOD)
        self.assertTrue(out2.strip().endswith(f"{TODAY.isoformat()}-{MOD}-2.md"))

    def test_log_sheet_reads_ticks(self):
        self.write_bank([make_q("a01", 1, "mcq"), make_q("a03", 1, "matrix"), make_q("a04", 1, "worked"),
                         make_q("a02", 1, "numeric")])
        rc, out = self.cli("sheet", MOD, "-n", "4")
        p = Path(out.strip())
        text = p.read_text(encoding="utf-8")
        fm, _ = notes.parse_frontmatter(text)
        order = fm["questions"]
        answers = {"tst-a01-001": "B", "tst-a03-001": "1/3; -2", "tst-a04-001": "I did it like this.",
                   "tst-a02-001": ""}
        parts = text.split("**Your answer:**")
        rebuilt = parts[0]
        for qid, rest in zip(order, parts[1:]):
            rebuilt += "**Your answer:**\n" + answers[qid] + "\n" + rest
            if qid == "tst-a04-001":
                rebuilt = rebuilt.replace("> - [ ] (1) Step two", "> - [x] (1) Step two")
        p.write_text(rebuilt, encoding="utf-8")
        rc, out = self.cli("log-sheet", str(p))
        self.assertEqual(rc, 0, out)
        self.assertIn("logged 3 attempt(s)", out)  # the blank numeric one is skipped
        rows = [json.loads(l) for l in (self.mdir / "attempts.jsonl").read_text(encoding="utf-8").splitlines()]
        got = {r["question"]: (r["earned"], r["via"]) for r in rows}
        self.assertEqual(got, {"tst-a01-001": (2, "sheet"), "tst-a03-001": (2, "sheet"),
                               "tst-a04-001": (1, "sheet")})

    def test_log_sheet_refuses_logged_sheet(self):
        rc, out = self.cli("sheet", MOD, "-n", "1")
        p = Path(out.strip())
        p.write_text(p.read_text(encoding="utf-8").replace("**Your answer:**\n", "**Your answer:**\nB\n", 1),
                     encoding="utf-8")
        rc, out = self.cli("log-sheet", str(p))
        self.assertEqual(rc, 0, out)
        self.assertIn("logged:", p.read_text(encoding="utf-8"))
        rc, out = self.cli("log-sheet", str(p))
        self.assertEqual(rc, 1)
        self.assertIn("already logged", out)
        self.assertEqual(len((self.mdir / "attempts.jsonl").read_text(encoding="utf-8").splitlines()), 1)

    def test_pick_output_has_no_answers(self):
        rc, out = self.cli("pick", MOD, "--json")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertEqual(len(d["questions"]), 5)
        for q in d["questions"]:
            self.assertEqual(set(q), {"id", "archetype", "archetype_name", "type", "marks", "prompt", "options"})
        self.assertNotIn("Because.", out)
        self.assertNotIn("1/3", out)

    def test_export_shape(self):
        self.write_attempts([self.attempt("tst-a01-001", 2, days_ago=4)])
        rc, out = self.cli("export")
        self.assertEqual(rc, 0, out)
        d = json.loads(study_cli.export_path(self.vault).read_text(encoding="utf-8"))
        self.assertEqual(d["schema"], 1)
        self.assertIn("generated_at", d)
        m = d["modules"][0]
        self.assertEqual(set(m), {"module", "semester", "active", "blueprint", "questions", "readiness"})
        self.assertEqual(set(m["blueprint"]), {"exam_format", "confidence", "archetypes"})
        self.assertEqual(len(m["questions"]), 13)
        q = next(x for x in m["questions"] if x["id"] == "tst-a01-001")
        self.assertEqual(q["last_attempt"], (TODAY - _dt.timedelta(days=4)).isoformat())
        self.assertNotIn("_file", q)
        self.assertEqual(m["readiness"]["coverage"], {"tried": 1, "total": 5})
        self.assertTrue((self.mdir / "Readiness.md").exists())

    def test_validate_empty_bank_reports_zero(self):
        shutil.rmtree(self.mdir / "Bank")
        rc, out = self.cli("validate", MOD)
        self.assertEqual(rc, 0, out)
        self.assertIn("0 live questions", out)

    def test_usage_exit_code(self):
        with contextlib.redirect_stderr(io.StringIO()):
            rc, _ = self.cli("nonsense")
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)

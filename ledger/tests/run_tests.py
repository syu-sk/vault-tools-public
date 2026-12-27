#!/usr/bin/env python3
"""Ledger test suite (proposal 2026-11-16-ledger-and-briefs §4.15, Phase 1).

Offline. Every test builds a throwaway vault in a temp folder from
tests/fixtures/ (copies of real vault files and rows). Nothing here
touches the real vault.

Run: cd ledger && /usr/local/bin/python3 -B tests/run_tests.py
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import io
import itertools
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

TESTS = Path(__file__).resolve().parent
FIX = TESTS / "fixtures"
sys.path.insert(0, str(TESTS.parent))

import ledger  # noqa: E402
import ledger_cli  # noqa: E402
import migrate  # noqa: E402
import patterns  # noqa: E402
import policy  # noqa: E402
import views  # noqa: E402

SGT = ledger.SGT
TODAY = _dt.date(2026, 12, 4)


def make_vault(tmp: Path, holiday: bool = True) -> Path:
    v = Path(tmp)
    (v / "Schedule").mkdir(parents=True, exist_ok=True)
    (v / "Study" / "Y1S1").mkdir(parents=True, exist_ok=True)
    shutil.copy(FIX / "timetable.md", v / "Schedule" / "Weekly Timetable.md")
    cal = (FIX / "calendar.md").read_text(encoding="utf-8")
    if not holiday:
        cal = cal.split("\n## Public holidays and no-class days")[0] + "\n"
    (v / "Schedule" / "Academic Calendar.md").write_text(cal, encoding="utf-8")
    shutil.copy(FIX / "upcoming.md", v / "Schedule" / "Upcoming Events.md")
    shutil.copy(FIX / "archive.md", v / "Schedule" / "Events Archive.md")
    shutil.copy(FIX / "semester.md", v / "Study" / "Y1S1" / "_semester.md")
    (v / "Sync" / "Canvas").mkdir(parents=True, exist_ok=True)
    (v / "Sync" / "Dashboard").mkdir(parents=True, exist_ok=True)
    shutil.copy(FIX / "canvas.md", v / "Sync" / "Canvas" / "assignments.md")
    shutil.copy(FIX / "dashboard_config.md", v / "Sync" / "Dashboard" / "config.md")
    return v


_IDS = itertools.count(1)


def make_ledger(v: Path, today=TODAY, warn=None, base=None, ids=None) -> ledger.Ledger:
    ids = ids or _IDS
    ticks = itertools.count(0)
    base = base or _dt.datetime(2026, 12, 4, 9, 0, 0, tzinfo=SGT)
    return ledger.Ledger(v, now=lambda: base + _dt.timedelta(seconds=next(ticks)),
                         rand_hex=lambda n: f"{next(ids):0{n}x}", today=today,
                         warn=warn or (lambda m: None))


def run_cli(lg, *argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ledger_cli.main(["--vault-root", str(lg.vault), *argv], lg=lg)
    return code, out.getvalue(), err.getvalue()


def src(stype="manual", from_kind=None):
    return {"type": stype, "ref": "test", "from_name": "Tester", "from_kind": from_kind,
            "received": None}


def apply_ops(lg, *ops) -> dict:
    p = Path(lg.vault) / "batch.json"
    p.write_text(json.dumps({"batch_id": "t", "proposed_by": "secretary",
                             "operations": list(ops)}), encoding="utf-8")
    code, out, err = run_cli(lg, "apply", "--file", str(p))
    assert code == 0, err
    return json.loads(out)


def create_event(lg, title="Seminar", date="2026-12-10", **kw) -> str:
    item = {"kind": "event", "title": title, "date": date}
    item.update(kw)
    res = apply_ops(lg, {"type": "create", "item": item, "source": src()})
    assert res["applied"], res
    return res["applied"][0]["item_id"]


def data_rows(md: str) -> list[list[str]]:
    """The five-column check, copied from dashboard/parsers (_util.split_row
    and the first-table walk); imports nothing from the dashboard."""
    def split_row(line):
        line = line.strip()
        if line.startswith("|"):
            line = line[1:]
        if line.endswith("|"):
            line = line[:-1]
        return [p.replace("\\|", "|").strip() for p in re.split(r"(?<!\\)\|", line)]

    lines = md.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith("|") and i + 1 < len(lines):
            sep = split_row(lines[i + 1])
            if sep and all(re.fullmatch(r":?-{2,}:?", c) for c in sep if c):
                header = split_row(line)
                rows = []
                for row in lines[i + 2:]:
                    if not row.strip().startswith("|"):
                        break
                    rows.append(split_row(row))
                return [header] + rows
    return []


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ledger-test-"))
        self.v = make_vault(self.tmp)
        self.lg = make_ledger(self.v)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ops_lines(self):
        return self.lg.ops_path.read_text(encoding="utf-8").splitlines()


class ChainTests(Base):
    def test_chain_detects_edited_line(self):
        create_event(self.lg, "One")
        create_event(self.lg, "Two")
        create_event(self.lg, "Three")
        self.assertEqual(self.lg.check(), [])
        lines = self.ops_lines()
        # middle line: the next line's prev no longer matches
        lines[1] = lines[1].replace('"Two"', '"Tw0"')
        self.lg.ops_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        _, errors = ledger.verify_chain(self.lg.read_text())
        self.assertTrue(any("hash chain broken" in e for e in errors), errors)
        code, out, _ = run_cli(self.lg, "check")
        self.assertEqual(code, 1)
        # writers refuse to work on a broken log
        code, _, err = run_cli(self.lg, "add", "X", "--date", "2026-12-20")
        self.assertEqual(code, 1)
        self.assertIn("hash chain broken", err)

    def test_edited_last_line_detected_by_check(self):
        create_event(self.lg, "One")
        create_event(self.lg, "Two")
        lines = self.ops_lines()
        lines[-1] = lines[-1].replace('"Two"', '"Tw0"')
        self.lg.ops_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        code, out, _ = run_cli(self.lg, "check")
        self.assertEqual(code, 1, out)

    def test_chain_detects_truncation(self):
        create_event(self.lg, "One")
        create_event(self.lg, "Two")
        text = self.lg.read_text()
        # cut mid-line
        self.lg.ops_path.write_text(text[:-20], encoding="utf-8")
        _, errors = ledger.verify_chain(self.lg.read_text())
        self.assertTrue(errors)
        self.assertEqual(run_cli(self.lg, "check")[0], 1)
        # drop the whole last line
        lines = text.splitlines()
        self.lg.ops_path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        problems = self.lg.check()
        self.assertTrue(any("truncated" in p for p in problems), problems)
        self.assertEqual(run_cli(self.lg, "check")[0], 1)


class RebuildUndoTests(Base):
    def test_rebuild_is_deterministic(self):
        self.lg = make_ledger(self.v, ids=itertools.count(1))
        migrate.migrate(self.v, self.lg)
        paths = [self.lg.items_path, self.lg.agenda_path] + [self.v / rel for rel in
                                        (views.UPCOMING, views.ARCHIVE, views.EXAMS, views.CHANGES)]
        first = [p.read_bytes() for p in paths]
        self.assertEqual(run_cli(self.lg, "rebuild")[0], 0)
        self.assertEqual(first, [p.read_bytes() for p in paths])
        # a second vault migrated the same way gives the same bytes
        tmp2 = Path(tempfile.mkdtemp(prefix="ledger-test-"))
        try:
            v2 = make_vault(tmp2)
            lg2 = make_ledger(v2, ids=itertools.count(1))
            migrate.migrate(v2, lg2)
            self.assertEqual(first, [(v2 / p.relative_to(self.v)).read_bytes() for p in paths])
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)

    def _state(self):
        return json.loads(json.dumps(self.lg.items()))

    def _last_op(self):
        return json.loads(self.ops_lines()[-1])["op_id"]

    def test_undo_restores_exact_state(self):
        s0 = self._state()
        iid = create_event(self.lg, "Talk", venue="LT1")
        create_op = self._last_op()
        s1 = self._state()
        steps = [
            {"type": "update", "item_id": iid, "fields": {"start": "10:00", "venue": "LT2"}, "source": src()},
            {"type": "add_fact", "item_id": iid, "text": "Bring ID", "source": src()},
            {"type": "set_status", "item_id": iid, "status": "cancelled", "source": src()},
        ]
        for op in steps:
            before = self._state()
            apply_ops(self.lg, op)
            target = self._last_op()
            self.assertNotEqual(before, self._state())
            self.assertEqual(run_cli(self.lg, "undo", target)[0], 0)
            self.assertEqual(before, self._state(), op["type"])
            self.assertEqual(self.lg.check(), [])
        self.assertEqual(s1, self._state())
        self.assertEqual(run_cli(self.lg, "undo", create_op)[0], 0)
        self.assertEqual(s0, self._state())

    def test_undo_of_undo(self):
        iid = create_event(self.lg, "Talk")
        apply_ops(self.lg, {"type": "update", "item_id": iid, "fields": {"venue": "LT9"}, "source": src()})
        target = self._last_op()
        s1 = self._state()
        run_cli(self.lg, "undo", target)
        undo_op = self._last_op()
        self.assertEqual(self.lg.items()[iid]["venue"], None)
        # undoing twice is refused
        code, _, err = run_cli(self.lg, "undo", target)
        self.assertEqual(code, 1)
        self.assertIn("already undone", err)
        self.assertEqual(run_cli(self.lg, "undo", undo_op)[0], 0)
        self.assertEqual(s1, self._state())
        # and now the original can be undone again
        self.assertEqual(run_cli(self.lg, "undo", target)[0], 0)
        self.assertEqual(self.lg.items()[iid]["venue"], None)
        # undo of a create, then undo of that undo, restores the item exactly
        iid2 = create_event(self.lg, "Other")
        c = self._last_op()
        s2 = self._state()
        run_cli(self.lg, "undo", c)
        self.assertNotIn(iid2, self.lg.items())
        run_cli(self.lg, "undo", self._last_op())
        self.assertEqual(s2, self._state())
        self.assertEqual(self.lg.check(), [])
        changes = (self.v / views.CHANGES).read_text(encoding="utf-8")
        self.assertIn(f"ledger_cli.py undo {target}", changes)


class LockTests(Base):
    def test_lock_blocks_second_writer(self):
        warned = []
        with ledger.locked(self.lg.dir, warn=warned.append):
            with self.assertRaises(ledger.LedgerBusy) as cm:
                with ledger.locked(self.lg.dir, wait=0.3):
                    pass
            self.assertEqual(str(cm.exception), "ledger is busy")
            saved = ledger.LOCK_WAIT_SECONDS
            ledger.LOCK_WAIT_SECONDS = 0.3
            try:
                code, _, err = run_cli(self.lg, "add", "X", "--date", "2026-12-20")
            finally:
                ledger.LOCK_WAIT_SECONDS = saved
            self.assertEqual(code, 2)
            self.assertIn("ledger is busy", err)
        self.assertFalse((self.lg.dir / ".lock").exists())
        self.assertEqual(warned, [])

    def test_stale_lock_is_broken(self):
        self.lg.dir.mkdir(parents=True, exist_ok=True)
        (self.lg.dir / ".lock").write_text(f"99999 {time.time() - 700:.0f}\n", encoding="utf-8")
        warned = []
        with ledger.locked(self.lg.dir, wait=0.3, warn=warned.append):
            pid = (self.lg.dir / ".lock").read_text().split()[0]
            self.assertEqual(pid, str(os.getpid()))
        self.assertEqual(len(warned), 1)
        self.assertIn("stale", warned[0])
        self.assertFalse((self.lg.dir / ".lock").exists())


    def _no_delete(self):
        def refuse(path, *a, **k):
            raise PermissionError(1, "Operation not permitted", str(path))
        return mock.patch("os.remove", side_effect=refuse)

    def _fast_lock(self):
        saved = ledger.LOCK_WAIT_SECONDS
        ledger.LOCK_WAIT_SECONDS = 0.3
        self.addCleanup(setattr, ledger, "LOCK_WAIT_SECONDS", saved)

    def test_release_without_delete_permission(self):
        self._fast_lock()
        lock = self.lg.dir / ".lock"
        with self._no_delete():
            code, _, err = run_cli(self.lg, "add", "One", "--date", "2026-12-20")
            self.assertEqual(code, 0, err)
            self.assertEqual(lock.read_text(encoding="utf-8"), "free\n")
            t0 = time.time()
            code, _, err = run_cli(self.lg, "add", "Two", "--date", "2026-12-21")
            self.assertEqual(code, 0, err)
            self.assertLess(time.time() - t0, 0.3)
            self.assertEqual(lock.read_text(encoding="utf-8"), "free\n")
        self.assertEqual(len(self.ops_lines()), 2)
        self.assertEqual(self.lg.check(), [])
        # a Mac writer (delete allowed) also claims a 'free' lock at once
        code, _, err = run_cli(self.lg, "add", "Three", "--date", "2026-12-22")
        self.assertEqual(code, 0, err)
        self.assertFalse(lock.exists())
        self.assertEqual([p.name for p in self.lg.dir.iterdir() if p.name.startswith(".tmp-")], [])

    def test_stale_lock_broken_without_delete_permission(self):
        self._fast_lock()
        self.lg.dir.mkdir(parents=True, exist_ok=True)
        lock = self.lg.dir / ".lock"
        lock.write_text(f"99999 {time.time() - 700:.0f}\n", encoding="utf-8")
        warned = []
        self.lg.warn = warned.append
        with self._no_delete():
            t0 = time.time()
            code, _, err = run_cli(self.lg, "add", "One", "--date", "2026-12-20")
            self.assertEqual(code, 0, err)
            self.assertLess(time.time() - t0, 0.3)
        self.assertEqual(len(warned), 1)
        self.assertIn("stale", warned[0])
        self.assertEqual(lock.read_text(encoding="utf-8"), "free\n")
        self.assertEqual(len(self.ops_lines()), 1)

    def test_since_value_starting_with_dash(self):
        self.assertEqual(ledger_cli._join_since(["changes", "--since", "-7d", "--json"]),
                         ["changes", "--since=-7d", "--json"])
        self.assertEqual(ledger_cli._join_since(["changes", "--since", "abc"]),
                         ["changes", "--since", "abc"])

    def test_from_negative_keeps_option_name(self):
        # Fix found by dashboard v2 Phase 1: `--from -14` was rewritten as `--since=-14` (exit 2).
        self.assertEqual(ledger_cli._join_since(["agenda", "--from", "-14", "--to", "+60", "--json"]),
                         ["agenda", "--from=-14", "--to", "+60", "--json"])
        code, out, err = run_cli(self.lg, "agenda", "--from", "-14", "--to", "+60", "--json")
        self.assertEqual(code, 0, err)
        days = json.loads(out)
        self.assertEqual(days[0]["date"], (TODAY - _dt.timedelta(days=14)).isoformat())
        self.assertEqual(days[-1]["date"], (TODAY + _dt.timedelta(days=60)).isoformat())

    def test_to_negative_keeps_option_name(self):
        # weekly-review.md B3 runs `agenda --from -7 --to today`; a negative --to must work too.
        self.assertEqual(ledger_cli._join_since(["agenda", "--from", "-7", "--to", "-1"]),
                         ["agenda", "--from=-7", "--to=-1"])
        for to, last in (("-1", TODAY - _dt.timedelta(days=1)), ("today", TODAY)):
            code, out, err = run_cli(self.lg, "agenda", "--from", "-7", "--to", to, "--json")
            self.assertEqual(code, 0, err)
            days = json.loads(out)
            self.assertEqual(days[0]["date"], (TODAY - _dt.timedelta(days=7)).isoformat())
            self.assertEqual(days[-1]["date"], last.isoformat())


class PageTests(Base):
    def test_generated_upcoming_events_has_five_columns_and_iso_dates(self):
        migrate.migrate(self.v, self.lg)
        text = (self.v / views.UPCOMING).read_text(encoding="utf-8")
        table = data_rows(text)
        self.assertEqual(table[0], ["Date", "Time", "Event", "Location", "Notes"])
        self.assertTrue(len(table) > 1)
        for row in table[1:]:
            self.assertEqual(len(row), 5, row)
            _dt.date.fromisoformat(row[0])
        dates = [r[0] for r in table[1:]]
        self.assertEqual(dates, sorted(dates))
        self.assertTrue(text.startswith("# Upcoming Events\n"))
        self.assertIn(views.BANNER, text)
        archive = data_rows((self.v / views.ARCHIVE).read_text(encoding="utf-8"))
        self.assertEqual(archive[0], ["Date", "Time", "Event", "Location", "Notes"])
        adates = [r[0] for r in archive[1:]]
        self.assertEqual(adates, sorted(adates, reverse=True))
        cutoff = (TODAY - _dt.timedelta(days=30)).isoformat()
        self.assertTrue(all(d >= cutoff for d in dates))
        self.assertTrue(all(d < cutoff for d in adates))

    def test_status_prefix_rendering(self):
        target = create_event(self.lg, "New slot", date="2026-11-21")
        ids = {}
        for st in ("active", "cancelled", "moved", "done", "skipped"):
            ids[st] = create_event(self.lg, f"Item {st}")
        apply_ops(self.lg,
                  {"type": "set_status", "item_id": ids["cancelled"], "status": "cancelled", "source": src()},
                  {"type": "set_status", "item_id": ids["moved"], "status": "moved",
                   "moved_to": target, "source": src()},
                  {"type": "set_status", "item_id": ids["done"], "status": "done", "source": src()},
                  {"type": "set_status", "item_id": ids["skipped"], "status": "skipped", "source": src()})
        events = {r[2] for r in data_rows((self.v / views.UPCOMING).read_text(encoding="utf-8"))[1:]}
        self.assertIn("Item active", events)
        self.assertIn("[CANCELLED] Item cancelled", events)
        self.assertIn("[MOVED to 2026-11-21] Item moved", events)
        self.assertIn("[DONE] Item done", events)
        self.assertIn("[SKIPPED] Item skipped", events)

    def test_time_location_and_notes_cells(self):
        create_event(self.lg, "Range", start="14:00", end="15:30", venue="MPH",
                     unknowns=["venue"])
        create_event(self.lg, "Start only", start="00:05")
        create_event(self.lg, "None")
        rows = {r[2]: r for r in data_rows((self.v / views.UPCOMING).read_text(encoding="utf-8"))[1:]}
        self.assertEqual(rows["Range"][1], "2:00 PM - 3:30 PM")
        self.assertEqual(rows["Range"][3], "MPH")
        self.assertEqual(rows["Range"][4], "Source: Tester, 2026-12-04; Not known: venue")
        self.assertEqual(rows["Start only"][1], "12:05 AM")
        self.assertEqual(rows["None"][1], "—")
        self.assertEqual(rows["None"][3], "—")


class TimetableTests(Base):
    def _classes(self):
        self.assertEqual(run_cli(self.lg, "expand-timetable")[0], 0)
        return [it for it in self.lg.items().values() if it["kind"] == "class"]

    def _on(self, classes, date, title):
        return [c for c in classes if c["date"] == date and c["title"] == title]

    def test_expand_timetable_odd_even_weeks(self):
        c = self._classes()
        self.assertTrue(self._on(c, "2026-08-24", "IT1001 Tutorial"))      # week 3, odd
        self.assertFalse(self._on(c, "2026-08-31", "IT1001 Tutorial"))     # week 4, even
        self.assertTrue(self._on(c, "2026-09-03", "IT1001 Online"))        # week 4, even
        self.assertFalse(self._on(c, "2026-08-27", "IT1001 Online"))       # week 3, odd
        self.assertTrue(self._on(c, "2026-08-12", "GENE1001 Tutorial"))    # week 1
        self.assertFalse(self._on(c, "2026-08-19", "GENE1001 Tutorial"))   # week 2
        self.assertTrue(self._on(c, "2026-08-19", "BA1001 Lab"))           # all weeks
        it = self._on(c, "2026-08-24", "IT1001 Tutorial")[0]
        self.assertEqual(it["id"], ledger.class_id("2026-08-24", "IT1001", "Tutorial", "16:00"))
        self.assertEqual((it["start"], it["end"], it["venue"]), ("16:00", "18:00", None))
        self.assertEqual(it["unknowns"], ["venue"])
        self.assertEqual(it["obligation"], "required")

    def test_expand_timetable_skips_recess_and_reading(self):
        c = self._classes()
        dates = {x["date"] for x in c}
        for lo, hi in (("2026-08-03", "2026-08-09"), ("2026-09-19", "2026-09-27"),
                       ("2026-11-14", "2026-11-20"), ("2026-11-21", "2026-12-05"),
                       ("2026-12-06", "2027-01-10")):
            self.assertFalse([d for d in dates if lo <= d <= hi], (lo, hi))
        self.assertTrue([d for d in dates if "2026-09-14" <= d <= "2026-09-18"])
        self.assertTrue([d for d in dates if "2026-09-28" <= d <= "2026-10-03"])
        # 13 weeks x 9 weekly rows + 7 odd weeks x 2 + 6 even weeks x 1
        self.assertEqual(len(c), 13 * 9 + 7 * 2 + 6)

    def test_expand_timetable_holiday_creates_cancelled(self):
        c = self._classes()
        for title in ("BA1001 Tutorial", "IT1001 Tutorial"):
            it = self._on(c, "2026-11-09", title)[0]
            self.assertEqual(it["status"], "cancelled")
            self.assertEqual(it["source"]["type"], "calendar")
            self.assertEqual(it["source"]["level"], 4)
        self.assertEqual(self._on(c, "2026-11-02", "BA1001 Tutorial")[0]["status"], "active")
        self.assertEqual(self._on(c, "2026-11-10", "BA1001 Lecture")[0]["status"], "active")
        # no holiday table: the same classes are active
        tmp2 = Path(tempfile.mkdtemp(prefix="ledger-test-"))
        try:
            lg2 = make_ledger(make_vault(tmp2, holiday=False))
            run_cli(lg2, "expand-timetable")
            it = [x for x in lg2.items().values()
                  if x["date"] == "2026-11-09" and x["title"] == "BA1001 Tutorial"][0]
            self.assertEqual(it["status"], "active")
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)

    def test_expand_timetable_idempotent(self):
        first = self._classes()
        n = len(self.ops_lines())
        self.assertEqual(run_cli(self.lg, "expand-timetable")[0], 0)
        self.assertEqual(n, len(self.ops_lines()))
        self.assertEqual(len(first), len(self._classes()))
        # a holiday added later cancels the existing class once
        cal = self.v / "Schedule" / "Academic Calendar.md"
        cal.write_text(cal.read_text(encoding="utf-8") + "| 2026-11-02 | Test holiday |\n", encoding="utf-8")
        run_cli(self.lg, "expand-timetable")
        self.assertEqual(len(self.ops_lines()), n + 1)   # BA1001 Tutorial; week 12 is even, no IT1001
        run_cli(self.lg, "expand-timetable")
        self.assertEqual(len(self.ops_lines()), n + 1)


class MigrationTests(Base):
    def test_migration_row_count_preserved(self):
        before = sum(len(data_rows((self.v / rel).read_text(encoding="utf-8"))) - 1
                     for rel in migrate.SOURCES)
        report = migrate.migrate(self.v, self.lg)
        after = sum(len(data_rows((self.v / rel).read_text(encoding="utf-8"))) - 1
                    for rel in migrate.SOURCES)
        self.assertEqual(before, 25)
        self.assertEqual(before, after)
        self.assertEqual(report["rows"], 25)
        self.assertEqual(self.lg.check(), [])
        for rel in migrate.SOURCES:
            self.assertTrue((self.lg.dir / "pre-migration" / Path(rel).name).exists())
        # runs once
        with self.assertRaises(ledger.LedgerError):
            migrate.migrate(self.v, self.lg)
        # facts and time handling
        items = list(self.lg.items().values())
        pe = [i for i in items if i["title"] == "CS1001A Practical Exam"][0]
        self.assertEqual((pe["kind"], pe["start"], pe["end"], pe["obligation"]),
                         ("exam", "14:00", "15:30", "required"))
        self.assertTrue(pe["facts"][0]["text"].startswith("Report by 1:45 PM"))
        water = [i for i in items if i["title"] == "Block A and Block B water interruption"][0]
        self.assertIsNone(water["start"])
        self.assertIn("Time as listed: 10:00 PM - 2:00 AM (7 Nov)", [f["text"] for f in water["facts"]])
        # both finals already have rows, so none are added from _semester.md
        self.assertEqual(len([i for i in items if i["kind"] == "exam" and "final" in i["title"].lower()]), 2)
        self.assertEqual(len(report["finals"]), 2)
        self.assertTrue(all("matches" in n for n in report["finals"]), report["finals"])

    def test_migration_kind_rules(self):
        cases = [
            ("CS1001A Practical Exam", "exam"),
            ("BA1001 midterm (online assessment)", "exam"),
            ("CS1001A Mock Practical Exam v2 deadline", "assessment"),
            ("BA1001 Quiz 9 due", "assessment"),
            ("BA1001 Tutorial 8 (Data Mining) Part 2 submission", "deadline"),
            ("Restricted elective applications close", "event"),
            ("Chess Club committee recruitment closes", "deadline"),
            ("Project showcase apply by Friday", "deadline"),
            ("Workshop register by Friday", "deadline"),
            ("CS1001A Recitation cancelled", "cancelled"),
            ("Canvas API personal access token expires (90-day max)", "admin"),
            ("Dentist", "event"),
            ("Lift inspection testing", "event"),
        ]
        for title, kind in cases:
            self.assertEqual(migrate.classify(title)[0], kind, title)
        self.assertEqual(migrate.classify("Dentist")[1], "fallback")
        modules = ["BA1001", "IT1001", "MA1001", "CS1001A", "GENE1001"]
        cls = {"id": "c1a551234567", "kind": "class", "module": "CS1001A", "title": "CS1001A Recitation",
               "date": "2026-10-09", "status": "active"}
        rows = [
            {"page": "p", "Date": "2026-10-09", "Time": "5:00 PM - 6:00 PM",
             "Event": "CS1001A Recitation cancelled", "Location": "—", "Notes": "Watch the video"},
            {"page": "p", "Date": "2026-10-10", "Time": "—",
             "Event": "CS1001A Recitation cancelled", "Location": "—", "Notes": "—"},
            {"page": "p", "Date": "2026-12-02", "Time": "—",
             "Event": "Canvas API personal access token expires", "Location": "—", "Notes": ""},
            {"page": "p", "Date": "2026-09-24", "Time": "—", "Event": "Dentist", "Location": "—",
             "Notes": "Added at the user's request"},
        ]
        specs, report = migrate.row_specs(rows, {cls["id"]: cls}, modules, self.lg)
        self.assertEqual((specs[0]["type"], specs[0]["item_id"], specs[0]["fields"]["status"]),
                         ("set_status", cls["id"], "cancelled"))
        ev = specs[1]["fields"]
        self.assertEqual((specs[1]["type"], ev["kind"], ev["status"], ev["obligation"]),
                         ("create", "event", "cancelled", "required"))
        self.assertEqual(ev["facts"], [])
        self.assertEqual(specs[2]["fields"]["kind"], "admin")
        dentist = specs[3]["fields"]
        self.assertEqual((dentist["kind"], dentist["obligation"]), ("event", "optional"))
        self.assertEqual(dentist["facts"][0]["text"], "Added at the user's request")
        self.assertEqual(dentist["facts"][0]["source"]["level"], 5)
        self.assertEqual(report["fallback"], ["2026-09-24 Dentist"])


class ValidationTests(Base):
    def test_apply_validation_rejects_each_bad_field(self):
        iid = create_event(self.lg, "Base", start="10:00", end="11:00")
        cls = ledger.class_id("2026-11-09", "BA1001", "Tutorial", "15:00")
        run_cli(self.lg, "expand-timetable")
        good_item = {"kind": "event", "title": "Ok", "date": "2026-12-10"}

        def create(**kw):
            item = dict(good_item)
            item.update(kw)
            return {"type": "create", "item": item, "source": src()}

        bad = {
            "type": {"type": "delete", "item_id": iid, "source": src()},
            "undo in batch": {"type": "undo", "item_id": iid, "source": src()},
            "kind": create(kind="meeting"),
            "item status": create(status="pending"),
            "set_status status": {"type": "set_status", "item_id": iid, "status": "gone", "source": src()},
            "date format": create(date="10/12/2026"),
            "unreal date": create(date="2026-02-30"),
            "start": create(start="9am"),
            "end before start": create(start="11:00", end="10:00"),
            "update end before existing start": {"type": "update", "item_id": iid,
                                                 "fields": {"end": "09:00"}, "source": src()},
            "empty title": create(title="  "),
            "long title": create(title="x" * 161),
            "missing item_id": {"type": "update", "item_id": "ffffffffffff",
                                "fields": {"venue": "X"}, "source": src()},
            "missing source": {"type": "create", "item": good_item},
            "missing source.type": {"type": "create", "item": good_item, "source": {"ref": "x"}},
            "bad source.type": {"type": "create", "item": good_item, "source": src("rumour")},
            "field not allowed": {"type": "update", "item_id": iid, "fields": {"status": "done"},
                                  "source": src()},
            "obligation": create(obligation="maybe"),
            "unknowns": create(unknowns=["colour"]),
            "names at level 2": {"type": "set_status", "item_id": cls, "status": "cancelled",
                                 "source": src("email", "module_staff")},
        }
        items = self.lg.items()
        for name, op in bad.items():
            self.assertIsNotNone(ledger.validate_operation(op, items), name)
        res = apply_ops(self.lg, *bad.values(), create(title="Good | one\nline"))
        self.assertEqual(len(res["rejected"]), len(bad))
        self.assertEqual(len(res["applied"]), 1)
        made = self.lg.items()[res["applied"][0]["item_id"]]
        self.assertEqual(made["title"], "Good / one line")
        # with names, a level-2 class cancellation validates
        ok = {"type": "set_status", "item_id": cls, "status": "cancelled",
              "names": {"module": "BA1001", "session_type": "Tutorial", "date": "2026-11-09"},
              "source": src("email", "module_staff")}
        self.assertIsNone(ledger.validate_operation(ok, items))
        # source level is computed, never taken from input
        res = apply_ops(self.lg, {"type": "create", "item": good_item,
                                  "source": dict(src("email", "vendor"), level=1)})
        made = self.lg.items()[res["applied"][0]["item_id"]]
        self.assertEqual(made["source"]["level"], 7)


class CliTests(Base):
    def test_add_done_skip_changes(self):
        code, out, _ = run_cli(self.lg, "add", "CS1001A PE", "--date", "2026-12-14", "--start", "14:00",
                               "--end", "15:30", "--venue", "MPH", "--kind", "exam", "--module", "CS1001A",
                               "--fact", "Bring ID")
        self.assertEqual(code, 0)
        res = json.loads(out)
        iid = res["applied"][0]["item_id"]
        it = self.lg.items()[iid]
        self.assertEqual((it["obligation"], it["source"]["level"], it["source"]["type"]),
                         ("required", 1, "manual"))
        exams = (self.v / views.EXAMS).read_text(encoding="utf-8")
        self.assertIn("## CS1001A — CS1001A PE", exams)
        self.assertIn("**Monday 14 Dec 2026, 2:00 PM - 3:30 PM · MPH**", exams)
        self.assertIn("- Bring ID *(the user, 2026-12-04)*", exams)
        self.assertEqual(run_cli(self.lg, "done", iid)[0], 0)
        self.assertEqual(self.lg.items()[iid]["status"], "done")
        self.assertEqual(run_cli(self.lg, "skip", iid)[0], 0)
        self.assertEqual(self.lg.items()[iid]["status"], "skipped")
        code, out, _ = run_cli(self.lg, "changes", "--json")
        ch = json.loads(out)
        self.assertEqual(len(ch["applied"]), 3)
        first = ch["applied"][0]["op_id"]
        code, out, _ = run_cli(self.lg, "changes", "--since", first, "--json")
        self.assertEqual(len(json.loads(out)["applied"]), 2)
        run_cli(self.lg, "undo", ch["applied"][2]["op_id"])
        code, out, _ = run_cli(self.lg, "changes", "--since", "-7d", "--json")
        ch2 = json.loads(out)
        self.assertEqual(len(ch2["applied"]), 2)
        self.assertEqual(len(ch2["undone"]), 1)
        self.assertEqual(run_cli(self.lg, "check")[0], 0)

    def test_dry_run_writes_nothing(self):
        p = self.v / "b.json"
        p.write_text(json.dumps({"operations": [{"type": "create", "source": src(),
                                                 "item": {"kind": "event", "title": "T", "date": "2026-12-10"}}]}))
        code, out, _ = run_cli(self.lg, "apply", "--file", str(p), "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)["applied"]), 1)
        self.assertFalse(self.lg.ops_path.exists())


# ---------------------------------------------------------------------------
# Phase 2: policy, held questions, orders, agenda, patterns, exam sheets
# ---------------------------------------------------------------------------

def email(from_kind="module_staff", from_name="BA1001 teaching team", received="2026-11-06T10:00:00+08:00"):
    return {"type": "email", "ref": "key-1", "from_name": from_name, "from_kind": from_kind,
            "received": received}


def mk_item(kind="event", obligation="required", date="2026-12-10", start=None, end=None, venue=None,
            level=5, title="Thing", module="BA1001", from_name=None):
    return {"id": "a1b2c3d4e5f6", "kind": kind, "module": module, "title": title, "date": date,
            "start": start, "end": end, "venue": venue, "obligation": obligation, "status": "active",
            "moved_to": None, "facts": [], "unknowns": [],
            "source": {"type": "migration", "level": level, "from_name": from_name},
            "created": "2026-12-01T00:00:00+08:00", "updated": "2026-12-01T00:00:00+08:00"}


SRC_BY_LEVEL = {
    1: {"type": "manual", "from_name": "the user"},
    2: {"type": "email", "from_kind": "module_staff", "from_name": "Staff"},
    3: {"type": "canvas", "from_name": "Canvas"},
    4: {"type": "email", "from_kind": "university_office", "from_name": "Registrar"},
    5: {"type": "timetable"},
    6: {"type": "notes"},
    7: {"type": "email", "from_kind": "vendor", "from_name": "Vendor"},
}


def decide(op_type, fields, item=None, lvl=2, orders=None, ctx=None, item_id="a1b2c3d4e5f6"):
    op = {"type": op_type, "item_id": item_id, "fields": fields, "source": dict(SRC_BY_LEVEL[lvl]),
          "actor": "secretary", "note": ""}
    c = {"holidays": {"2026-11-09": "Deepavali (observed)"}}
    if item:
        c["item_level"] = item["source"]["level"]
        c["item_source"] = item["source"]
    c.update(ctx or {})
    return policy.decide(op, item, orders or [], c)


class PolicyTests(unittest.TestCase):
    def test_policy_create_event_or_deadline(self):
        for lvl in range(1, 8):
            for kind in ("event", "deadline"):
                d, info = decide("create", {"kind": kind, "title": "X", "obligation": "required"}, lvl=lvl)
                self.assertEqual(d, policy.APPLY, (kind, lvl))
                self.assertEqual(info["op"]["fields"]["obligation"], "optional" if lvl == 7 else "required")

    def test_policy_create_exam_or_assessment(self):
        for kind in ("exam", "assessment"):
            for lvl in range(1, 8):
                d, _ = decide("create", {"kind": kind, "title": "X"}, lvl=lvl)
                self.assertEqual(d, policy.APPLY if lvl <= 4 else policy.HOLD, (kind, lvl))

    def test_policy_update_same_value_is_noop(self):
        it = mk_item(kind="exam", start="09:00", end="11:00", venue="Hall B", level=5)
        for lvl in (1, 2, 4, 6, 7):
            d, info = decide("update", {"venue": "Hall B"}, it, lvl=lvl)
            self.assertEqual((d, info["reason"], info["template"]), (policy.REJECT, "no change", None), lvl)
        d, _ = decide("update", {"venue": "Hall B", "start": "09:00", "date": "2026-12-10"}, it, lvl=2)
        self.assertEqual(d, policy.REJECT)
        # one differing value makes it a real change (held: it is an exam)
        self.assertEqual(decide("update", {"venue": "Hall B", "start": "10:00"}, it, lvl=2)[0], policy.HOLD)

    def test_update_same_value_through_apply(self):
        it_id = None
        tmp = Path(tempfile.mkdtemp(prefix="ledger-test-"))
        try:
            lg = make_ledger(make_vault(tmp))
            res = apply_ops(lg, {"type": "create", "source": src(), "item": {
                "kind": "exam", "module": "MA1001", "title": "MA1001 final", "date": "2026-12-10",
                "start": "17:00", "end": "19:00", "venue": "Hall F"}})
            it_id = res["applied"][0]["item_id"]
            n = len(lg.read_text().splitlines())
            res = apply_ops(lg, {"type": "update", "item_id": it_id, "fields": {"venue": "Hall F"},
                                 "source": email("module_staff", "MA1001 teaching team")})
            self.assertEqual((res["applied"], res["held"]), ([], []))
            self.assertEqual(res["rejected"][0]["reason"], "no change")
            self.assertEqual(len(lg.read_text().splitlines()), n)
            self.assertEqual(ledger.read_held(lg.held_path), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_policy_update_adds_missing_time_or_venue(self):
        it = mk_item(level=4)
        self.assertEqual(decide("update", {"venue": "LT1"}, it, lvl=2)[0], policy.APPLY)
        self.assertEqual(decide("update", {"start": "10:00"}, it, lvl=4)[0], policy.APPLY)
        self.assertEqual(decide("update", {"start": "10:00"}, it, lvl=6)[0], policy.HOLD)
        exam = mk_item(kind="exam", level=4)
        self.assertEqual(decide("update", {"venue": "Hall F"}, exam, lvl=2)[0], policy.APPLY)

    def test_policy_update_changes_date_time_venue(self):
        it = mk_item(start="10:00", end="11:00", venue="LT1", level=4)
        self.assertEqual(decide("update", {"venue": "LT2"}, it, lvl=2)[0], policy.APPLY)
        self.assertEqual(decide("update", {"date": "2026-12-11"}, it, lvl=6)[0], policy.HOLD)
        exam = mk_item(kind="exam", start="10:00", end="12:00", venue="LT1", level=5)
        for lvl in (1, 2, 4):
            self.assertEqual(decide("update", {"date": "2026-12-11"}, exam, lvl=lvl)[0], policy.HOLD)
        same = mk_item(start="10:00", level=2, from_name="Other staff")
        same["source"]["type"] = "email"
        d, info = decide("update", {"start": "11:00"}, same, lvl=2)
        self.assertEqual(d, policy.HOLD)
        self.assertIn("disagree", info["reason"])

    def test_policy_update_deadline_extension(self):
        dl = mk_item(kind="deadline", start="23:59", level=2)
        for lvl in (1, 2, 3, 4):
            self.assertEqual(decide("update", {"date": "2026-12-12"}, dl, lvl=lvl)[0], policy.APPLY)
        self.assertEqual(decide("update", {"date": "2026-12-12"}, dl, lvl=5)[0], policy.HOLD)
        # moving it earlier is not an extension
        self.assertEqual(decide("update", {"date": "2026-12-08"}, dl, lvl=4)[0], policy.HOLD)

    def test_policy_cancel_class(self):
        cls = mk_item(kind="class", title="BA1001 Tutorial", date="2026-11-02", start="15:00", level=5)
        hol = dict(cls, date="2026-11-09")
        names = {"module": "BA1001", "session_type": "Tutorial", "date": "2026-11-02"}
        self.assertEqual(decide("set_status", {"status": "cancelled"}, cls, lvl=1)[0], policy.APPLY)
        self.assertEqual(decide("set_status", {"status": "cancelled", "names": names}, cls, lvl=2)[0],
                         policy.APPLY)
        wrong = dict(names, module="IT1001")
        self.assertEqual(decide("set_status", {"status": "cancelled", "names": wrong}, cls, lvl=2)[0],
                         policy.HOLD)
        self.assertEqual(decide("set_status", {"status": "cancelled"}, hol, lvl=4)[0], policy.APPLY)
        self.assertEqual(decide("set_status", {"status": "cancelled"}, cls, lvl=4)[0], policy.HOLD)
        d, info = decide("set_status", {"status": "cancelled"}, hol, lvl=6)
        self.assertEqual(d, policy.HOLD)
        self.assertEqual(info["template"]["kind"], "cancel_classes_on_holidays")

    def test_policy_cancel_exam_or_assessment(self):
        for kind in ("exam", "assessment"):
            it = mk_item(kind=kind, level=5)
            self.assertEqual(decide("set_status", {"status": "cancelled"}, it, lvl=1)[0], policy.APPLY)
            for lvl in (2, 3, 4, 5):
                self.assertEqual(decide("set_status", {"status": "cancelled"}, it, lvl=lvl)[0], policy.HOLD)

    def test_policy_email_cannot_close_an_exam(self):
        # 23 Dec 2026: an email may ask, never decide, that an exam is over; other sources are unchanged
        for kind in ("exam", "assessment"):
            it = mk_item(kind=kind, level=5)
            for st in ("done", "skipped", "superseded", "moved"):
                for lvl in (2, 4):
                    d, info = decide("set_status", {"status": st}, it, lvl=lvl)
                    self.assertEqual((d, info["template"]), (policy.HOLD, None), (kind, st, lvl))
                for lvl in (1, 3):
                    self.assertEqual(decide("set_status", {"status": st}, it, lvl=lvl)[0], policy.APPLY)
        self.assertEqual(decide("set_status", {"status": "done"}, mk_item(kind="deadline", level=5), lvl=2)[0],
                         policy.APPLY)

    def test_policy_add_fact(self):
        for obligation in ("optional", "required"):
            it = mk_item(obligation=obligation)
            for lvl in range(1, 8):
                d, info = decide("add_fact", {"fact": {"fact_id": "f", "text": "Bring ID"}}, it, lvl=lvl)
                self.assertEqual(d, policy.APPLY, (obligation, lvl))
                self.assertEqual(bool(info["op"]["fields"]["fact"].get("unconfirmed")), lvl >= 5)

    def test_policy_level7_change_to_required_rejected(self):
        it = mk_item(obligation="required", start="10:00", level=5)
        for t, f in (("update", {"date": "2026-12-11"}), ("update", {"start": "11:00"}),
                     ("update", {"venue": "X"}), ("update", {"title": "Other"}),
                     ("set_status", {"status": "cancelled"})):
            self.assertEqual(decide(t, f, it, lvl=7)[0], policy.REJECT, (t, f))
        # amended 5 Dec 2026: a level-7 detail on a required item is added, unconfirmed
        d, info = decide("add_fact", {"fact": {"fact_id": "f", "text": "x"}}, it, lvl=7)
        self.assertEqual(d, policy.APPLY)
        self.assertTrue(info["op"]["fields"]["fact"]["unconfirmed"])
        self.assertEqual(decide("update", {"venue": "X"}, mk_item(obligation="optional", level=7),
                                lvl=7)[0], policy.APPLY)

    def test_policy_held_question_matching_standing_order(self):
        hol = mk_item(kind="class", title="BA1001 Tutorial", date="2026-11-09", level=5)
        order = {"kind": "cancel_classes_on_holidays", "params": {}, "from": "q1"}
        self.assertEqual(decide("set_status", {"status": "cancelled"}, hol, lvl=6, orders=[order])[0],
                         policy.APPLY)
        pat = {"kind": "expected", "title": "MA1001 Lesson 24",
               "pattern": {"module": "MA1001", "prefix": "Lesson"}}
        self.assertEqual(decide("create", dict(pat), lvl=3)[0], policy.HOLD)
        acc = {"kind": "accept_pattern", "params": {"module": "MA1001", "prefix": "Lesson"}, "from": "q2"}
        self.assertEqual(decide("create", dict(pat), lvl=3, orders=[acc])[0], policy.APPLY)
        skip = {"kind": "skip_matching", "params": {"title_regex": "^NUS Global"}, "from": "q3"}
        d, info = decide("create", {"kind": "event", "title": "NUS Global winter fair",
                                    "obligation": "optional"}, lvl=7, orders=[skip])
        self.assertEqual((d, info["op"]["fields"]["status"]), (policy.APPLY, "skipped"))
        trust = {"kind": "trust_sender", "params": {"from_name": "Vendor", "as_level": 4}, "from": "q4"}
        self.assertEqual(decide("create", {"kind": "exam", "title": "X"}, lvl=7, orders=[trust])[0],
                         policy.APPLY)

    def test_level_table(self):
        rows = [
            ({"type": "manual", "from_kind": "anything"}, 1),
            ({"type": "email", "from_kind": "module_staff"}, 2),
            ({"type": "canvas"}, 3),
            ({"type": "email", "from_kind": "university_office"}, 4),
            ({"type": "calendar"}, 4),
            ({"type": "timetable"}, 5),
            ({"type": "migration"}, 5),
            ({"type": "notes"}, 6),
            ({"type": "scout"}, 7),
        ]
        for kind in ("student_group", "employer", "vendor", "system", "unknown", None):
            rows.append(({"type": "email", "from_kind": kind}, 7))
        rows.append(({"type": "email"}, 7))
        for src, lvl in rows:
            self.assertEqual(policy.level(src), lvl, src)

    def test_level_not_taken_from_input(self):
        self.assertEqual(policy.level({"type": "email", "from_kind": "vendor", "level": 1}), 7)
        self.assertEqual(ledger.full_source({"type": "scout", "level": 2})["level"], 7)
        d, info = decide("create", {"kind": "exam", "title": "X"}, lvl=7)
        self.assertEqual((d, info["op"]["source"]["level"]), (policy.HOLD, 7))


class HeldTests(Base):
    def _exam_from(self, sender="Exam vendor", title="Mystery exam", date="2026-12-15"):
        return {"type": "create", "item": {"kind": "exam", "title": title, "date": date},
                "source": email("vendor", sender)}

    def test_held_question_survives_rebuild(self):
        res = apply_ops(self.lg, self._exam_from())
        self.assertEqual(len(res["held"]), 1)
        qid = res["held"][0]["question_id"]
        self.assertEqual(run_cli(self.lg, "rebuild")[0], 0)
        held = ledger.read_held(self.lg.held_path)
        self.assertEqual([q["id"] for q in held], [qid])
        self.assertIsNone(held[0].get("answered"))
        self.assertEqual(held[0]["options"], ["yes", "no"])
        self.assertTrue(held[0]["text"].endswith("?"))
        # proposing it again asks nothing new
        res = apply_ops(self.lg, self._exam_from())
        self.assertEqual(res["held"], [])
        self.assertIn("already asked", res["rejected"][0]["reason"])

    def test_answer_yes_applies_and_no_discards(self):
        res = apply_ops(self.lg, self._exam_from(title="Exam A"), self._exam_from(title="Exam B"))
        qa, qb = [h["question_id"] for h in res["held"]]
        self.assertEqual(self.lg.items(), {})
        code, out, _ = run_cli(self.lg, "answer", qa, "yes")
        self.assertEqual(code, 0)
        titles = [i["title"] for i in self.lg.items().values()]
        self.assertEqual(titles, ["Exam A"])
        code, out, _ = run_cli(self.lg, "answer", qb, "no")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.lg.items()), 1)
        held = {q["id"]: q for q in ledger.read_held(self.lg.held_path)}
        self.assertEqual((held[qa]["answered"], held[qb]["answered"]), ("yes", "no"))
        self.assertEqual(run_cli(self.lg, "answer", qa, "yes")[0], 1)
        res = apply_ops(self.lg, self._exam_from(title="Exam B"))
        self.assertIn("declined earlier", res["rejected"][0]["reason"])
        self.assertEqual(self.lg.check(), [])
        changes = (self.v / views.CHANGES).read_text(encoding="utf-8")
        self.assertIn(f"answer {qa}: yes", changes)

    def test_order_resolves_later_question(self):
        res = apply_ops(self.lg, self._exam_from(title="Exam A"))
        q = res["held"][0]
        self.assertEqual(q["order_template"],
                         {"kind": "trust_sender", "params": {"from_name": "Exam vendor", "as_level": 4}})
        self.assertEqual(run_cli(self.lg, "answer", q["question_id"], "yes", "--always")[0], 0)
        orders = ledger.read_orders(self.lg.orders_path)
        self.assertEqual(orders[0]["kind"], "trust_sender")
        self.assertEqual(orders[0]["from"], q["question_id"])
        res = apply_ops(self.lg, self._exam_from(title="Exam C"))
        self.assertEqual((len(res["applied"]), res["held"]), (1, []))

    def test_always_requires_template(self):
        migrate.migrate(self.v, self.lg)
        exam = [i for i in self.lg.items().values() if i["title"] == "CS1001A Practical Exam"][0]
        res = apply_ops(self.lg, {"type": "update", "item_id": exam["id"], "fields": {"date": "2026-11-15"},
                                  "source": email()})
        q = res["held"][0]
        self.assertIsNone(q["order_template"])
        code, _, err = run_cli(self.lg, "answer", q["question_id"], "yes", "--always")
        self.assertEqual(code, 1)
        self.assertIn("no standing-order template", err)
        self.assertIsNone(ledger.read_held(self.lg.held_path)[0].get("answered"))
        self.assertEqual(self.lg.items()[exam["id"]]["date"], "2026-11-14")
        self.assertFalse(self.lg.orders_path.exists())


class AgendaTests(Base):
    def test_agenda_merges_canvas_item(self):
        res = apply_ops(self.lg, {"type": "create", "source": src(), "item": {
            "kind": "deadline", "module": "BA1001", "title": "BA1001 Tutorial 3 - Data Visualization",
            "date": "2026-09-14"}})
        iid = res["applied"][0]["item_id"]
        days = ledger.build_agenda(self.v, self.lg.items(), [], _dt.date(2026, 9, 14), _dt.date(2026, 9, 15))
        d14 = days[0]
        self.assertEqual((d14["period"], d14["week"]), ("Instructional", 6))
        tut = [e for e in d14["entries"] if "Tutorial 3" in e["title"]]
        self.assertEqual(len(tut), 1)
        self.assertEqual((tut[0]["id"], tut[0]["submitted"], tut[0]["kind"]), (iid, True, "deadline"))
        days = ledger.build_agenda(self.v, {}, [], _dt.date(2026, 9, 14), _dt.date(2026, 9, 14))
        cv = [e for e in days[0]["entries"] if "Tutorial 3" in e["title"]][0]
        self.assertEqual((cv["kind"], cv["source_type"], cv["start"], cv["source_level"]),
                         ("assessment", "canvas", "09:00", 3))
        keys = {"id", "kind", "module", "title", "start", "end", "venue", "status", "obligation",
                "source_level", "unknowns", "facts_count"}
        self.assertTrue(keys <= set(cv))
        # agenda.json is written on every change: 14 days back, 60 ahead
        written = json.loads(self.lg.agenda_path.read_text(encoding="utf-8"))
        self.assertEqual((written[0]["date"], written[-1]["date"]), ("2026-11-20", "2027-02-02"))

    def test_agenda_excludes_no_submission_titles(self):
        days = ledger.build_agenda(self.v, {}, [], _dt.date(2026, 9, 1), _dt.date(2026, 9, 1))
        titles = [e["title"] for e in days[0]["entries"]]
        self.assertIn("Quiz 2 - Data Visualisation", titles)
        self.assertFalse([t for t in titles if t.startswith("Online Video")])

    def test_agenda_includes_cancelled_classes_marked(self):
        run_cli(self.lg, "expand-timetable")
        days = ledger.build_agenda(self.v, self.lg.items(), [], _dt.date(2026, 11, 9), _dt.date(2026, 11, 9))
        st = {e["title"]: e["status"] for e in days[0]["entries"]}
        self.assertEqual(st["BA1001 Tutorial"], "cancelled")
        code, out, _ = run_cli(self.lg, "agenda", "--from", "2026-11-09", "--to", "2026-11-09")
        self.assertIn("[class] BA1001 Tutorial (cancelled", out)
        self.assertNotIn("BA1001 BA1001", out)
        code, out, _ = run_cli(self.lg, "agenda", "--from", "2026-09-01", "--to", "2026-09-01")
        self.assertIn("[assessment] BA1001 Quiz 2 - Data Visualisation", out)

    def test_clash_reported_not_resolved(self):
        res = apply_ops(self.lg,
                        {"type": "create", "source": src(), "item": {"kind": "event", "title": "Talk A",
                         "module": "BA1001", "date": "2026-12-10", "start": "10:00", "end": "12:00"}},
                        {"type": "create", "source": src(), "item": {"kind": "event", "title": "Seminar B",
                         "module": "MA1001", "date": "2026-12-10", "start": "11:00", "end": "13:00"}})
        self.assertEqual(len(res["clashes"]), 1)
        self.assertEqual({res["clashes"][0]["a"]["title"], res["clashes"][0]["b"]["title"]},
                         {"Talk A", "Seminar B"})
        self.assertEqual({i["status"] for i in self.lg.items().values()}, {"active"})

    def test_duplicate_pair_reported(self):
        res = apply_ops(self.lg,
                        {"type": "create", "source": src(), "item": {"kind": "deadline", "module": "BA1001",
                         "title": "BA1001 Tutorial 10 submission", "date": "2026-12-10"}},
                        {"type": "create", "source": email(), "item": {"kind": "deadline", "module": "BA1001",
                         "title": "Tutorial 10 submission due", "date": "2026-12-11"}})
        self.assertEqual(len(res["possible_duplicates"]), 1)
        self.assertEqual(len(self.lg.items()), 2)


def canvas_upto(v: Path, last_lesson: int) -> None:
    """Rewrite the fixture Canvas table keeping MA1001 Lessons up to last_lesson."""
    out = []
    for line in (FIX / "canvas.md").read_text(encoding="utf-8").splitlines(keepends=True):
        m = re.match(r"^\| Lesson (\d+) \|", line)
        if m and int(m.group(1)) > last_lesson:
            continue
        out.append(line)
    (v / "Sync" / "Canvas" / "assignments.md").write_text("".join(out), encoding="utf-8")


def synthetic_canvas(v: Path, rows: list[tuple[str, str]], module="MA1001") -> None:
    body = "".join(f"| {t} | {due} | — | — | 1.0 | no |\n" for t, due in rows)
    (v / "Sync" / "Canvas" / "assignments.md").write_text(
        f"# Canvas Assignments\n\n## {module} — test\n\n| Assignment | Due | Unlock | Lock | Points | Submitted |\n"
        f"|---|---|---|---|---|---|\n{body}", encoding="utf-8")


def utc(date: str, sgt_hhmm: str) -> str:
    d = _dt.datetime.fromisoformat(f"{date}T{sgt_hhmm}:00+08:00").astimezone(_dt.timezone.utc)
    return d.strftime("%Y-%m-%d %H:%M UTC")


class PatternTests(Base):
    def at(self, y, m, d, h=12):
        lg = make_ledger(self.v, base=_dt.datetime(y, m, d, h, 0, tzinfo=SGT),
                         today=_dt.date(y, m, d))
        return lg

    def plan(self, lg, orders=None):
        rows, _ = ledger.read_timetable(self.v)
        canvas = ledger.read_canvas(self.v, ledger.semester_modules(self.v))
        return patterns.plan(canvas, lg.items(), rows, lg._now(), orders or [])

    ACCEPT = [{"kind": "accept_pattern", "params": {"module": "MA1001", "prefix": "Lesson"}, "from": "q"}]

    def setUp(self):
        super().setUp()
        run_cli(self.lg, "expand-timetable")

    def test_pattern_found_from_real_lesson_table(self):
        p = self.plan(self.lg)
        lessons = [x for x in p["patterns"] if x["prefix"] == "Lesson"]
        self.assertEqual(len(lessons), 1)
        x = lessons[0]
        self.assertEqual((x["module"], x["session_type"], x["count"], x["offset"], x["first_n"], x["last_n"]),
                         ("MA1001", "Lecture", 22, 30, 2, 23))
        self.assertEqual(x["rows"], [(1, "10:00"), (4, "08:00")])
        self.assertFalse([y for y in p["patterns"] if y["prefix"] == "Quiz"])  # Sunday quizzes follow no session
        self.assertEqual(p["proposals"], [])  # semester over
        # as on 12 Nov (Lessons up to 22 in Canvas): Lesson 23 expected Fri 13 Nov 10:30
        canvas_upto(self.v, 22)
        lg = self.at(2026, 11, 12)
        props = self.plan(lg, self.ACCEPT)["proposals"]
        self.assertEqual([(s["fields"]["title"], s["fields"]["date"], s["fields"]["start"]) for s in props],
                         [("MA1001 Lesson 23", "2026-11-13", "10:30")])
        self.assertEqual(props[0]["fields"]["kind"], "expected")

    def test_pattern_needs_four_consecutive(self):
        fri = ["2026-08-14", "2026-08-21", "2026-08-28", "2026-09-04", "2026-09-11"]
        synthetic_canvas(self.v, [(f"Lesson {n}", utc(d, "10:30")) for n, d in zip((1, 2, 3), fri)])
        self.assertEqual(self.plan(self.lg)["patterns"], [])
        synthetic_canvas(self.v, [(f"Lesson {n}", utc(d, "10:30")) for n, d in zip((1, 2, 4, 5), fri)])
        self.assertEqual(self.plan(self.lg)["patterns"], [])
        synthetic_canvas(self.v, [(f"Lesson {n}", utc(d, "10:30")) for n, d in zip((1, 2, 3, 4), fri)])
        self.assertEqual(len(self.plan(self.lg)["patterns"]), 1)

    def test_pattern_spans_rows_of_one_series(self):
        canvas_upto(self.v, 19)
        lg = self.at(2026, 10, 31)
        props = self.plan(lg, self.ACCEPT)["proposals"]
        got = [(s["fields"]["title"], s["fields"]["date"], s["fields"]["start"]) for s in props]
        self.assertEqual(got, [("MA1001 Lesson 20", "2026-11-03", "12:30"),
                               ("MA1001 Lesson 21", "2026-11-06", "10:30"),
                               ("MA1001 Lesson 22", "2026-11-10", "12:30"),
                               ("MA1001 Lesson 23", "2026-11-13", "10:30")])

    def test_pattern_only_on_followed_rows(self):
        fri = ["2026-08-14", "2026-08-21", "2026-08-28", "2026-09-04", "2026-09-11"]
        synthetic_canvas(self.v, [(f"Check {n}", utc(d, "10:20")) for n, d in enumerate(fri, 1)])
        lg = self.at(2026, 9, 12)
        p = self.plan(lg, [{"kind": "accept_pattern", "params": {"module": "MA1001", "prefix": "Check"},
                            "from": "q"}])
        self.assertEqual(p["patterns"][0]["rows"], [(4, "08:00")])
        dates = [s["fields"]["date"] for s in p["proposals"]]
        self.assertTrue(dates)
        self.assertTrue(all(_dt.date.fromisoformat(d).weekday() == 4 for d in dates), dates)
        self.assertEqual(p["proposals"][0]["fields"]["title"], "MA1001 Check 6")
        self.assertEqual(p["proposals"][0]["fields"]["start"], "10:20")

    def test_pattern_rejects_out_of_order_numbers(self):
        fri = ["2026-08-14", "2026-08-21", "2026-08-28", "2026-09-04", "2026-09-11"]
        order = [1, 2, 4, 3, 5]  # Lesson 3 is due after Lesson 4's session
        synthetic_canvas(self.v, [(f"Lesson {n}", utc(d, "10:30")) for n, d in zip(order, fri)])
        self.assertEqual(self.plan(self.lg)["patterns"], [])

    def test_pattern_silent_outside_teaching_weeks(self):
        canvas_upto(self.v, 23)
        for day in ((2026, 11, 14), (2026, 9, 20), (2026, 11, 25)):
            lg = self.at(*day)
            self.assertEqual(self.plan(lg, self.ACCEPT)["proposals"], [], day)

    def test_first_proposal_held_then_order(self):
        canvas_upto(self.v, 19)
        lg = self.at(2026, 10, 31)
        run_cli(lg, "expand-timetable")
        code, out, _ = run_cli(lg, "patterns", "--propose")
        res = json.loads(out)
        self.assertEqual((res["applied"], len(res["held"])), ([], 1))
        q = res["held"][0]
        self.assertEqual(q["text"], "MA1001 has set a Lesson item due 30 minutes after 18 of its lectures. "
                                    "Show the next ones as expected?")
        self.assertEqual(q["order_template"]["kind"], "accept_pattern")
        code, out, _ = run_cli(lg, "patterns", "--propose")
        self.assertEqual(json.loads(out)["held"], [])
        self.assertEqual(run_cli(lg, "answer", q["question_id"], "yes")[0], 0)  # pattern answer is an order
        self.assertEqual(ledger.read_orders(lg.orders_path)[0]["kind"], "accept_pattern")
        code, out, _ = run_cli(lg, "patterns", "--propose")
        res = json.loads(out)
        self.assertEqual(len(res["applied"]), 3)  # Lessons 21-23; Lesson 20 came from the answer
        titles = sorted(i["title"] for i in lg.items().values() if i["kind"] == "expected")
        self.assertEqual(titles, [f"MA1001 Lesson {n}" for n in (20, 21, 22, 23)])

    def _accepted(self, lg):
        lg.dir.mkdir(parents=True, exist_ok=True)
        lg.orders_path.write_text(ledger.ORDERS_HEAD + ledger.order_line(
            "2026-10-31", {"kind": "accept_pattern", "params": {"module": "MA1001", "prefix": "Lesson"}}, "q0"),
            encoding="utf-8")

    def test_expected_superseded_by_real(self):
        canvas_upto(self.v, 19)
        lg = self.at(2026, 10, 31)
        self._accepted(lg)
        run_cli(lg, "patterns", "--propose")
        canvas_upto(self.v, 21)
        lg2 = self.at(2026, 11, 7)
        code, out, _ = run_cli(lg2, "patterns", "--propose")
        res = json.loads(out)
        st = {i["title"]: i["status"] for i in lg2.items().values() if i["kind"] == "expected"}
        self.assertEqual(st, {"MA1001 Lesson 20": "superseded", "MA1001 Lesson 21": "superseded",
                              "MA1001 Lesson 22": "active", "MA1001 Lesson 23": "active"})
        self.assertEqual(lg2.check(), [])

    def test_pattern_retired_after_two_misses(self):
        canvas_upto(self.v, 19)
        lg = self.at(2026, 10, 31)
        self._accepted(lg)
        run_cli(lg, "patterns", "--propose")
        self.assertEqual(self.plan(self.at(2026, 11, 4), self.ACCEPT)["retired"], [])  # one miss
        p = self.plan(self.at(2026, 11, 7), self.ACCEPT)                              # two misses
        self.assertEqual(p["retired"], ["MA1001 Lesson"])
        self.assertEqual(p["proposals"], [])


class ExamSheetTests(Base):
    def test_exam_sheet_format(self):
        res = apply_ops(self.lg,
                        {"type": "create", "source": src(), "facts": ["Bring a calculator"], "item": {
                            "kind": "exam", "module": "MA1001", "title": "MA1001 final exam",
                            "date": "2026-12-08", "start": "17:00", "end": "19:00", "unknowns": ["venue"]}},
                        {"type": "create", "source": src(), "item": {
                            "kind": "exam", "module": "BA1001", "title": "BA1001 midterm",
                            "date": "2026-10-13", "start": "08:30", "end": "09:30", "venue": "LT8"}})
        mid = res["applied"][1]["item_id"]
        final = res["applied"][0]["item_id"]
        apply_ops(self.lg, {"type": "add_fact", "item_id": final, "text": "Pencil for part two",
                            "source": dict(src("notes"), from_name="Slides")})
        self.assertEqual(run_cli(self.lg, "exam-sheets")[0], 0)
        text = (self.v / views.EXAMS).read_text(encoding="utf-8")
        self.assertEqual(text, (
            "# Exams\n" + views.BANNER + "\n"
            "\n## MA1001 — MA1001 final exam\n"
            "**Tuesday 8 Dec 2026, 5:00 PM - 7:00 PM · venue not known**\n"
            "- Bring a calculator *(Tester, 2026-12-04)*\n"
            "- Pencil for part two *(Slides, 2026-12-04)* — unconfirmed\n"
            "Not known yet: venue\n"
            "\n## Past\n"
            "\n### BA1001 — BA1001 midterm\n"
            "**Tuesday 13 Oct 2026, 8:30 AM - 9:30 AM · LT8**\n"))
        self.assertTrue(mid)


class ReplayTests(unittest.TestCase):
    """Fixtures shaped like real cases: the BA1001 email of 6 Nov, the MA1001
    stationery email of 15 Nov, an email moving an exam date."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ledger-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _deepavali(self, with_holiday: bool):
        v = make_vault(self.tmp / ("with" if with_holiday else "without"), holiday=False)
        lg = make_ledger(v, base=_dt.datetime(2026, 11, 6, 18, 0, tzinfo=SGT), today=_dt.date(2026, 11, 6))
        run_cli(lg, "expand-timetable")
        if with_holiday:
            shutil.copy(FIX / "calendar.md", v / "Schedule" / "Academic Calendar.md")
        bt = ledger.class_id("2026-11-09", "BA1001", "Tutorial", "15:00")
        is_ = ledger.class_id("2026-11-09", "IT1001", "Tutorial", "16:00")
        names = {"module": "BA1001", "session_type": "Tutorial", "date": "2026-11-09"}
        s = email("module_staff", "BA1001 teaching team", "2026-11-06T17:12:00+08:00")
        res = apply_ops(lg,
                        {"type": "set_status", "item_id": bt, "status": "cancelled", "names": names,
                         "reason": "No tutorial on the holiday", "source": s},
                        {"type": "set_status", "item_id": is_, "status": "cancelled", "names": names,
                         "reason": "Deepavali (public holiday)", "source": s})
        items = lg.items()
        return res, items[bt]["status"], items[is_]["status"]

    def test_replay_ba1001_deepavali_with_holiday(self):
        res, bt, is_ = self._deepavali(True)
        self.assertEqual((bt, is_), ("cancelled", "cancelled"))
        self.assertEqual(res["held"], [])

    def test_replay_ba1001_deepavali_without_holiday(self):
        res, bt, is_ = self._deepavali(False)
        self.assertEqual((bt, is_), ("cancelled", "active"))
        self.assertEqual(len(res["held"]), 1)
        self.assertEqual(res["held"][0]["text"],
                         "Mark IT1001 Tutorial on Mon 9 Nov as cancelled, as BA1001 teaching team says?")

    def _migrated(self):
        v = make_vault(self.tmp / "m")
        lg = make_ledger(v, base=_dt.datetime(2026, 11, 15, 20, 0, tzinfo=SGT), today=_dt.date(2026, 11, 15))
        migrate.migrate(v, lg)
        exam = [i for i in lg.items().values() if i["title"] == "MA1001 Linear Algebra final exam"][0]
        return v, lg, exam

    def test_replay_ma1001_stationery_fact(self):
        v, lg, exam = self._migrated()
        res = apply_ops(lg, {"type": "add_fact", "item_id": exam["id"],
                             "text": "Pens allowed for part one; pencils for part two",
                             "source": email("module_staff", "MA1001 teaching team", "2026-11-15T09:41:00+08:00")})
        self.assertEqual(len(res["applied"]), 1)
        facts = [f for f in lg.items()[exam["id"]]["facts"] if f["text"].startswith("Pens allowed")]
        self.assertEqual(len(facts), 1)
        self.assertFalse(facts[0].get("unconfirmed"))
        sheet = (v / views.EXAMS).read_text(encoding="utf-8")
        self.assertIn("- Pens allowed for part one; pencils for part two "
                      "*(MA1001 teaching team, 2026-11-15)*", sheet)

    def test_replay_exam_date_move_is_held(self):
        v, lg, exam = self._migrated()
        res = apply_ops(lg, {"type": "update", "item_id": exam["id"], "fields": {"date": "2026-11-25"},
                             "source": email("module_staff", "MA1001 teaching team")})
        self.assertEqual((res["applied"], len(res["held"])), ([], 1))
        self.assertEqual(lg.items()[exam["id"]]["date"], "2026-11-24")
        self.assertIn("date from 2026-11-24 to 2026-11-25", res["held"][0]["text"])

class UnattendedTests(Base):
    """Review 22 Dec 2026: with no person present, apply checks who a change came from."""

    INBOX = ("## Batch: `x`\n\nSchema: 2\n\n"
             "[Header]: **A**\n[From]: Prof A | module_staff\n[Key]: <staff@nus>\n\n"
             "[Header]: **B**\n[From]: Prof A | unknown\n[Key]: <fake@evil> <other@evil>\n")

    def setUp(self):
        super().setUp()
        (Path(self.lg.vault) / "_CHATGPT").mkdir(exist_ok=True)
        (Path(self.lg.vault) / "_CHATGPT" / "email_inbox.md").write_text(self.INBOX, encoding="utf-8")
        res = apply_ops(self.lg, {"type": "create", "source": src("calendar"), "item": {
            "kind": "exam", "title": "Final", "date": "2027-04-28", "module": "BA1001"}})
        self.exam = res["applied"][0]["item_id"]

    def email(self, ref, kind="module_staff"):
        return {"type": "email", "ref": ref, "from_name": "Prof A", "from_kind": kind, "received": None}

    def unattended(self, *ops):
        with mock.patch.dict(os.environ, {ledger_cli.UNATTENDED_ENV: "1"}):
            return apply_ops(self.lg, *ops)

    def cancel(self, source):
        return {"type": "set_status", "item_id": self.exam, "status": "cancelled", "source": source}

    def test_manual_source_is_held_unattended_and_applied_in_a_chat(self):
        res = self.unattended(self.cancel(src("manual")))
        self.assertEqual((len(res["applied"]), len(res["held"])), (0, 1))
        self.assertEqual(len(apply_ops(self.lg, self.cancel(src("manual")))["applied"]), 1)

    def test_sender_kind_comes_from_the_inbox_page(self):
        def level(ref, kind):
            op = {"type": "add_fact", "item_id": self.exam, "text": f"Room {ref}", "source": self.email(ref, kind)}
            op_id = self.unattended(op)["applied"][0]["op_id"]
            return next(o for o in self.lg.load()[1] if o["op_id"] == op_id)["source"]["level"]
        self.assertEqual(level("staff@nus", "vendor"), 2)          # brackets do not matter
        self.assertEqual(level("<fake@evil>", "module_staff"), 7)
        self.assertEqual(level("<not-there@x>", "module_staff"), 7)

    def test_week_ranges(self):
        def on(rule):
            return [w for w in range(1, 14) if ledger.week_active(rule, w)]
        self.assertEqual(on("Weeks 3-13"), list(range(3, 14)))
        self.assertEqual(on("3 to 5, 9\u201310"), [3, 4, 5, 9, 10])
        self.assertEqual(on("Odd weeks 3-11"), [3, 5, 7, 9, 11])
        self.assertEqual(on("Odd weeks only (1,3,5,7,9,11,13)"), [1, 3, 5, 7, 9, 11, 13])
        self.assertEqual(on("Even weeks"), [2, 4, 6, 8, 10, 12])
        self.assertEqual(on("3, 6"), [3, 6])
        self.assertIsNone(ledger.week_active("TBC", 3))


if __name__ == "__main__":
    result = unittest.main(verbosity=2, exit=False).result
    sys.exit(0 if result.wasSuccessful() else 1)

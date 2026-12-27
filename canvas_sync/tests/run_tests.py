#!/usr/bin/env python3
"""canvas_sync test suite (page writing).

Offline: temp folders and fake answers only.
Run: cd canvas_sync && /usr/local/bin/python3 -B tests/run_tests.py
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import canvas_sync  # noqa: E402


COURSES = [{"id": 1, "course_code": "BA1001", "name": "Intro | Analytics", "term": {"name": "S2"}},
           {"id": 2, "course_code": "CS2001", "name": "Programming II", "term": {"name": "S2"}}]


def assignment(i, name):
    return {"id": i, "name": name, "due_at": "2027-02-01T15:59:00Z", "points_possible": 5}


class PageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for name in ("COURSES_OUT", "ASSIGNMENTS_OUT", "STATE_PATH"):
            p = mock.patch.object(canvas_sync, name, os.path.join(self.dir, name))
            p.start()
            self.addCleanup(p.stop)

    def sync(self, by_course):
        def api(path, params, token):
            if path == "/courses":
                return COURSES
            got = by_course[int(path.split("/")[2])]
            if isinstance(got, Exception):
                raise got
            return got
        out = io.StringIO()
        with mock.patch.multiple(canvas_sync, api_get_all=api, load_token=lambda: "t", load_completed_courses=list,
                                 load_schedule_times=list, due_slot=lambda *a: "slot"), \
                contextlib.redirect_stdout(out):
            canvas_sync.main()
        return out.getvalue(), open(canvas_sync.ASSIGNMENTS_OUT).read(), json.load(open(canvas_sync.STATE_PATH))

    def test_pipe_in_a_name_keeps_the_columns(self):
        _, page, _ = self.sync({1: [assignment(1, "Quiz A | B")], 2: []})
        row = next(line for line in page.splitlines() if "Quiz" in line)
        self.assertEqual([c.strip() for c in row.split("|")][1:3], ["Quiz A / B", "2027-02-01 15:59 UTC"])

    def test_failed_course_keeps_its_last_good_rows(self):
        self.sync({1: [assignment(1, "Quiz 1")], 2: [assignment(2, "Lab 1")]})
        for _ in range(2):  # a second failure in a row must not lose them either
            out, page, state = self.sync({1: [assignment(1, "Quiz 1")], 2: RuntimeError("HTTP 500")})
        self.assertEqual(page.count("| Lab 1 | 2027-02-01 15:59 UTC"), 1)
        self.assertIn("ERROR fetching assignments: HTTP 500", page)  # the watchdog's pattern
        self.assertIn("Could not fetch: CS2001.", out)
        self.assertEqual(set(state["assignments"]), {"1", "2"})


if __name__ == "__main__":
    unittest.main()

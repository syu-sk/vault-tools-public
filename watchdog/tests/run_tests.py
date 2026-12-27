#!/usr/bin/env python3
"""watchdog test suite (credential expiry warnings).

Offline: temp folders and fake answers only.
Run: cd watchdog && /usr/local/bin/python3 -B tests/run_tests.py
"""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import watchdog  # noqa: E402


class ExpiryTests(unittest.TestCase):
    def test_each_threshold_once_and_again_for_a_new_date(self):
        state = {"expiry_warned": [14, 7, 3]}  # left over from the old token, no date recorded
        mon = {"expiry_date": "2027-05-20", "expiry_label": "token"}
        day = dt.date(2027, 5, 20)
        self.assertIsNone(watchdog.check_expiry(mon, state, day - dt.timedelta(days=30)))
        self.assertIn("in 14 day(s)", watchdog.check_expiry(mon, state, day - dt.timedelta(days=14)))
        self.assertIsNone(watchdog.check_expiry(mon, state, day - dt.timedelta(days=13)))
        self.assertIn("in 7 day(s)", watchdog.check_expiry(mon, state, day - dt.timedelta(days=7)))
        renewed = {"expiry_date": "2027-11-20", "expiry_label": "token"}
        self.assertIn("in 14 day(s)", watchdog.check_expiry(renewed, state, dt.date(2027, 11, 6)))


if __name__ == "__main__":
    unittest.main()

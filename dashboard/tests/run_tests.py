#!/usr/bin/env python3
"""tests/run_tests.py — offline, fixture-based test suite for the Vault Dashboard (dashboard v2 since Phase 3).

No network, no dependency on the real vault (everything runs against
tests/fixtures/, a hand-built copy of real vault files including today's
real edge cases — see proposal §6 for the acceptance criteria this suite
targets directly).

Run: python3 tests/run_tests.py
Exit code 0 = all passed, 1 = at least one failure.
"""
from __future__ import annotations

import os
import datetime as _dt
import json
import sys
import traceback
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
DASH_DIR = TESTS_DIR.parent
FIXTURES = TESTS_DIR / "fixtures"

sys.path.insert(0, str(DASH_DIR))

import week as week_mod  # noqa: E402
from parsers import canvas, schedule, health, notes, briefs, _util  # noqa: E402
import build  # noqa: E402
import schema2  # noqa: E402
import v2_tests  # noqa: E402

# Dashboard v2: build_data runs ledger_cli.py and intake_cli.py through schema2.run_tool. The suite never
# runs another tool: every build here gets fixture output (or an empty answer) instead.
schema2.run_tool = v2_tests.fixture_runner

SGT = _dt.timezone(_dt.timedelta(hours=8))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((name, condition, detail))


def run_all() -> None:
    # Dashboard v2 cutover (Phase 3): the old-key, old-planner and template.py checks were replaced by the
    # equivalents below; the old Study tab's JavaScript checks were retired (listed in the proposal's §11).
    test_period_recess()
    test_period_teaching_week7()
    test_period_teaching_week8()
    test_period_gap_sunday_no_warning()
    test_period_out_of_range_warns()
    test_it1001_alternation_from_ledger()
    test_gene1001_alternation_from_ledger()
    test_all_weeks_module_every_week_from_ledger()
    test_canvas_cs1001a_empty_table_not_a_warning()
    test_canvas_points_none_vs_zero()
    test_canvas_utc_to_sgt_conversion()
    test_truncated_assignments_warns_but_parses()
    test_scout_health_thresholds()
    test_watchdog_health()
    test_watchdog_monitor_without_status_is_ok()
    test_malformed_watchdog_json_does_not_crash()
    test_opportunities_board_lists()
    test_opportunities_never_opens_candidates_jsonl()
    test_notes_ba1001_tracks()
    test_modules_next_due_and_no_submission()
    test_notes_lecture_and_tutorial_types()
    test_notes_module_with_no_folder()
    test_briefs_latest_section_newest_first()
    test_full_build_recess()
    test_full_build_timestamps_carry_offsets()
    test_full_build_missing_files_still_valid()
    test_log_tail_reads_last_n_lines_oldest_first()
    test_log_tail_missing_file_is_empty_not_a_warning()
    test_llm_cap_parsed_from_rules_md()
    test_llm_cap_missing_file_returns_none_with_warning()
    test_scout_health_merges_llm_cap_into_budget()
    test_dashboard_build_health_ok_by_default()
    test_dashboard_build_health_alert_on_three_consecutive_failures()
    test_dashboard_build_health_ok_after_single_recovery()
    test_full_build_health_rows()
    test_full_build_has_config_and_recent_activity()
    test_unlock_local_and_unlocks_within_1d()
    test_free_blocks_known_day()
    test_free_blocks_day_with_nothing()
    test_free_blocks_class_outside_window_still_counts_committed()
    test_pressure_low_no_load()
    test_pressure_medium_graded_deadline_same_day()
    test_pressure_high_graded_deadline_within_48h()
    test_pressure_ungraded_uses_default_weight()
    test_pressure_ignores_submitted_and_out_of_window()
    test_runway_same_day_deadline()
    test_runway_spans_into_next_day()
    test_runway_skips_overdue_and_submitted()
    test_week_shape_and_label()
    test_full_build_week_populated()
    test_plans_file_written_once()
    test_plans_note_from_week()
    test_record_artifact_publish()
    test_study_parser_statuses()
    test_study_parser_staleness()
    test_study_parser_is_a_pure_consumer()
    test_single_file_has_no_study_data()
    test_single_file_hygiene()
    test_pages_cannot_be_framed_by_other_sites()
    test_no_unfinished_placeholders()
    test_build_check_and_dry_run_line()
    v2_tests.run(check)  # dashboard v2 (tests/v2_tests.py)


# ---------------------------------------------------------------------------
# canvas.py
# ---------------------------------------------------------------------------

def test_canvas_cs1001a_empty_table_not_a_warning():
    by_code, warnings = canvas.parse_assignments(FIXTURES / "Sync/Canvas/assignments.md")
    cs_warnings = [w for w in warnings if "CS1001A" in w]
    check(
        "cs1001a_empty_table_no_warning",
        "CS1001A" in by_code and by_code["CS1001A"] == [] and not cs_warnings,
        f"present={('CS1001A' in by_code)} rows={by_code.get('CS1001A')} warnings={cs_warnings}",
    )


def test_canvas_points_none_vs_zero():
    by_code, warnings = canvas.parse_assignments(FIXTURES / "Sync/Canvas/assignments.md")
    video = next(a for a in by_code["BA1001"] if a["title"].startswith("Online Video: Overview"))
    graded = next(a for a in by_code["BA1001"] if a["title"].startswith("Quiz 1-"))
    check("points_none_for_ungraded_video", video["points"] is None, f"got {video['points']}")
    check("points_numeric_for_graded_quiz", graded["points"] == 15.0, f"got {graded['points']}")


def test_canvas_utc_to_sgt_conversion():
    by_code, warnings = canvas.parse_assignments(FIXTURES / "Sync/Canvas/assignments.md")
    quiz = next(a for a in by_code["BA1001"] if a["title"].startswith("Quiz 1-"))
    # 2026-08-18 00:00 UTC -> 2026-08-18T08:00:00+08:00
    check(
        "utc_to_sgt_offset_correct",
        quiz["due_sgt"] == "2026-08-18T08:00:00+08:00",
        f"got {quiz['due_sgt']}",
    )
    check("due_utc_kept_as_utc", quiz["due_utc"].endswith("+00:00"), f"got {quiz['due_utc']}")


def test_truncated_assignments_warns_but_parses():
    path = FIXTURES / "edge_cases/truncated_assignments/Sync/Canvas/assignments.md"
    by_code, warnings = canvas.parse_assignments(path)
    check("truncated_assignments_produces_warning", len(warnings) > 0, f"warnings={warnings}")
    check(
        "truncated_assignments_still_valid_dict",
        "BA1001" in by_code and isinstance(by_code["BA1001"], list) and len(by_code["BA1001"]) >= 1,
        f"got {by_code}",
    )


# ---------------------------------------------------------------------------
# health.py
# ---------------------------------------------------------------------------

def test_scout_health_thresholds():
    raw, warnings = health.parse_scout_state(FIXTURES / "Sync/Opportunities/.scout_state.json")
    now = _dt.datetime(2026, 9, 19, 22, 0, tzinfo=SGT)
    result, w = health.build_scout_health(raw, now)
    govtech = next(s for s in result["sources"] if s["id"] == "govtech_careersgov")
    mcf = next(s for s in result["sources"] if s["id"] == "mycareersfuture")
    check("single_failure_is_ok_not_alert", govtech["status"] == "ok", f"got {govtech}")
    check("single_failure_has_explanatory_note", govtech["note"] is not None, f"got {govtech['note']}")
    check("zero_failures_no_note", mcf["consecutive_failures"] == 0 and mcf["note"] is None, f"got {mcf}")
    check("overall_ok_when_health_flag_null", result["status"] == "ok", f"got {result['status']}")

    # Edge case: two sources both at consecutive_failures:1 (the exact
    # 19 Sep 2026 real-world scenario the proposal calls out in §2.2/§8.4).
    raw2, w2 = health.parse_scout_state(FIXTURES / "edge_cases/two_failures/Sync/Opportunities/.scout_state.json")
    result2, w3 = health.build_scout_health(raw2, now)
    check(
        "two_sources_at_one_failure_both_ok",
        all(s["status"] == "ok" for s in result2["sources"]),
        f"got {result2['sources']}",
    )

    # A source that actually crosses the alert threshold (3) must alert.
    raw3 = {
        "sources": {"flaky": {"consecutive_failures": 3, "last_success": None, "last_attempt": None}},
        "health_flag": 'ALERT: flaky failed 3x',
        "last_run_completed": "2026-09-19T13:57:03+08:00",
    }
    result3, w4 = health.build_scout_health(raw3, now)
    flaky = result3["sources"][0]
    check("three_failures_is_alert", flaky["status"] == "alert", f"got {flaky}")
    check("health_flag_set_means_overall_alert", result3["status"] == "alert", f"got {result3['status']}")


def test_watchdog_health():
    raw, warnings = health.parse_watchdog_state(FIXTURES / "Sync/Watchdog/.watchdog_state.json")
    now = _dt.datetime(2026, 9, 19, 22, 0, tzinfo=SGT)
    result, w = health.build_watchdog_health(raw, now)
    check(
        "watchdog_both_monitors_ok",
        result["status"] == "ok" and result["monitors"]["canvas_sync"]["status"] == "ok",
        f"got {result}",
    )


def test_watchdog_monitor_without_status_is_ok():
    raw = {
        "last_run": "2026-11-15T11:16:44.394708+00:00",
        "monitors": {
            "canvas_sync": {"status": "ok", "reason": "", "last_check": "2026-11-15T11:16:44.394708+00:00"},
            "vault_snapshot": {"reason": "", "last_check": "2026-11-15T11:16:44.394708+00:00"},
        },
    }
    now = _dt.datetime(2026, 11, 15, 19, 31, tzinfo=SGT)
    result, w = health.build_watchdog_health(raw, now)
    check(
        "watchdog_monitor_without_status_is_ok",
        result["status"] == "ok" and result["monitors"]["vault_snapshot"]["status"] == "ok",
        f"got {result}",
    )
    raw["monitors"]["vault_snapshot"]["status"] = "alerting"
    result, w = health.build_watchdog_health(raw, now)
    check("watchdog_alerting_monitor_still_alerts", result["status"] == "alert", f"got {result}")


def test_malformed_watchdog_json_does_not_crash():
    raw, warnings = health.parse_watchdog_state(FIXTURES / "edge_cases/missing_watchdog/Sync/Watchdog/.watchdog_state.json")
    check("malformed_json_returns_none_not_exception", raw is None, f"got {raw}")
    check("malformed_json_produces_warning", len(warnings) > 0, f"warnings={warnings}")


# ---------------------------------------------------------------------------
# health.py — Phase 1 additions: log tails, LLM cap, dashboard_build
# ---------------------------------------------------------------------------

def test_log_tail_reads_last_n_lines_oldest_first():
    lines, warnings = health.read_log_tail(FIXTURES / "Sync/Opportunities/.scout.log", n=2)
    check(
        "log_tail_last_n_oldest_first",
        lines == [
            "2026-09-19T21:56:38+08:00 mycareersfuture: OK (fetched 47, new 0, merged 47, filtered 0, kept 0)",
            "2026-09-19T21:56:38+08:00 tg_channels: OK (fetched 31, new 0, merged 31, filtered 0, kept 0)",
        ],
        f"got {lines}",
    )
    check("log_tail_no_warning_on_success", warnings == [], f"got {warnings}")


def test_log_tail_missing_file_is_empty_not_a_warning():
    lines, warnings = health.read_log_tail(FIXTURES / "Sync/Opportunities/DOES_NOT_EXIST.log")
    check("log_tail_missing_file_empty", lines == [], f"got {lines}")
    check("log_tail_missing_file_no_warning", warnings == [], f"got {warnings}")


def test_llm_cap_parsed_from_rules_md():
    cap, warnings = health.parse_llm_cap(FIXTURES / "Sync/Opportunities/rules.md")
    check("llm_cap_parsed_correctly", cap == 12, f"got {cap}")
    check("llm_cap_no_warning_on_success", warnings == [], f"got {warnings}")


def test_llm_cap_missing_file_returns_none_with_warning():
    cap, warnings = health.parse_llm_cap(FIXTURES / "Sync/Opportunities/DOES_NOT_EXIST.md")
    check("llm_cap_missing_file_is_none", cap is None, f"got {cap}")
    check("llm_cap_missing_file_no_crash", isinstance(warnings, list), f"got {warnings}")


def test_scout_health_merges_llm_cap_into_budget():
    raw, _ = health.parse_scout_state(FIXTURES / "Sync/Opportunities/.scout_state.json")
    now = _dt.datetime(2026, 9, 19, 22, 0, tzinfo=SGT)
    result, w = health.build_scout_health(raw, now, llm_cap=12)
    check(
        "scout_llm_budget_has_cap_and_calls_today",
        result["llm_budget"] == {"date": "2026-09-19", "calls_today": 2, "cap": 12},
        f"got {result['llm_budget']}",
    )


def test_dashboard_build_health_ok_by_default():
    tail, w = health.read_log_tail(FIXTURES / "Sync/Dashboard/.build.log")
    result = health.build_dashboard_build_health(tail, "2026-09-20T09:00:00+08:00", 3)
    check(
        "dashboard_build_ok_with_clean_history",
        result["status"] == "ok" and result["recent_failures"] == 0 and result["warning_count"] == 3,
        f"got {result}",
    )
    check("dashboard_build_last_build_is_generated_at", result["last_build"] == "2026-09-20T09:00:00+08:00", f"got {result}")


def test_dashboard_build_health_alert_on_three_consecutive_failures():
    tail, w = health.read_log_tail(FIXTURES / "edge_cases/build_failing_streak/Sync/Dashboard/.build.log")
    result = health.build_dashboard_build_health(tail, "2026-09-20T09:00:00+08:00", 0)
    check(
        "dashboard_build_alert_on_three_failures",
        result["status"] == "alert" and result["recent_failures"] == 3,
        f"got {result}",
    )


def test_dashboard_build_health_ok_after_single_recovery():
    tail, w = health.read_log_tail(FIXTURES / "edge_cases/build_recovering_once/Sync/Dashboard/.build.log")
    result = health.build_dashboard_build_health(tail, "2026-09-20T09:00:00+08:00", 0)
    check(
        "dashboard_build_ok_after_recovering_from_one_failure",
        result["status"] == "ok" and result["recent_failures"] == 0,
        f"got {result} (most recent line is the recovery OK, so trailing-failure count is 0)",
    )


# ---------------------------------------------------------------------------
# briefs.py
# ---------------------------------------------------------------------------

def test_briefs_latest_section_newest_first():
    result, warnings = briefs.parse_latest_brief(FIXTURES / "Briefs", _dt.date(2026, 9, 19))
    check(
        "briefs_picks_newest_section",
        result is not None and result["timestamp"].startswith("Saturday, 19 September 2026"),
        f"got {result}",
    )
    check(
        "briefs_splits_subsections",
        "systems" in result["sections"] and "classes" in result["sections"] and "emails" in result["sections"],
        f"got {list(result['sections'].keys()) if result else None}",
    )


# ---------------------------------------------------------------------------
# full build.py integration
# ---------------------------------------------------------------------------

def test_full_build_has_config_and_recent_activity():
    now = _dt.datetime(2026, 9, 19, 22, 0, tzinfo=SGT)
    data, warnings = build.build_data(FIXTURES, now)
    check(
        "full_build_config_present",
        data["config"]["staleness_threshold_hours"] == 6
        and data["config"]["working_window_start"] == "08:00"
        and data["config"]["working_window_end"] == "22:00",
        f"got {data.get('config')}",
    )
    ra = data["health"]["recent_activity"]
    check(
        "full_build_recent_activity_present",
        len(ra["scout_log_tail"]) > 0 and len(ra["build_log_tail"]) > 0,
        f"got {ra}",
    )
    json.dumps(data)  # still fully serializable with the new fields


# ---------------------------------------------------------------------------
# week.py — pressure
# ---------------------------------------------------------------------------

def test_pressure_low_no_load():
    bucket, score = week_mod.compute_day_pressure(_dt.date(2026, 9, 28), 1.0, [])
    check("pressure_low_no_load", bucket == "low" and score == 1.0, f"got {bucket} {score}")


def test_pressure_medium_graded_deadline_same_day():
    # committed 3.0h + one 20-point item due same day (weight 2.0) = 5.0 -> medium.
    assignments = [{"submitted": False, "due_local": "2026-09-28T20:00:00+08:00", "points": 20.0}]
    bucket, score = week_mod.compute_day_pressure(_dt.date(2026, 9, 28), 3.0, assignments)
    check("pressure_medium_graded_same_day", bucket == "medium" and score == 5.0, f"got {bucket} {score}")


def test_pressure_high_graded_deadline_within_48h():
    # committed 3.0h + one 60-point item due the NEXT day (still within the
    # 48h window starting at this day's midnight) = weight 6.0, score 9.0 -> high.
    assignments = [{"submitted": False, "due_local": "2026-09-29T09:00:00+08:00", "points": 60.0}]
    bucket, score = week_mod.compute_day_pressure(_dt.date(2026, 9, 28), 3.0, assignments)
    check("pressure_high_graded_next_day", bucket == "high" and score == 9.0, f"got {bucket} {score}")


def test_pressure_ungraded_uses_default_weight():
    # Points: null -> flat 1.5 weight, not zero.
    assignments = [{"submitted": False, "due_local": "2026-09-28T09:00:00+08:00", "points": None}]
    bucket, score = week_mod.compute_day_pressure(_dt.date(2026, 9, 28), 0.0, assignments)
    check("pressure_ungraded_default_weight", bucket == "low" and score == 1.5, f"got {bucket} {score}")


def test_pressure_ignores_submitted_and_out_of_window():
    assignments = [
        {"submitted": True, "due_local": "2026-09-28T09:00:00+08:00", "points": 100.0},  # submitted -> ignored
        {"submitted": False, "due_local": "2026-10-05T09:00:00+08:00", "points": 100.0},  # outside 48h -> ignored
        {"submitted": False, "due_local": None, "points": 100.0},  # no due date -> ignored
    ]
    bucket, score = week_mod.compute_day_pressure(_dt.date(2026, 9, 28), 2.0, assignments)
    check("pressure_ignores_submitted_and_out_of_window", bucket == "low" and score == 2.0, f"got {bucket} {score}")


def test_plans_file_written_once():
    import tempfile
    now = _dt.datetime(2026, 9, 21, 9, 0, tzinfo=SGT)
    data, _ = build.build_data(FIXTURES, now)
    with tempfile.TemporaryDirectory() as tmp:
        vault_root = Path(tmp)
        path1 = build._write_weekly_plan_note(vault_root, data, now)
        check("plans_file_written_first_time", path1 is not None and path1.exists(), f"got {path1}")
        original_text = path1.read_text(encoding="utf-8") if path1 else None
        # Hand-edit it, then run again "the same ISO week" — must be left alone.
        if path1:
            path1.write_text(original_text + "\n<!-- the user's own note -->\n", encoding="utf-8")
        path2 = build._write_weekly_plan_note(vault_root, data, now)
        check("plans_file_not_rewritten_second_time", path2 is None, f"got {path2}")
        still_has_note = "the user's own note" in (path1.read_text(encoding="utf-8") if path1 else "")
        check("plans_file_hand_edit_preserved", still_has_note)


def test_record_artifact_publish():
    # Phase 3: --record-artifact-publish is the *only* sanctioned way to
    # touch .build_state.json outside a full build (DATA_CONTRACT.md §15) —
    # build.py must stay its sole writer even for this narrow operation.
    import tempfile
    now = _dt.datetime(2026, 9, 22, 9, 0, tzinfo=SGT)
    with tempfile.TemporaryDirectory() as tmp:
        vault_root = Path(tmp)
        state_path = vault_root / "Sync" / "Dashboard" / ".build_state.json"

        # First call on a vault with no prior .build_state.json at all.
        rc1 = build._record_artifact_publish(vault_root, "https://claude.ai/artifact/AAA", now)
        check("record_artifact_publish_exit_ok", rc1 == 0, f"got {rc1}")
        state1 = json.loads(state_path.read_text(encoding="utf-8"))
        check("record_artifact_publish_url_set", state1["last_artifact_publish"]["url"] == "https://claude.ai/artifact/AAA")
        check("record_artifact_publish_version_starts_at_1", state1["last_artifact_publish"]["version"] == 1, f"got {state1}")

        # A real build's own fields must survive a subsequent record call untouched.
        state1["last_build"] = "2026-09-20T10:00:00+08:00"
        state1["warnings"] = ["some prior warning"]
        state_path.write_text(json.dumps(state1), encoding="utf-8")
        rc2 = build._record_artifact_publish(vault_root, "https://claude.ai/artifact/AAA", now)
        check("record_artifact_publish_second_call_ok", rc2 == 0)
        state2 = json.loads(state_path.read_text(encoding="utf-8"))
        check("record_artifact_publish_version_increments", state2["last_artifact_publish"]["version"] == 2, f"got {state2}")
        check("record_artifact_publish_preserves_last_build", state2.get("last_build") == "2026-09-20T10:00:00+08:00", f"got {state2}")
        check("record_artifact_publish_preserves_warnings", state2.get("warnings") == ["some prior warning"], f"got {state2}")

        # A normal build's own carry-forward path must pick up what this recorded.
        dashboard_dir = vault_root / "Sync" / "Dashboard"
        prior = build._load_prior_artifact_publish(dashboard_dir)
        check("load_prior_artifact_publish_sees_recorded_value", prior == state2["last_artifact_publish"], f"got {prior}")


# ---------------------------------------------------------------------------
# Study Engine 2.0 — Phase 2 (Study tab plumbing, local-only gating)
# ---------------------------------------------------------------------------

def _vault_root():
    """Where the Obsidian vault is. OBS_VAULT_ROOT wins; then
    the usual folders. Never raises."""
    import os as _os
    for _c in (_os.environ.get("OBS_VAULT_ROOT"),
               os.path.expanduser("~/vault"),
               _os.path.expanduser("~/Documents/vault")):
        if _c and _os.path.isdir(_c):
            return _os.path.abspath(_c)
    return os.path.expanduser("~/vault")

GOLDEN = FIXTURES / "contracts" / "study-export.v1.example.json"


def _study_golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def _write_export(vault_root: Path, obj) -> Path:
    p = vault_root / "Study" / "_export" / "study_export.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    return p


def _touch(path: Path, ts: float) -> None:
    import os
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("x\n", encoding="utf-8")
    os.utime(path, (ts, ts))


def test_study_parser_statuses():
    import tempfile
    from parsers import study as sp
    now = _dt.datetime(2026, 10, 1, 9, 0, tzinfo=SGT)
    golden = _study_golden()
    gen_ts = _dt.datetime.fromisoformat(golden["generated_at"]).timestamp()

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # missing
        payload, warns = sp.parse_study_export(root, now)
        check("study_parser_missing_status", payload["status"] == "missing" and payload["export"] is None, f"got {payload}")
        check("study_parser_missing_message_exact", payload["message"] == (
            "Study data unavailable — the Study Engine has not exported yet. "
            "Run: python3 -B Study/_engine/study.py export"), payload["message"])
        check("study_parser_missing_warns_with_prefix", len(warns) == 1 and warns[0].startswith("study: "), f"got {warns}")

        # ok on the golden
        _write_export(root, golden)
        payload, warns = sp.parse_study_export(root, now)
        check("study_parser_ok_on_golden", payload["status"] == "ok" and payload["message"] == ""
              and len(payload["export"]["cards"]) == 7 and payload["generated_at"] == golden["generated_at"]
              and warns == [], f"got {payload['status']} {warns}")

        # invalid: bad JSON / wrong contract / required key missing / bad version type
        _write_export(root, "{not json")
        payload, warns = sp.parse_study_export(root, now)
        check("study_parser_invalid_bad_json", payload["status"] == "invalid" and payload["export"] is None
              and payload["message"].startswith("Study export could not be read (")
              and payload["message"].endswith("). Run study.py export; if it persists, run study.py check.")
              and len(warns) == 1, f"got {payload}")
        _write_export(root, dict(golden, contract="something-else"))
        payload, _w = sp.parse_study_export(root, now)
        check("study_parser_invalid_wrong_contract", payload["status"] == "invalid", f"got {payload['status']}")
        trimmed = {k: v for k, v in golden.items() if k != "fsrs"}
        _write_export(root, trimmed)
        payload, _w = sp.parse_study_export(root, now)
        check("study_parser_invalid_missing_required_key", payload["status"] == "invalid" and "fsrs" in payload["message"],
              f"got {payload}")
        _write_export(root, dict(golden, schema_version="1"))
        payload, _w = sp.parse_study_export(root, now)
        check("study_parser_invalid_non_int_schema_version", payload["status"] == "invalid", f"got {payload['status']}")

        # unsupported
        _write_export(root, dict(golden, schema_version=2))
        payload, warns = sp.parse_study_export(root, now)
        check("study_parser_unsupported_schema_v2", payload["status"] == "unsupported" and payload["export"] is None
              and payload["message"] == "Study export is schema v2; this dashboard reads v1. "
                                        "Update the dashboard (see Control/contracts.md)." and len(warns) == 1,
              f"got {payload}")


def test_study_parser_staleness():
    import tempfile
    from parsers import study as sp
    now = _dt.datetime(2026, 10, 1, 9, 0, tzinfo=SGT)
    golden = _study_golden()
    gen_ts = _dt.datetime.fromisoformat(golden["generated_at"]).timestamp()

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_export(root, golden)
        deck = root / "Study" / "Y1S1" / "MA1001" / "Cards" / "C01 - Test.md"
        _touch(deck, gen_ts - 3600)
        payload, _w = sp.parse_study_export(root, now)
        check("study_parser_not_stale_when_sources_older", payload["status"] == "ok", f"got {payload['status']}")

        # a Review/ sheet that is newer must NOT make the export stale
        _touch(root / "Study" / "Review" / "2026-10-01.md", gen_ts + 3600)
        payload, _w = sp.parse_study_export(root, now)
        check("study_parser_review_sheet_edit_is_not_stale", payload["status"] == "ok", f"got {payload['status']}")

        # a deck edited 2 minutes after generated_at makes it stale; export kept; stale is not a warning
        _touch(deck, gen_ts + 120)
        payload, warns = sp.parse_study_export(root, now)
        check("study_parser_stale_after_deck_edit", payload["status"] == "stale" and payload["export"] is not None
              and payload["newest_source"] is not None and payload["newest_source"].endswith("+08:00")
              and payload["message"].startswith("Study data is older than your latest review or deck edit."),
              f"got {payload['status']} {payload['newest_source']}")
        check("study_parser_stale_is_not_a_warning", warns == [], f"got {warns}")

        # within the 60 s grace -> still ok
        _touch(deck, gen_ts + 30)
        payload, _w = sp.parse_study_export(root, now)
        check("study_parser_within_grace_is_ok", payload["status"] == "ok", f"got {payload['status']}")


def test_study_parser_is_a_pure_consumer():
    import ast
    src_path = DASH_DIR / "parsers" / "study.py"
    src = src_path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    bad_imports = [m for m in imported if m.split(".")[0] in ("study", "subprocess") or "_engine" in m]
    check("study_parser_has_no_cross_project_imports", not bad_imports, f"got {bad_imports}")
    check("study_parser_never_uses_subprocess", "subprocess" not in src)
    check("study_parser_has_no_import_study_text", "import study" not in src)
    # `_engine` may appear only inside the user-facing "Run: ..." hint the spec mandates verbatim
    stray = [ln for ln in src.splitlines() if "_engine" in ln and "Run: python3 -B Study/_engine/study.py export" not in ln]
    check("study_parser_engine_path_only_in_user_hint", not stray, f"got {stray}")


# ---------------------------------------------------------------------------
# Dashboard v2 cutover (proposal 2026-11-16-dashboard-v2, Phase 3): equivalents of the checks that read the
# old keys, the old timetable planner and template.py. Each says which old check it replaces (also listed in
# the proposal's §11).
# ---------------------------------------------------------------------------

WINDOW = ("08:00", "22:00")
NOW_RECESS = _dt.datetime(2026, 9, 19, 22, 0, tzinfo=SGT)


def _old_calendar():
    rows, warnings = schedule.parse_academic_calendar(FIXTURES / "Schedule/Academic Calendar.md")
    assert not warnings, warnings
    return rows


def _period(day):
    w = []
    return schema2.build_period(_old_calendar(), day, w), w


# was test_week_resolution_recess
def test_period_recess():
    p, w = _period(_dt.date(2026, 9, 19))
    check("period_recess", p["name"] == "recess" and p["week"] is None and not w, f"got {p} {w}")


# was test_week_resolution_instructional_odd
def test_period_teaching_week7():
    p, w = _period(_dt.date(2026, 9, 28))
    check("period_teaching_week7", p["name"] == "teaching" and p["week"] == 7 and not w, f"got {p} {w}")


# was test_week_resolution_instructional_even
def test_period_teaching_week8():
    p, w = _period(_dt.date(2026, 10, 5))
    check("period_teaching_week8", p["name"] == "teaching" and p["week"] == 8 and not w, f"got {p} {w}")


# was test_week_resolution_between_terms_gap_no_warning: the Sunday between two teaching weeks belongs to the
# teaching span (week 7) and raises no warning.
def test_period_gap_sunday_no_warning():
    p, w = _period(_dt.date(2026, 10, 4))
    check("period_gap_sunday_no_warning", p["name"] == "teaching" and p["week"] == 7 and w == [], f"got {p} {w}")


# was test_week_resolution_truly_out_of_range_still_warns
def test_period_out_of_range_warns():
    p, w = _period(_dt.date(2030, 1, 1))
    check("period_out_of_calendar_warns", p["name"] == "vacation" and len(w) == 1, f"got {p} {w}")


def _ledger_week_classes(monday: str) -> dict:
    """The classes the v2 `week` draws for one week of the 9 Nov fixture's ledger agenda (weeks 11 to 13)."""
    raw = json.loads((FIXTURES / "v2/2026-11-09/_cli/agenda.json").read_text(encoding="utf-8"))
    agenda = schema2.build_agenda(raw, {})
    wk = week_mod.build_agenda_week(agenda, [], {"name": "teaching", "week": None},
                                    _dt.datetime.fromisoformat(f"{monday}T08:00:00+08:00"), WINDOW)
    return {d["date"]: [b["title"] for b in d["blocks"] if b["kind"] == "class"] for d in wk["days"]}


# was test_it1001_alternation: the odd/even pattern now comes from the ledger's agenda; the week passes it through.
def test_it1001_alternation_from_ledger():
    w11, w12 = _ledger_week_classes("2026-10-26"), _ledger_week_classes("2026-11-02")
    check("it1001_tutorial_on_odd_week11_monday", "IT1001 Tutorial" in w11["2026-10-26"], f"got {w11['2026-10-26']}")
    check("it1001_absent_even_week12_monday", not any(t.startswith("IT1001") for t in w12["2026-11-02"]),
          f"got {w12['2026-11-02']}")
    check("it1001_online_on_even_week12_thursday", w12["2026-11-05"] == ["IT1001 Online"], f"got {w12['2026-11-05']}")


# was test_gene1001_alternation
def test_gene1001_alternation_from_ledger():
    w11, w12 = _ledger_week_classes("2026-10-26"), _ledger_week_classes("2026-11-02")
    check("gene1001_tutorial_present_odd_week11", "GENE1001 Tutorial" in w11["2026-10-28"], f"got {w11['2026-10-28']}")
    check("gene1001_tutorial_absent_even_week12", "GENE1001 Tutorial" not in w12["2026-11-04"], f"got {w12['2026-11-04']}")
    check("gene1001_lecture_every_week",
          "GENE1001 Lecture" in w11["2026-10-27"] and "GENE1001 Lecture" in w12["2026-11-03"],
          f"{w11['2026-10-27']} / {w12['2026-11-03']}")


# was test_all_weeks_module_every_week
def test_all_weeks_module_every_week_from_ledger():
    w11, w12 = _ledger_week_classes("2026-10-26"), _ledger_week_classes("2026-11-02")
    check("ba1001_tutorial_present_both_weeks",
          "BA1001 Tutorial" in w11["2026-10-26"] and "BA1001 Tutorial" in w12["2026-11-02"],
          f"{w11['2026-10-26']} / {w12['2026-11-02']}")


def _board(n_opportunities=30):
    items = [{"id": f"o{i:03d}", "kind": "job", "role": f"Role {i}", "company": "Co", "link": "https://example.com",
              "dest": "opportunities", "score": i, "components": [{"name": "fit", "points": i, "detail": "d"}],
              "facts": {"deadline": None}, "listing": {"status": "open"}, "user_status": None}
             for i in range(n_opportunities)]
    items += [{"id": f"w{i}", "dest": "watchlist", "score": 1} for i in range(2)]
    items += [{"id": f"q{i}", "dest": "needs_review", "score": 1} for i in range(4)]
    items += [{"id": "h1", "dest": "hidden", "score": 99}, {"id": "a1", "dest": "archived", "score": 99}]
    return {"generated_at": "2026-09-19T21:00:00+08:00", "items": items}


# was test_opportunities_hidden_id_and_cap and test_opportunities_watchlist_and_needs_review_full_lists
def test_opportunities_board_lists():
    board = _board()
    o = schema2.build_opportunities(board)
    ids = [i["id"] for i in o["items"]]
    check("opportunities_every_item_keeps_its_id", all(ids) and len(ids) == len(set(ids)), f"got {ids}")
    check("opportunities_no_cap", o["counts"]["opportunities"] == 30 and len(ids) == 36, f"got {o['counts']} {len(ids)}")
    check("opportunities_hidden_and_archived_left_out", "h1" not in ids and "a1" not in ids, f"got {ids}")
    check("watchlist_count_correct", o["counts"]["watchlist"] == 2, f"got {o['counts']}")
    check("quarantined_count_is_needs_review", o["counts"]["quarantined"] == 4, f"got {o['counts']}")
    check("opportunities_items_copied_whole", o["items"][0] == board["items"][0], f"got {o['items'][0]}")


# was test_opportunities_never_opens_candidates_jsonl (now through the whole build)
def test_opportunities_never_opens_candidates_jsonl():
    import builtins
    import pathlib as _pathlib
    import tempfile
    touched = {"hit": False}
    real_read_text, real_open = _pathlib.Path.read_text, builtins.open

    def guarded_read_text(self, *a, **kw):
        if self.name == "candidates.jsonl":
            touched["hit"] = True
            raise AssertionError("candidates.jsonl must never be opened by the dashboard build")
        return real_read_text(self, *a, **kw)

    def guarded_open(file, *a, **kw):
        if str(file).endswith("candidates.jsonl"):
            touched["hit"] = True
            raise AssertionError("candidates.jsonl must never be opened by the dashboard build")
        return real_open(file, *a, **kw)

    with tempfile.TemporaryDirectory() as tmp:
        sync_opp = Path(tmp) / "Sync" / "Opportunities"
        sync_opp.mkdir(parents=True)
        (sync_opp / "board.json").write_text(json.dumps(_board(3)), encoding="utf-8")
        (sync_opp / "candidates.jsonl").write_text('{"poison": true}\n' * 5, encoding="utf-8")
        _pathlib.Path.read_text, builtins.open = guarded_read_text, guarded_open
        try:
            data, _w = build.build_data(Path(tmp), NOW_RECESS)
        finally:
            _pathlib.Path.read_text, builtins.open = real_read_text, real_open
    check("candidates_jsonl_never_opened", not touched["hit"])
    check("board_json_read_by_build", data["opportunities"]["counts"]["opportunities"] == 3, f"got {data['opportunities']['counts']}")


# was test_notes_ba1001_split_tracks
def test_notes_ba1001_tracks():
    w = []
    items = notes.list_module_notes(FIXTURES, FIXTURES / "Documents/Y1S1/BA1001", w)
    tracks = [n["track"] for n in items]
    check("ba1001_tracks_split_lab_lec", tracks.count("lab") == 2 and tracks.count("lecture") == 1, f"got {items}")
    check("ba1001_note_count", len(items) == 3 and not w, f"got {len(items)} {w}")
    check("ba1001_note_paths_vault_relative", all(n["path"].startswith("Documents/Y1S1/BA1001/") for n in items),
          f"got {[n['path'] for n in items]}")


# was test_notes_counts_lecture_and_tutorial_types
def test_notes_lecture_and_tutorial_types():
    w = []
    items = notes.list_module_notes(FIXTURES / "edge_cases", FIXTURES / "edge_cases/notes_types", w)
    check("notes_lecture_and_tutorial_listed_cheatsheet_not",
          sorted(n["title"] for n in items) == ["Sample lecture", "Sample tutorial"] and not w, f"got {items} {w}")


# was test_notes_module_with_no_folder
def test_notes_module_with_no_folder():
    w = []
    items = notes.list_module_notes(FIXTURES, FIXTURES / "Documents/Y1S1/DOES_NOT_EXIST", w)
    check("missing_module_folder_empty_not_warning", items == [] and not w, f"got {items} {w}")


# was test_modules_next_due_is_future_and_no_submission_excluded
def test_modules_next_due_and_no_submission():
    now = v2_tests.at("2026-11-14")
    data, _w = build.build_data(FIXTURES / "v2/2026-11-14", now, runner=v2_tests.fixture_runner)
    past = [m["code"] for m in data["modules"] if m["next_due"] and m["next_due"]["days_left"] < 0]
    check("modules_next_due_never_in_the_past", not past and any(m["next_due"] for m in data["modules"]), f"past {past}")
    old, _ = build.build_data(FIXTURES, _dt.datetime(2026, 11, 15, 19, 31, tzinfo=SGT))
    check("modules_have_overdue_count",
          all(isinstance(m.get("overdue_count"), int) and m["overdue_count"] >= 0 for m in old["modules"]),
          f"got {[(m['code'], m.get('overdue_count')) for m in old['modules']]}")
    by_code, _w = canvas.parse_assignments(FIXTURES / "Sync/Canvas/assignments.md")
    nosub = build._no_submission_matcher({"no_submission_regex": build.DEFAULT_NO_SUBMISSION_REGEX}, [])
    rows = build.canvas_assignments(by_code, _dt.datetime(2026, 11, 15, 19, 31, tzinfo=SGT), nosub)
    flagged = [a for a in rows if a["no_submission"]]
    check("no_submission_items_flagged_and_never_overdue",
          len(flagged) >= 1 and all(a["urgency"] == "no_submission" and not a["submitted"] for a in flagged),
          f"got {[(a['title'], a['urgency']) for a in flagged][:5]}")
    check("online_video_titles_are_no_submission",
          all(a["no_submission"] for a in rows if a["title"].startswith("Online Video:") and not a["submitted"]),
          "an unsubmitted Online Video item was not flagged")
    check("no_submission_items_not_in_the_planner",
          not any(d["title"] in {a["title"] for a in flagged} for d in week_mod.canvas_deadlines(rows)))
    check("ba1001_still_present", "BA1001" in {m["code"] for m in old["modules"]}, f"codes {[m['code'] for m in old['modules']]}")


# was test_full_build_dry_run_recess
def test_full_build_recess():
    data, _w = build.build_data(FIXTURES, NOW_RECESS)
    check("full_build_recess_period", data["period"]["name"] == "recess", f"got {data['period']}")
    check("full_build_week_number_null", data["period"]["week"] is None, f"got {data['period']}")
    check("full_build_has_academic_modules", [m["code"] for m in data["modules"]] ==
          ["BA1001", "CFG1001", "CS1001A", "GENE1001", "IT1001", "MA1001"], f"got {[m['code'] for m in data['modules']]}")
    cs = next(m for m in data["modules"] if m["code"] == "CS1001A")
    check("full_build_cs1001a_zero_assignments", cs["assignments_total"] == 0, f"got {cs}")
    check("full_build_keys_schema2", tuple(data) == build.DATA_KEYS, f"got {list(data)}")
    json.dumps(data)
    check("full_build_json_serializable", True)


# was test_full_build_every_timestamp_has_sgt_offset_where_expected
def test_full_build_timestamps_carry_offsets():
    data, _w = build.build_data(FIXTURES, NOW_RECESS)
    by_code, _ = canvas.parse_assignments(FIXTURES / "Sync/Canvas/assignments.md")
    rows = build.canvas_assignments(by_code, NOW_RECESS, lambda t: False)
    ok = data["generated_at"].endswith("+08:00") and bool(rows)
    for a in rows:
        if not a["due_local"].endswith("+08:00") or not (a["due_utc"].endswith("+00:00") or a["due_utc"].endswith("Z")):
            ok = False
    for r in data["week"]["runway"]:
        if not r["when"].endswith("+08:00"):
            ok = False
    check("timestamps_carry_correct_offsets", ok)


# was test_full_build_missing_files_still_produces_valid_json
def test_full_build_missing_files_still_valid():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        data, warnings = build.build_data(Path(tmp), NOW_RECESS)
    json.dumps(data)
    check("empty_vault_still_produces_valid_json_with_warnings",
          len(warnings) > 0 and data["modules"] == [] and data["period"]["name"] == "vacation"
          and len(data["week"]["days"]) == 7,
          f"warnings={len(warnings)} modules={data['modules']} period={data['period']}")


# was test_full_build_has_four_system_health_rows
def test_full_build_health_rows():
    data, _w = build.build_data(FIXTURES, NOW_RECESS)
    h = data["health"]
    check("full_build_health_rows_present",
          [r["key"] for r in h["rows"]] == ["canvas", "scout", "watchdog", "dashboard_build", "brief"]
          and all(k in h for k in ("canvas", "scout", "watchdog", "dashboard_build", "brief")),
          f"got {[r['key'] for r in h['rows']]}")
    check("full_build_dashboard_build_is_ok", h["dashboard_build"]["status"] == "ok", f"got {h['dashboard_build']}")
    check("full_build_scout_llm_cap_present",
          h["scout"]["llm_budget"] is not None and h["scout"]["llm_budget"].get("cap") == 12, f"got {h['scout']['llm_budget']}")
    check("full_build_overall_ignores_unknown_brief", h["overall"] == "ok", f"got {h['overall']} {h['rows']}")


# was test_unlock_local_and_unlocks_within_1d
def test_unlock_local_and_unlocks_within_1d():
    # 2026-09-19T22:00+08:00 == 2026-09-19T14:00Z. Fixture has three rows: unlock at 2026-09-20T02:00Z (12h out,
    # within 1 day), 2026-09-25 (far) and 2026-09-01 (already unlocked).
    by_code, _w = canvas.parse_assignments(FIXTURES / "edge_cases/unlock_soon/Sync/Canvas/assignments.md")
    by_title = {a["title"]: a for a in build.canvas_assignments(by_code, NOW_RECESS, lambda t: False)}
    soon, far, already = by_title["Unlocks within a day"], by_title["Unlocks far away"], by_title["Already unlocked"]
    check("unlock_within_1d_true_and_locked",
          soon["unlocks_within_1d"] is True and soon["unlocked"] is False and soon["unlock_local"] is not None, f"got {soon}")
    check("unlock_far_away_false_but_locked", far["unlocks_within_1d"] is False and far["unlocked"] is False, f"got {far}")
    check("unlock_already_unlocked_null_unlock_local",
          already["unlocked"] is True and already["unlocks_within_1d"] is False and already["unlock_local"] is None,
          f"got {already}")


def _day(*entries, date="2026-09-28"):
    return week_mod.build_agenda_day({"date": date, "entries": list(entries)}, [], WINDOW)


# was test_free_blocks_known_instructional_day
def test_free_blocks_known_day():
    d = _day(v2_tests.entry(kind="class", module="BA1001", title="BA1001 Tutorial", start="15:00", end="16:00"),
             v2_tests.entry(kind="class", module="IT1001", title="IT1001 Tutorial", start="16:00", end="18:00"))
    check("free_blocks_known_day",
          d["free_blocks"] == [["08:00", "15:00"], ["18:00", "22:00"]] and d["free_hours"] == 11.0 and d["committed_hours"] == 3.0,
          f"got {d['free_blocks']} {d['free_hours']} {d['committed_hours']}")


# was test_free_blocks_day_with_no_sessions
def test_free_blocks_day_with_nothing():
    d = _day()
    check("free_blocks_empty_day_whole_window_free",
          d["free_blocks"] == [["08:00", "22:00"]] and d["free_hours"] == 14.0 and d["committed_hours"] == 0.0,
          f"got {d['free_blocks']} {d['free_hours']} {d['committed_hours']}")


# was test_free_blocks_session_outside_window_still_counts_committed
def test_free_blocks_class_outside_window_still_counts_committed():
    d = _day(v2_tests.entry(kind="class", title="Early", start="07:00", end="09:00"))
    check("free_blocks_early_class_full_committed_clipped_free",
          d["committed_hours"] == 2.0 and d["free_blocks"] == [["09:00", "22:00"]] and d["free_hours"] == 13.0,
          f"got {d['free_blocks']} {d['free_hours']} {d['committed_hours']}")


def _canvas_row(title, due_local, submitted=False):
    return {"module": "TEST", "title": title, "submitted": submitted, "no_submission": False,
            "due_local": due_local, "points": None}


# was test_runway_same_day_deadline
def test_runway_same_day_deadline():
    now = _dt.datetime(2026, 9, 28, 10, 0, tzinfo=SGT)
    rw = week_mod.build_runway([], week_mod.canvas_deadlines([_canvas_row("Same-day due", "2026-09-28T20:00:00+08:00")]),
                               now, WINDOW)
    check("runway_same_day_deadline", len(rw) == 1 and rw[0]["free_hours_before"] == 10.0, f"got {rw}")


# was test_runway_spans_into_next_day
def test_runway_spans_into_next_day():
    now = _dt.datetime(2026, 9, 28, 20, 0, tzinfo=SGT)
    rw = week_mod.build_runway([], week_mod.canvas_deadlines([_canvas_row("Next-day due", "2026-09-29T08:00:00+08:00")]),
                               now, WINDOW)
    check("runway_spans_into_next_day", len(rw) == 1 and rw[0]["free_hours_before"] == 2.0, f"got {rw}")


# was test_runway_skips_overdue_and_submitted
def test_runway_skips_overdue_and_submitted():
    now = _dt.datetime(2026, 9, 28, 10, 0, tzinfo=SGT)
    rows = [_canvas_row("Overdue", "2026-09-27T10:00:00+08:00"),
            _canvas_row("Submitted", "2026-09-30T10:00:00+08:00", submitted=True),
            _canvas_row("No due date", None)]
    rw = week_mod.build_runway([], week_mod.canvas_deadlines(rows), now, WINDOW)
    check("runway_skips_overdue_submitted_and_undated", rw == [], f"got {rw}")


# was test_build_week_plan_shape_and_label
def test_week_shape_and_label():
    now = _dt.datetime(2026, 9, 28, 9, 0, tzinfo=SGT)
    rows = [dict(_canvas_row("Tutorial 4", "2026-09-28T20:00:00+08:00"), module="BA1001", points=35.0)]
    wk = week_mod.build_agenda_week([], rows, {"name": "teaching", "week": 7}, now, WINDOW)
    ok = (wk["label"] == "Week 7" and len(wk["days"]) == 7 and wk["starts"] == "2026-09-28"
          and all({"date", "day", "committed_hours", "free_blocks", "free_hours", "deadlines", "pressure",
                   "pressure_score"} <= set(d) for d in wk["days"])
          and len(wk["runway"]) == 1 and wk["runway"][0]["free_hours_before"] >= 0 and wk["exams_left"] is None)
    check("week_shape_and_label", ok, f"got {wk}")


# was test_full_build_week_plan_populated
def test_full_build_week_populated():
    data, _w = build.build_data(FIXTURES, _dt.datetime(2026, 9, 21, 9, 0, tzinfo=SGT))
    wk = data["week"]
    tut4 = next((r for r in wk["runway"] if "Tutorial 4" in r["title"]), None)
    check("full_build_week_days_and_runway_populated",
          len(wk["days"]) == 7 and wk["label"] == "Recess week" and tut4 is not None and tut4["free_hours_before"] >= 0,
          f"days={len(wk['days'])} label={wk['label']} tut4={tut4}")


# new with the cutover: Plans/ is written from the schema-2 `week` (amended 9 Dec 2026)
def test_plans_note_from_week():
    now = _dt.datetime(2026, 9, 21, 9, 0, tzinfo=SGT)
    data, _ = build.build_data(FIXTURES, now)
    text = build._render_weekly_plan_markdown(data, now)
    rows = [ln for ln in text.splitlines() if ln.startswith("| ") and ln.split("|")[2].strip().startswith("2026-09-")]
    check("plans_note_from_week",
          "# Week Plan — 2026-09-21 – 2026-09-27 (Recess week)" in text and "## Free time by day" in text
          and len(rows) == 7 and "Tutorial 4" in text and "week_plan" not in text, text[:600])


# was test_study_never_reaches_the_artifact: the single-file export carries no Study data
def test_single_file_has_no_study_data():
    import re
    import single_file
    data, _w = build.build_data(FIXTURES, NOW_RECESS)
    data["config"]["study_legacy_saved"] = "2026-12-09"
    html = single_file.render(build.APP_SRC, build.export_data(data))
    blob = re.search(r'<script type="application/json" id="vault-data">(.*?)</script>', html, re.S)
    embedded = json.loads(blob.group(1)) if blob else {}
    check("single_file_embeds_the_data", embedded.get("schema") == 2 and embedded.get("generated_at") == data["generated_at"])
    check("single_file_data_has_no_study_key", not any("study" in k.lower() for k in embedded)
          and "study_legacy_saved" not in embedded.get("config", {}), f"got {list(embedded)} {embedded.get('config')}")
    check("single_file_has_no_frozen_page_markers",
          not any(m in html for m in ('data-tab="study"', "page-study", "VaultDashStudy", "STUDY =", "MATHJAX_GZ")),
          "an old Study tab marker is in the export")
    ids = re.findall(r"\b(?:ma1001|ba1001)-[a-z]+\d*-\d{3}\b", html)
    check("single_file_has_no_card_ids", not ids, f"found {ids[:3]}")
    # Since study-engine-v3 Phase 3 the Study page's code (bundled like every page) names MathJax, but the export
    # never carries the library and its read-only Study page returns before loading it.
    mj = (build.SCRIPT_DIR / "vendor" / "mathjax-3.2.2" / "tex-svg-full.js").read_text(encoding="utf-8")[:200]
    check("single_file_has_no_mathjax", mj not in html and "MathJax.version" not in html
          and len(html) < 1_000_000, len(html))
    check("data_json_has_no_study_key", not any("study" in k.lower() for k in data)
          and not any("study" in str(w).lower() for w in data["warnings"]))


# was test_study_template_hygiene: script safety of the export, and the frozen copy's own lockdown
def test_single_file_hygiene():
    import single_file
    import serve
    data, _w = build.build_data(FIXTURES, NOW_RECESS)
    plain = single_file.render(build.APP_SRC, data)
    evil = dict(data, warnings=["</script><img src=x onerror=alert(1)> <!-- hi"])
    with_evil = single_file.render(build.APP_SRC, evil)
    check("single_file_data_cannot_close_script_tag", with_evil.count("</script>") == plain.count("</script>")
          and "\\u003c/script>\\u003cimg src=x" in with_evil)
    # 23 Dec 2026: "<!--<script>" in a title kept the script element open, so the whole page came up blank
    data["warnings"] = ["<!--<script> title"]
    html = single_file.render(build.APP_SRC, data)
    blob = html.split('id="vault-data">', 1)[1].split("</script>", 1)[0]
    check("single_file_data_has_no_raw_angle_bracket",
          "<" not in blob and json.loads(blob)["warnings"] == data["warnings"])
    js = (DASH_DIR / "app" / "js").rglob("*.js")
    check("app_js_has_no_innerhtml", not [p.name for p in js if "innerHTML" in p.read_text(encoding="utf-8")])
    csp = dict(part.strip().split(" ", 1) for part in serve.LEGACY_CSP.split(";") if part.strip())
    check("legacy_csp_blocks_network_and_forms",
          csp.get("default-src") == "'none'" and csp.get("connect-src") == "'none'" and csp.get("form-action") == "'none'"
          and csp.get("base-uri") == "'none'" and csp.get("frame-ancestors") == "'self'", serve.LEGACY_CSP)
    check("study_page_has_no_hardcoded_old_tab_list",
          '"today"' not in (DASH_DIR / "app/js/pages/study.js").read_text(encoding="utf-8"))


def test_pages_cannot_be_framed_by_other_sites():
    s = v2_tests.Srv()
    try:
        (s.vault / "Dashboard" / "study-legacy.html").write_text("<!doctype html><p>old Study tab</p>")
        got = {p: s.request("GET", p, headers={"Origin": None})[1] for p in ("/", "/api/health", "/study-legacy.html")}
    finally:
        s.close()
    for p in ("/", "/api/health"):
        check(f"no_framing_{p}", got[p].get("X-Frame-Options") == "DENY"
              and "frame-ancestors 'none'" in got[p].get("Content-Security-Policy", ""), got[p])
    old = got["/study-legacy.html"]
    check("no_framing_legacy_page_same_origin_only", old.get("X-Frame-Options") == "SAMEORIGIN"
          and "frame-ancestors 'self'" in old.get("Content-Security-Policy", ""), old)


def test_no_unfinished_placeholders():
    pages = DASH_DIR / "app" / "js" / "pages"
    shown = "".join((pages / n).read_text(encoding="utf-8") for n in ("modules.js", "opportunities.js"))
    check("no_unfinished_placeholders", "Phase 4" not in shown and "Documents/Y1S1" not in shown)


# was test_study_build_check_and_dry_run_line: --check and --dry-run with the cut-over build
def test_build_check_and_dry_run_line():
    import contextlib
    import io
    data, _w = build.build_data(FIXTURES, NOW_RECESS)
    orig = build.build_data
    rcs, outs = {}, {}
    try:
        for label, warnings in (("warned", ["study: m"]), ("clean", [])):
            build.build_data = lambda vr, n, _w=warnings: (dict(data, warnings=_w), _w)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rcs[label] = build.main(["--vault-root", str(FIXTURES), "--dry-run", "--check"])
            outs[label] = buf.getvalue()
    finally:
        build.build_data = orig
    check("build_check_nonzero_when_warned", rcs["warned"] == 1, f"got {rcs}")
    check("build_check_zero_when_clean", rcs["clean"] == 0, f"got {rcs}")
    check("build_dry_run_prints_period_line", "period: recess" in outs["clean"] and "warnings (0):" in outs["clean"],
          outs["clean"][-300:])



def main() -> int:
    try:
        run_all()
    except Exception:  # noqa: BLE001
        print("FATAL: test runner crashed", file=sys.stderr)
        traceback.print_exc()
        return 1

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [(n, d) for n, ok, d in RESULTS if not ok]
    for name, ok, detail in RESULTS:
        mark = "PASS" if ok else "FAIL"
        line = f"[{mark}] {name}"
        if not ok and detail:
            line += f" — {detail}"
        print(line)
    print(f"\n{passed}/{len(RESULTS)} passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())

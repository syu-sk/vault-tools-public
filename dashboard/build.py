#!/usr/bin/env python3
"""build.py — Vault Dashboard build (dashboard v2; proposal 2026-11-16-dashboard-v2, cut over in Phase 3).

Reads the vault's own files (no network), assembles data.json schema 2 (Sync/Dashboard/DATA_CONTRACT.md,
"Schema 2") and writes:
  - Sync/Dashboard/data.json                 the data (schema 2)
  - Dashboard/app/ with data.json beside it    the page serve.py serves at http://127.0.0.1:8765
  - Dashboard/dashboard.html                  the read-only single-file export (single_file.py), the file
                                              vault-app and the artifact publish; also copied to
                                              Sync/Dashboard/artifact.html, the path the `dash` publish reads
  - Plans/YYYY-Www.md                         once per ISO week, from the schema-2 `week`
Other tools (ledger_cli.py, intake_cli.py) are run as subprocesses through schema2.run_tool, never imported.

Usage:
    python3 build.py [--vault-root PATH] [--now] [--dry-run] [--json-only] [--single-file] [--check]
    python3 build.py [--vault-root PATH] --record-artifact-publish URL

  --now          Build immediately (launchd's hourly job and manual reruns).
  --dry-run      Parse and validate; print a summary; write nothing.
  --json-only    Write data.json and Dashboard/app/ only: no single-file export, no Plans/ note.
  --single-file  Write the single-file export (the default after the cutover; kept as the documented spelling).
  --check        Exit non-zero if the build produced a warning.
  --record-artifact-publish URL
                 The only sanctioned way to touch .build_state.json outside a full build: records a just
                 completed Claude Artifact (re)publish into its last_artifact_publish, then exits.
"""
from __future__ import annotations

import os
import argparse
import datetime as _dt
import json
import re
import shutil
import sys
import traceback
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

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

from parsers import canvas, schedule, health, notes, briefs, emails  # noqa: E402
import week as week_mod  # noqa: E402
import schema2  # noqa: E402
import single_file  # noqa: E402

APP_SRC = SCRIPT_DIR / "app"

SGT = _dt.timezone(_dt.timedelta(hours=8))

DEFAULT_WORKING_WINDOW = ("08:00", "22:00")
DEFAULT_STALENESS_THRESHOLD_HOURS = 6
# Canvas items for which Canvas never records a submission. Matched against
# the assignment title, case-insensitive. Overridable in Sync/Dashboard/config.md.
DEFAULT_NO_SUBMISSION_REGEX = r"^(Online Video:|Class Participation$|Final Exam$|Peer Review \d+$|PDPC E-Learning and Assessment)"


# ---------------------------------------------------------------------------
# config.md — tiny hand-edited key: value file, defaults documented in
# DATA_CONTRACT.md and matching proposal §11's stated defaults exactly.
# ---------------------------------------------------------------------------

def load_config(vault_root: Path, warnings: list[str]) -> dict:
    cfg = {
        "working_window_start": DEFAULT_WORKING_WINDOW[0],
        "working_window_end": DEFAULT_WORKING_WINDOW[1],
        "staleness_threshold_hours": DEFAULT_STALENESS_THRESHOLD_HOURS,
        "no_submission_regex": DEFAULT_NO_SUBMISSION_REGEX,
    }
    path = vault_root / "Sync" / "Dashboard" / "config.md"
    if not path.exists():
        return cfg
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"config: could not read {path} ({exc})")
        return cfg
    for line in text.splitlines():
        m = re.match(r"^([a-z_]+):\s*(.+?)\s*$", line.strip())
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if key not in cfg:
            continue
        if key == "staleness_threshold_hours":
            try:
                cfg[key] = float(val)
            except ValueError:
                warnings.append(f"config: could not parse staleness_threshold_hours={val!r}")
        else:
            cfg[key] = val
    return cfg


# ---------------------------------------------------------------------------
# Canvas figures (internal: the planner's Canvas deadlines and the module cards' counts)
# ---------------------------------------------------------------------------

def _freshness_status(age_minutes: float | None, threshold_minutes: float) -> str:
    if age_minutes is None:
        return "unknown"
    return "stale" if age_minutes > threshold_minutes else "ok"


def _no_submission_matcher(config: dict, warnings: list[str]):
    """config.md's no_submission_regex: Canvas items for which Canvas never records a submission."""
    try:
        rx = re.compile(config["no_submission_regex"], re.I)
    except re.error as exc:
        warnings.append(f"config: invalid no_submission_regex ({exc}) - ignoring it")
        rx = None
    return lambda title: bool(rx and rx.search(title or ""))


def canvas_module_figures(courses: list[dict], assignments_by_code: dict, now: _dt.datetime, no_submission) -> list[dict]:
    """Per Canvas course: {code, name, academic, assignments_total, assignments_submitted, overdue_count},
    leaving out items that expect no submission (the counts the module cards show)."""
    out = []
    for c in courses:
        items = [a for a in assignments_by_code.get(c["code"], []) if a["submitted"] or not no_submission(a["title"])]
        unsubmitted = [a for a in items if not a["submitted"] and a["due_sgt"]]
        overdue = [a for a in unsubmitted if _dt.datetime.fromisoformat(a["due_sgt"]) < now]
        out.append({"code": c["code"], "name": c["name"], "academic": c["academic"],
                    "assignments_total": len(items), "assignments_submitted": sum(1 for a in items if a["submitted"]),
                    "overdue_count": len(overdue)})
    return out


def canvas_assignments(assignments_by_code: dict, now: _dt.datetime, no_submission) -> list[dict]:
    """Every dated Canvas assignment, soonest first: {module, title, due_utc, due_local, days_left, points,
    submitted, no_submission, unlocked, unlock_local, unlocks_within_1d, urgency}. The planner reads it."""
    out = []
    for code, items in assignments_by_code.items():
        for a in items:
            if not a["due_sgt"]:
                continue
            days_left = round((_dt.datetime.fromisoformat(a["due_sgt"]) - now).total_seconds() / 86400.0, 2)
            nosub = (not a["submitted"]) and no_submission(a["title"])
            if a["submitted"]:
                urgency = "done"
            elif nosub:
                urgency = "no_submission"
            elif days_left < 0:
                urgency = "overdue"
            elif days_left <= 1:
                urgency = "due_today"
            elif days_left <= 7:
                urgency = "soon"
            else:
                urgency = "later"
            unlock_sgt = a.get("unlock_sgt")
            unlocked, within = True, False
            if unlock_sgt:
                unlock_dt = _dt.datetime.fromisoformat(unlock_sgt)
                unlocked = unlock_dt <= now
                within = (not unlocked) and (unlock_dt - now).total_seconds() <= 86400
            out.append({"module": code, "title": a["title"], "due_utc": a["due_utc"], "due_local": a["due_sgt"],
                        "days_left": days_left, "points": a["points"], "submitted": a["submitted"],
                        "no_submission": nosub, "unlocked": unlocked,
                        "unlock_local": unlock_sgt if not unlocked else None, "unlocks_within_1d": within,
                        "urgency": urgency})
    out.sort(key=lambda a: a["due_local"])
    return out


# ---------------------------------------------------------------------------
# health (the Systems page)
# ---------------------------------------------------------------------------

HEALTH_LABELS = {"canvas": "Canvas sync", "scout": "Opportunity scout", "watchdog": "Watchdog",
                 "dashboard_build": "Dashboard build", "brief": "Brief runner"}


def _health_detail(key: str, sec: dict) -> str:
    if key == "canvas":
        return sec.get("detail") or ""
    if key == "scout":
        return f"last run {sec.get('last_run_completed') or 'never'}" + (
            f"; flag: {sec['health_flag']}" if sec.get("health_flag") else "")
    if key == "watchdog":
        bad = [n for n, m in (sec.get("monitors") or {}).items() if isinstance(m, dict) and m.get("status") != "ok"]
        return f"{len(sec.get('monitors') or {})} monitors" + (f"; not ok: {', '.join(bad)}" if bad else ", all ok")
    if key == "dashboard_build":
        return f"{sec.get('warning_count', 0)} warning(s); {sec.get('recent_failures', 0)} recent failure(s)"
    return sec.get("detail") or ""


def build_health(vault_root: Path, now: _dt.datetime, config: dict, canvas_synced_at: str | None,
                 events: list[dict], board_generated: str | None, warnings: list[str]) -> dict:
    """data.json `health` (schema 2): the rows the Systems page shows, each section behind them, data ages,
    the brief runner, the temperature log, the inbox, recent failures and expiries. `dashboard_build` and
    `overall` are filled in by build_data once the build's own warning count is known."""
    threshold = config["staleness_threshold_hours"] * 60
    canvas_age = None
    if canvas_synced_at:
        try:
            canvas_age = round((now - _dt.datetime.fromisoformat(canvas_synced_at)).total_seconds() / 60.0, 1)
        except ValueError:
            warnings.append(f"build: could not compute canvas age from {canvas_synced_at!r}")
    llm_cap, w = health.parse_llm_cap(vault_root / "Sync/Opportunities/rules.md")
    warnings += w
    scout_raw, w = health.parse_scout_state(vault_root / "Sync/Opportunities/.scout_state.json")
    warnings += w
    scout, w = health.build_scout_health(scout_raw, now, llm_cap=llm_cap)
    warnings += w
    watchdog_raw, w = health.parse_watchdog_state(vault_root / "Sync/Watchdog/.watchdog_state.json")
    warnings += w
    watchdog, w = health.build_watchdog_health(watchdog_raw, now)
    warnings += w
    scout_tail, w = health.read_log_tail(vault_root / "Sync/Opportunities/.scout.log")
    warnings += w
    build_tail, w = health.read_log_tail(vault_root / "Sync/Dashboard/.build.log")
    warnings += w
    brief, w = health.build_brief_health(vault_root / "Sync/Brief/.state.json", now)
    warnings += w
    thermal, w = health.build_thermal(vault_root / "Sync/Brief/thermal.csv", now)
    warnings += w
    inbox, w = health.build_inbox_health(vault_root)
    warnings += w
    email_state = None
    try:
        email_state = json.loads((vault_root / "_CHATGPT/email_sync_state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        email_state = None
    ages = [
        health.data_age("Canvas sync", canvas_synced_at, now),
        health.data_age("Scout run", scout.get("last_run_completed"), now),
        health.data_age("Opportunity board", board_generated, now),
        health.data_age("Email pull", (email_state or {}).get("last_successful_pull_at") if isinstance(email_state, dict) else None, now),
        health.data_age("Ledger change", health.last_ledger_op(vault_root / "Ledger/ops.jsonl"), now),
        health.data_age("Brief runner check", brief.get("last_check"), now),
        health.data_age("Last brief", brief.get("last_brief"), now),
        health.data_age("Watchdog run", (watchdog_raw or {}).get("last_run"), now),
    ]
    return {
        "overall": None,
        "rows": [],
        "canvas": {"status": _freshness_status(canvas_age, threshold),
                   "detail": f"last synced {canvas_synced_at}" if canvas_synced_at else "no sync timestamp found",
                   "age_minutes": canvas_age},
        "scout": scout,
        "watchdog": watchdog,
        "dashboard_build": None,
        "brief": brief,
        "thermal": thermal,
        "inbox": inbox,
        "data_ages": ages,
        "recent_failures": health.recent_failures(
            {"scout": vault_root / "Sync/Opportunities/.scout.log", "dashboard build": vault_root / "Sync/Dashboard/.build.log",
             "brief runner": vault_root / "Sync/Brief/.watch.log"}, now, watchdog),
        "expiries": health.find_expiries(events),
        "recent_activity": {"scout_log_tail": scout_tail, "build_log_tail": build_tail},
    }


def _finish_health(h: dict, now: _dt.datetime, warning_count: int) -> None:
    h["dashboard_build"] = health.build_dashboard_build_health(
        h["recent_activity"]["build_log_tail"], now.isoformat(), warning_count)
    rows = []
    for key in ("canvas", "scout", "watchdog", "dashboard_build", "brief"):
        sec = h[key] or {}
        rows.append({"key": key, "label": HEALTH_LABELS[key], "status": sec.get("status") or "unknown",
                     "detail": _health_detail(key, sec)})
    h["rows"] = rows
    statuses = {r["status"] for r in rows if r["key"] != "brief" or r["status"] != "unknown"}
    for word in ("alert", "stale", "unknown"):
        if word in statuses:
            h["overall"] = word
            break
    else:
        h["overall"] = "ok"


# ---------------------------------------------------------------------------
# assembly
# ---------------------------------------------------------------------------

DATA_KEYS = ("schema", "generated_at", "period", "now", "needs_you", "agenda", "changes", "modules",
             "opportunities", "week", "health", "latest_brief", "emails", "config", "warnings")


def study_legacy_saved(vault_root: Path) -> str | None:
    """The date the frozen copy of the old Study tab was saved (Dashboard/study-legacy.html), or None."""
    p = vault_root / "Dashboard" / "study-legacy.html"
    if not p.is_file():
        return None
    return _dt.datetime.fromtimestamp(p.stat().st_mtime, SGT).date().isoformat()


def build_data(vault_root: Path, now: _dt.datetime, runner=None) -> tuple[dict, list[str]]:
    """Runs every parser and assembles data.json schema 2 (keys DATA_KEYS). `now` must be an aware SGT
    datetime (the build's own clock reading, so one build is internally consistent). Writes nothing."""
    warnings: list[str] = []
    today = now.date()
    config = load_config(vault_root, warnings)
    working_window = (config["working_window_start"], config["working_window_end"])
    no_submission = _no_submission_matcher(config, warnings)

    courses, canvas_synced_at, w = canvas.parse_courses(vault_root / "Sync/Canvas/courses.md")
    warnings += w
    assignments_by_code, w = canvas.parse_assignments(vault_root / "Sync/Canvas/assignments.md")
    warnings += w
    calendar_weeks, w = schedule.parse_academic_calendar(vault_root / "Schedule/Academic Calendar.md")
    warnings += w
    events, w = schedule.parse_upcoming_events(vault_root / "Schedule/Upcoming Events.md", today)
    warnings += w
    latest_brief, w = briefs.parse_latest_brief(vault_root / "Briefs", today)
    warnings += w
    email_block, w = emails.build_emails(vault_root, now)
    warnings += w

    v2, w = schema2.build_schema2(vault_root, now, calendar_weeks, working_window, runner=runner)
    warnings += w
    board = None
    try:
        board = json.loads((vault_root / "Sync/Opportunities/board.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        board = None
    health_section = build_health(vault_root, now, config, canvas_synced_at, events,
                                  board.get("generated_at") if isinstance(board, dict) else None, warnings)

    figures = canvas_module_figures(courses, assignments_by_code, now, no_submission)
    assignments_flat = canvas_assignments(assignments_by_code, now, no_submission)
    modules_md, w = schedule.parse_modules_md(vault_root / "Schedule/Modules.md")
    warnings += w
    module_keys = {schema2.module_key(m["code"]) for m in figures if m["academic"]} | set(modules_md)
    note_lists = {}
    for k in sorted(x for x in module_keys if x):
        d = notes.module_notes_dir(vault_root, k, warnings)
        note_lists[k] = notes.list_module_notes(vault_root, d, warnings) if d else []
    modules = schema2.build_modules(
        v2["agenda"], now, canvas_modules=figures, modules_md=modules_md, notes=note_lists,
        ledger_items=schema2.read_ledger_items(vault_root, warnings), no_submission=no_submission)
    week = week_mod.build_agenda_week(v2["agenda"], [a for a in assignments_flat if not a["no_submission"]],
                                      v2["period"], now, working_window)

    _finish_health(health_section, now, len(warnings))
    data = {
        "schema": v2["schema"],
        "generated_at": now.isoformat(),
        "period": v2["period"],
        "now": v2["now"],
        "needs_you": v2["needs_you"],
        "agenda": v2["agenda"],
        "changes": v2["changes"],
        "modules": modules,
        "opportunities": v2["opportunities"],
        "week": week,
        "health": health_section,
        "latest_brief": latest_brief,
        "emails": email_block,
        "config": {
            "working_window_start": config["working_window_start"],
            "working_window_end": config["working_window_end"],
            "staleness_threshold_hours": config["staleness_threshold_hours"],
            "study_legacy_saved": study_legacy_saved(vault_root),
        },
        "warnings": warnings,
    }
    return data, warnings


def export_data(data: dict) -> dict:
    """The data as the single-file export embeds it: the same, less anything that points at the Mac's local-only
    frozen Study page."""
    out = dict(data)
    out["config"] = {k: v for k, v in (data.get("config") or {}).items() if k != "study_legacy_saved"}
    return out


def write_single_file(vault_root: Path, data: dict, src: Path = None) -> list[Path]:
    """Dashboard/dashboard.html (the read-only single-file export) and the same bytes at
    Sync/Dashboard/artifact.html, the path the `dash` publish reads. Each written via a temp file and rename."""
    html = single_file.render(src or APP_SRC, export_data(data))
    written = []
    for target in (vault_root / "Dashboard" / "dashboard.html", vault_root / "Sync" / "Dashboard" / "artifact.html"):
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name("." + target.name + ".tmp")
        tmp.write_text(html, encoding="utf-8")
        tmp.replace(target)
        written.append(target)
    return written


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Vault Dashboard build (dashboard v2)")
    parser.add_argument("--vault-root", type=Path, default=Path(_vault_root()))
    parser.add_argument("--now", action="store_true", help="Build immediately (launchd's spelling)")
    parser.add_argument("--dry-run", action="store_true", help="Parse and validate; write nothing")
    parser.add_argument("--json-only", action="store_true",
                        help="Write data.json and Dashboard/app/ only (no single-file export, no Plans/ note)")
    parser.add_argument("--single-file", action="store_true",
                        help="Write the read-only single-file export Dashboard/dashboard.html (the default)")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if any warning was produced")
    parser.add_argument("--record-artifact-publish", metavar="URL", default=None,
                        help="Record a just-completed Claude Artifact (re)publish into .build_state.json, then exit")
    args = parser.parse_args(argv)

    vault_root = args.vault_root.resolve()
    now = _dt.datetime.now(SGT)

    if args.record_artifact_publish:
        return _record_artifact_publish(vault_root, args.record_artifact_publish, now)

    try:
        if not args.dry_run:
            # keep the email log first (pulls prune consumed batches), so build_data reads it with the new entries
            emails.build_emails(vault_root, now, keep_log=True)
        data, warnings = build_data(vault_root, now)
    except Exception:  # noqa: BLE001 - a build must never crash the launchd job silently
        tb = traceback.format_exc()
        print(tb, file=sys.stderr)
        _append_log(vault_root, f"BUILD FAILED: {tb.splitlines()[-1]}")
        return 2

    if args.dry_run:
        print(f"generated_at: {data['generated_at']}")
        p = data["period"]
        print(f"period: {p['name']}" + (f", week {p['week']}" if p.get("week") is not None else ""))
        print(f"agenda days: {len(data['agenda'])}, next up: {len(data['now'])}, needs you: {len(data['needs_you'])}, "
              f"modules: {len(data['modules'])}, opportunities: {len(data['opportunities']['items'])}")
        print(f"warnings ({len(warnings)}):")
        for w in warnings:
            print(f"  - {w}")
        return 1 if (args.check and warnings) else 0

    dashboard_dir = vault_root / "Sync" / "Dashboard"
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    data_path = dashboard_dir / "data.json"
    data_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    written = []
    # Each output has its own try/except: a failure in one never takes data.json (already written) down.
    try:
        written.append(write_app(vault_root, data))
    except Exception:  # noqa: BLE001
        tb = traceback.format_exc()
        print(tb, file=sys.stderr)
        warnings.append(f"app: copying Dashboard/app/ failed, data.json is still valid ({tb.splitlines()[-1]})")

    if not args.json_only:
        try:
            written += write_single_file(vault_root, data)
            _ensure_dashboard_readme(vault_root)
        except Exception:  # noqa: BLE001
            tb = traceback.format_exc()
            print(tb, file=sys.stderr)
            warnings.append(f"export: the single-file export failed, data.json is still valid ({tb.splitlines()[-1]})")
        try:
            plan_path = _write_weekly_plan_note(vault_root, data, now)
            if plan_path:
                written.append(plan_path)
        except Exception:  # noqa: BLE001
            tb = traceback.format_exc()
            print(tb, file=sys.stderr)
            warnings.append(f"plans: weekly plan note failed, data.json is still valid ({tb.splitlines()[-1]})")

    build_state = {
        "last_build": data["generated_at"],
        "last_build_warning_count": len(warnings),
        "last_artifact_publish": _load_prior_artifact_publish(dashboard_dir),
        "warnings": warnings,
    }
    (dashboard_dir / ".build_state.json").write_text(
        json.dumps(build_state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    _append_log(vault_root, f"OK generated_at={data['generated_at']} warnings={len(warnings)}")

    print(f"Wrote {data_path} ({len(warnings)} warning(s))")
    for p in written:
        print(f"Wrote {p}")
    return 1 if (args.check and warnings) else 0


# ---------------------------------------------------------------------------
# Plans/YYYY-Www.md, from the schema-2 `week` (amended 9 Dec 2026)
# ---------------------------------------------------------------------------

def _fmt_hours(h: float) -> str:
    return f"{h:.1f}h"


WEEKDAY_NAMES_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _fmt_when(row: dict) -> str:
    try:
        d = _dt.datetime.fromisoformat(row["when"])
    except (KeyError, ValueError):
        return "—"
    out = f"{WEEKDAY_NAMES_SHORT[d.weekday()]} {d.day} {d.strftime('%b')}"
    return out + (f" {d.strftime('%H:%M')}" if row.get("time_known") else "")


def _with_module(module, title) -> str:
    title = title or ""
    return f"{module} {title}" if module and not title.startswith(module) else title


def _render_weekly_plan_markdown(data: dict, now: _dt.datetime) -> str:
    """Plans/YYYY-Www.md's content, from data.json's schema-2 `week`: a plain note written once per ISO week and
    never rewritten (so the user can annotate it)."""
    wk = data.get("week") or {}
    days = wk.get("days") or []
    runway = wk.get("runway") or []
    range_label = f"{days[0]['date']} – {days[-1]['date']}" if days else "this week"
    lines = [
        f"# Week Plan — {range_label}" + (f" ({wk['label']})" if wk.get("label") else ""),
        "",
        f"Generated {now.isoformat()} by the dashboard build — a snapshot as of that moment, not a live view.",
        "This file is written once per ISO week and never rewritten after that, so it's yours to edit once it",
        "exists (the dashboard will not touch it again). Live view: the dashboard's Week page.",
        "",
        "## Free time by day",
        "",
        "| Day | Date | Committed | Free | Pressure |",
        "| --- | --- | --- | --- | --- |",
    ]
    for d in days:
        pressure = d["pressure"] + (" (exam day)" if d.get("exam_day") else "")
        lines.append(f"| {d['day']} | {d['date']} | {_fmt_hours(d['committed_hours'])} | "
                     f"{_fmt_hours(d['free_hours'])} | {pressure} |")
    lines += ["", "### Committed and free blocks", ""]
    for d in days:
        busy = ", ".join(f"{b['start']}–{b['end']} {_with_module(b['module'], b['title'])}"
                         + ("" if b["status"] == "active" else f" ({b['status']})")
                         for b in d.get("blocks") or [] if b.get("required"))
        free = ", ".join(f"{a}–{b}" for a, b in d.get("free_blocks") or [])
        lines.append(f"- **{d['day']}** ({d['date']}): committed {busy or 'none'}; free {free or 'none'}")
    if wk.get("exams_left"):
        lines += ["", "## Exams left", "", "| Exam | When | Days left | Free hours before |", "| --- | --- | --- | --- |"]
        for r in wk["exams_left"]:
            lines.append(f"| {_with_module(r['module'], r['title'])} | {_fmt_when(r)} | {r['days_left']:.1f} | "
                         f"{_fmt_hours(r['free_hours_before'])} |")
    lines += ["", "## Runway", ""]
    if runway:
        lines += ["| What | Module | When | Days left | Free hours before |", "| --- | --- | --- | --- | --- |"]
        for r in runway:
            lines.append(f"| {r['title']} | {r['module'] or '—'} | {_fmt_when(r)} | {r['days_left']:.1f} | "
                         f"{_fmt_hours(r['free_hours_before'])} |")
    else:
        lines.append("Nothing upcoming with a date right now.")
    lines += ["", "*Committed time, free hours and pressure are computed deterministically from the ledger's agenda "
              "and Canvas — no LLM involved. See `Sync/Dashboard/README.md`'s \"Pressure-color rule\" section.*", ""]
    return "\n".join(lines)

def _write_weekly_plan_note(vault_root: Path, data: dict, now: _dt.datetime) -> Path | None:
    """Writes Plans/YYYY-Www.md once per ISO week (proposal §4.4/§9's
    'never rewrite an existing week's file — if it exists, leave it
    alone'). Uses Python's ISO calendar (`date.isocalendar()`), which is
    deliberately a different numbering from the academic 'Week 7' the rest
    of this dashboard uses — the filename is a calendar-week snapshot key,
    not a claim about which teaching week it covers (recess weeks get a
    plan note too, same as any other). Returns the path if it wrote a new
    file, None if that week's note already existed (skipped, not an error).
    """
    iso_year, iso_week, _ = now.date().isocalendar()
    plans_dir = vault_root / "Plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    path = plans_dir / f"{iso_year}-W{iso_week:02d}.md"
    if path.exists():
        return None
    path.write_text(_render_weekly_plan_markdown(data, now), encoding="utf-8")
    return path


MATHJAX_SRC = SCRIPT_DIR / "vendor" / "mathjax-3.2.2" / "tex-svg-full.js"


def _copy_mathjax(dest: Path) -> None:
    """The Study page renders maths with the vendored MathJax (study-engine-v3 §4.5), served same-origin from
    Dashboard/app/vendor/mathjax/. Copied only when missing or changed (2.2 MB). Never in the single-file export."""
    if not MATHJAX_SRC.is_file():
        return
    target = dest / "vendor" / "mathjax" / "tex-svg-full.js"
    try:
        if target.is_file() and target.stat().st_size == MATHJAX_SRC.stat().st_size:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(MATHJAX_SRC, target)
    except OSError:
        pass


def write_app(vault_root: Path, data: dict, src: Path = APP_SRC) -> Path:
    """Copies the plain front-end files to VAULT/Dashboard/app/ and writes data.json beside them.
    Files are written in place (no delete), so a page open in the browser never sees a missing file;
    data.json is written via a temp file and rename."""
    dest = vault_root / "Dashboard" / "app"
    for path in sorted(src.rglob("*")):
        if path.is_dir() or path.name.startswith(".") or path.name == "data.json":
            continue
        target = dest / path.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    dest.mkdir(parents=True, exist_ok=True)
    _copy_mathjax(dest)
    tmp = dest / ".data.json.tmp"
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(dest / "data.json")
    return dest / "data.json"


def _ensure_dashboard_readme(vault_root: Path) -> None:
    """Dashboard/README.md — proposal §4.1's file layout calls for a
    one-line marker so the user (or future-Claude) never hand-edits a
    generated file. Idempotent and cheap; written every run rather than
    once by hand so a fresh checkout of Dashboard/ is always self-explaining.
    """
    path = vault_root / "Dashboard" / "README.md"
    path.write_text(
        "Generated by vault-tools/dashboard/build.py — do not edit. The live page is http://127.0.0.1:8765 "
        "(app/, served by serve.py on this Mac). dashboard.html is the read-only single-file export (no buttons, "
        "no Study data). The Study page reads Study/_export/study_v3.json through the local server (/api/study). "
        "study-legacy.html is the frozen copy of the old Study tab (local only, never published, no longer linked). "
        "Rebuild with "
        "`/usr/local/bin/python3 -B ~/Code/vault-tools/dashboard/build.py --now`.\n",
        encoding="utf-8",
    )


def _load_prior_artifact_publish(dashboard_dir: Path):
    prior = dashboard_dir / ".build_state.json"
    if not prior.exists():
        return None
    try:
        return json.loads(prior.read_text(encoding="utf-8")).get("last_artifact_publish")
    except Exception:  # noqa: BLE001
        return None


def _record_artifact_publish(vault_root: Path, url: str, now: _dt.datetime) -> int:
    """--record-artifact-publish's implementation (Phase 3). The *only*
    sanctioned way to touch .build_state.json outside a full build
    (DATA_CONTRACT.md §15's "build.py is the only writer of data.json,
    .build_state.json and .build.log" rule) - a Claude session calls this
    right after publishing/republishing Sync/Dashboard/artifact.html as a
    Claude Artifact (proposal §4.6, Control/controls.md's `dash`
    shorthand). Touches only last_artifact_publish - every other field in
    .build_state.json (last_build, warnings, ...) is left exactly as the
    last real build wrote it. version starts at 1 and increments on each
    republish; a missing/unreadable prior state is treated as version 0
    rather than failing, since this must never block a publish that
    otherwise succeeded.
    """
    dashboard_dir = vault_root / "Sync" / "Dashboard"
    state_path = dashboard_dir / ".build_state.json"
    state: dict = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            state = {}
    prior = state.get("last_artifact_publish")
    prior_version = prior.get("version") if isinstance(prior, dict) else None
    state["last_artifact_publish"] = {
        "url": url,
        "published_at": now.isoformat(),
        "version": (prior_version or 0) + 1,
    }
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Recorded artifact publish: {url} (version {state['last_artifact_publish']['version']})")
    return 0


def _append_log(vault_root: Path, line: str) -> None:
    try:
        dashboard_dir = vault_root / "Sync" / "Dashboard"
        dashboard_dir.mkdir(parents=True, exist_ok=True)
        ts = _dt.datetime.now(SGT).isoformat()
        with (dashboard_dir / ".build.log").open("a", encoding="utf-8") as f:
            f.write(f"{ts} {line}\n")
    except Exception:  # noqa: BLE001 - logging must never itself crash the build
        pass


if __name__ == "__main__":
    sys.exit(main())

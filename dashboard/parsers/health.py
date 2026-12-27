"""parsers/health.py — Sync/Opportunities/.scout_state.json,
Sync/Watchdog/.watchdog_state.json, log tails, and token-expiry detection.

Health rendering that cries wolf is proposal §8.4's named risk: right now
(19 Sep 2026) one or two scout sources sit at consecutive_failures: 1 from
transient DNS errors around sleep/wake, which is normal, not a fault. This
module applies the *same* threshold the watchdog itself uses
(FAILURE_STREAK_ALERT = 3, per the scout's own DATA_CONTRACT.md §4) so a
dashboard and the watchdog always agree on what counts as unhealthy - never
paint anything red before that streak is real. The same constant now also
gates `dashboard_build`'s own `recent_failures` (Phase 1 addition, below) -
one threshold, three systems.

Phase 1 additions (render.py's Systems page needs these, and render.py must
never parse a vault file itself - data.json is the only seam, per proposal
§4.0): `read_log_tail()` for the `.scout.log`/`.build.log` "recent activity"
feed, `parse_llm_cap()` for the scout's configured daily LLM ceiling (so the
dashboard's "used/cap" stat can never drift from what rules.md actually
enforces), and `build_dashboard_build_health()` for the 4th Systems row the
proposal's Phase 1 acceptance criterion names explicitly ("Systems reports
all four systems with correct ages").
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from pathlib import Path

from . import _util

SGT = _dt.timezone(_dt.timedelta(hours=8))
UTC = _dt.timezone.utc

# Mirrors scout.py's own constant, documented in
# Sync/Opportunities/DATA_CONTRACT.md §4. If that constant ever changes,
# update it here too - it is intentionally not read out of scout.py itself,
# since this module must never import or execute vault automation code.
FAILURE_STREAK_ALERT = 3


def _parse_any_iso(s: str | None) -> _dt.datetime | None:
    """Parse an ISO 8601 timestamp that may carry a '+00:00' or '+08:00'
    suffix (or, rarely, no suffix at all, treated as naive/unknown and
    discarded) - per §4.2's rule: 'Do not assume; read the suffix.'
    """
    if not s:
        return None
    try:
        dt = _dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt


def _age_minutes(dt: _dt.datetime | None, now: _dt.datetime) -> float | None:
    if dt is None:
        return None
    return round((now - dt).total_seconds() / 60.0, 1)


def parse_scout_state(path: Path) -> tuple[dict | None, list[str]]:
    warnings: list[str] = []
    text = _util.read_text(path, warnings, "health.scout_state")
    if text is None:
        return None, warnings
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        warnings.append(f"health.scout_state: malformed JSON in {path} ({exc})")
        return None, warnings
    return data, warnings


def parse_watchdog_state(path: Path) -> tuple[dict | None, list[str]]:
    warnings: list[str] = []
    text = _util.read_text(path, warnings, "health.watchdog_state")
    if text is None:
        return None, warnings
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        warnings.append(f"health.watchdog_state: malformed JSON in {path} ({exc})")
        return None, warnings
    return data, warnings


def build_scout_health(
    scout_raw: dict | None, now: _dt.datetime, llm_cap: int | None = None
) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    if scout_raw is None:
        llm_budget = {"cap": llm_cap} if llm_cap is not None else None
        return {
            "status": "unknown", "health_flag": None, "last_run_completed": None,
            "last_run_age_minutes": None, "sources": [], "llm_budget": llm_budget,
        }, warnings

    sources = []
    for source_id, s in (scout_raw.get("sources") or {}).items():
        n = s.get("consecutive_failures", 0) or 0
        if n >= FAILURE_STREAK_ALERT:
            status = "alert"
            note = f"{n} consecutive failures - at or past the alert threshold ({FAILURE_STREAK_ALERT})"
        elif n >= 1:
            status = "ok"
            note = f"{n} consecutive failure(s), below the alert threshold ({FAILURE_STREAK_ALERT}) - often transient (e.g. sleep/wake DNS)"
        else:
            status = "ok"
            note = None
        sources.append({
            "id": source_id,
            "status": status,
            "consecutive_failures": n,
            "last_success": s.get("last_success"),
            "last_attempt": s.get("last_attempt"),
            "last_error": s.get("last_error"),
            "note": note,
        })
    sources.sort(key=lambda s: s["id"])

    health_flag = scout_raw.get("health_flag")
    overall = "alert" if health_flag else "ok"

    last_run_completed = scout_raw.get("last_run_completed")
    last_run_dt = _parse_any_iso(last_run_completed)
    if last_run_completed and last_run_dt is None:
        warnings.append(f"health.scout_state: last_run_completed {last_run_completed!r} has no timezone suffix - age unknown")

    llm_budget = scout_raw.get("llm_budget")
    if llm_budget is not None and llm_cap is not None:
        llm_budget = {**llm_budget, "cap": llm_cap}
    elif llm_cap is not None:
        llm_budget = {"cap": llm_cap}

    return {
        "status": overall,
        "health_flag": health_flag,
        "last_run_completed": last_run_completed,
        "last_run_age_minutes": _age_minutes(last_run_dt, now),
        "sources": sources,
        "llm_budget": llm_budget,
    }, warnings


def build_watchdog_health(watchdog_raw: dict | None, now: _dt.datetime) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    if watchdog_raw is None:
        return {"status": "unknown", "monitors": {}, "last_run_age_minutes": None}, warnings

    monitors_raw = watchdog_raw.get("monitors") or {}
    monitors = {}
    any_alert = False
    for name, m in monitors_raw.items():
        # watchdog.py writes "status" only after a monitor's first alert or
        # recovery message, and itself treats a missing value as "ok".
        status = m.get("status", "ok")
        if status != "ok":
            any_alert = True
        monitors[name] = {
            "status": status,
            "reason": m.get("reason") or None,
            "last_check": m.get("last_check"),
        }

    last_run = watchdog_raw.get("last_run")
    last_run_dt = _parse_any_iso(last_run)
    if last_run and last_run_dt is None:
        warnings.append(f"health.watchdog_state: last_run {last_run!r} has no timezone suffix - age unknown")

    return {
        "status": "alert" if any_alert else ("ok" if monitors else "unknown"),
        "monitors": monitors,
        "last_run_age_minutes": _age_minutes(last_run_dt, now),
    }, warnings


def read_log_tail(path: Path, n: int = 8) -> tuple[list[str], list[str]]:
    """Last `n` non-empty lines of an append-only log file, oldest first (so
    a template can render them in natural reading order). Missing file is
    not a warning — a brand-new vault checkout has no logs yet; that's
    expected state, not a fault. A read error (permissions, odd encoding)
    degrades to an empty list plus a warning, per this package's never-crash
    rule.
    """
    warnings: list[str] = []
    if not path.exists():
        return [], warnings
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"health.log_tail: could not read {path} ({exc})")
        return [], warnings
    lines = [ln.rstrip("\n") for ln in text.splitlines() if ln.strip()]
    return lines[-n:], warnings


def parse_llm_cap(rules_md_path: Path) -> tuple[int | None, list[str]]:
    """Reads `max_llm_calls_per_day` out of Sync/Opportunities/rules.md — the
    scout's own configured cap, so the dashboard's "LLM budget used/cap"
    stat (proposal §4.4 Systems) always agrees with what the scout is
    actually enforcing rather than a second hardcoded number drifting out
    of sync with it. Missing file or missing line degrades to `None`
    (rendered as "cap unknown", never a guessed default).
    """
    warnings: list[str] = []
    text = _util.read_text(rules_md_path, warnings, "health.llm_cap")
    if text is None:
        return None, warnings
    m = re.search(r"^max_llm_calls_per_day:\s*(\d+)\s*$", text, re.MULTILINE)
    if not m:
        warnings.append(f"health.llm_cap: no max_llm_calls_per_day line found in {rules_md_path}")
        return None, warnings
    return int(m.group(1)), warnings


def build_dashboard_build_health(
    build_log_tail: list[str], generated_at: str, warning_count: int
) -> dict:
    """Health row for the dashboard's own build system — the 4th row the
    proposal's Phase 1 acceptance criterion ("Systems reports all four
    systems with correct ages") requires alongside canvas/scout/watchdog.

    `build_log_tail` is read *before* this run appends its own line (see
    build.py), so `recent_failures` counts consecutive `BUILD FAILED`
    entries strictly preceding this run — mirroring the scout's own
    consecutive-failure doctrine (a streak that reaches
    FAILURE_STREAK_ALERT means something is actually broken; 1-2 is
    tolerated as transient). This run only reaches this function at all if
    it is itself succeeding, so `status` reflects *recent history*, not
    "did this build work" (it did — data.json is being written).
    """
    recent_failures = 0
    for line in reversed(build_log_tail):
        if "BUILD FAILED" in line:
            recent_failures += 1
        else:
            break
    status = "alert" if recent_failures >= FAILURE_STREAK_ALERT else "ok"
    return {
        "status": status,
        "last_build": generated_at,
        "age_minutes": 0.0,
        "warning_count": warning_count,
        "recent_failures": recent_failures,
    }


def find_expiries(upcoming_events: list[dict]) -> list[dict]:
    """Scan Upcoming Events (already parsed by parsers.schedule) for
    token/credential-expiry rows, keyed on the words 'token' + 'expir'
    appearing together in the event text (case-insensitive). This is a
    heuristic, documented here and in DATA_CONTRACT.md, not a guarantee -
    it exists so the Canvas token's 2 Dec 2026 expiry (and any future one)
    shows up on the Systems page without hand-wiring today's specific date.
    """
    out = []
    for e in upcoming_events:
        text = e["event"] or ""
        low = text.lower()
        if "token" in low and "expir" in low:
            what = text.split(" — ")[0].split(" (")[0].strip()
            out.append({"what": what, "date": e["date"], "days_left": e["days_left"]})
    return out


# ---------------------------------------------------------------------------
# Dashboard v2, Phase 3: the Systems page (proposal 2026-11-16-dashboard-v2 §4.4, amended 7 Dec 2026)
# ---------------------------------------------------------------------------

def _read_json_file(path: Path, label: str, warnings: list[str]):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"health.{label}: could not read {path.name} ({exc.__class__.__name__})")
        return None


def build_brief_health(state_path: Path, now: _dt.datetime) -> tuple[dict, list[str]]:
    """Sync/Brief/.state.json (the brief runner, read only): last check, last brief and its reason, result,
    failures today. Status: ok when the last result is ok (or nothing has run yet), alert otherwise."""
    warnings: list[str] = []
    st = _read_json_file(state_path, "brief", warnings)
    if not isinstance(st, dict):
        return {"status": "unknown", "detail": "no brief runner state yet", "last_check": None,
                "last_check_age_minutes": None, "last_brief": None, "last_reason": None, "last_result": None,
                "failures_today": 0, "attempts_today": 0, "health_flag": None}, warnings
    today = now.date().isoformat()
    same_day = st.get("date") == today
    result = st.get("last_result")
    status = "ok" if result in (None, "ok") else "alert"
    if st.get("health_flag"):
        status = "alert"
    last_check = _parse_any_iso(st.get("last_check"))
    detail = f"last brief {st.get('last_success') or 'never'} ({st.get('last_reason') or 'no reason recorded'}), result {result or 'none'}"
    return {"status": status, "detail": detail,
            "last_check": st.get("last_check"), "last_check_age_minutes": _age_minutes(last_check, now),
            "last_brief": st.get("last_success"), "last_attempt": st.get("last_attempt"),
            "last_reason": st.get("last_reason"), "last_result": result,
            "failures_today": int(st.get("failures_today") or 0) if same_day else 0,
            "attempts_today": int(st.get("attempts_today") or 0) if same_day else 0,
            "health_flag": st.get("health_flag")}, warnings


THERMAL_DAYS = 7


def build_thermal(csv_path: Path, now: _dt.datetime) -> tuple[dict, list[str]]:
    """Sync/Brief/thermal.csv (time,battery_temp_c,lid,power,activity): the latest reading, the highest in the
    last 7 days, and how many of the last 7 days' readings were taken with the lid closed."""
    warnings: list[str] = []
    empty = {"latest": None, "max_7d": None, "readings_7d": 0, "lid_closed_7d": 0}
    if not csv_path.exists():
        return empty, warnings
    try:
        lines = csv_path.read_text(encoding="utf-8").splitlines()
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"health.thermal: could not read thermal.csv ({exc.__class__.__name__})")
        return empty, warnings
    rows = []
    for line in lines[1:] if lines and lines[0].startswith("time,") else lines:
        parts = line.split(",")
        if len(parts) < 4:
            continue
        ts = _parse_any_iso(parts[0])
        try:
            temp = float(parts[1]) if parts[1].strip() else None
        except ValueError:
            temp = None
        if ts is None:
            continue
        rows.append({"time": parts[0], "ts": ts, "temp_c": temp, "lid": parts[2].strip() or None,
                     "power": parts[3].strip() or None})
    if not rows:
        return empty, warnings
    cutoff = now - _dt.timedelta(days=THERMAL_DAYS)
    recent = [r for r in rows if r["ts"] >= cutoff]
    pub = lambda r: {k: r[k] for k in ("time", "temp_c", "lid", "power")}  # noqa: E731
    latest = max(rows, key=lambda r: r["ts"])
    hot = [r for r in recent if r["temp_c"] is not None]
    return {"latest": pub(latest), "max_7d": pub(max(hot, key=lambda r: r["temp_c"])) if hot else None,
            "readings_7d": len(recent), "lid_closed_7d": sum(1 for r in recent if r["lid"] == "closed")}, warnings


def build_inbox_health(vault_root: Path) -> tuple[dict, list[str]]:
    """Sync/Inbox/inbox.jsonl and .applied.json (read only): counts, and every line that failed to apply,
    newest first, with its type and the applier's detail. Never shows a note's text."""
    warnings: list[str] = []
    out = {"lines": 0, "applied": 0, "failed": 0, "pending": 0, "failures": []}
    inbox = vault_root / "Sync" / "Inbox" / "inbox.jsonl"
    if not inbox.exists():
        return out, warnings
    try:
        lines = [ln for ln in inbox.read_text(encoding="utf-8").split("\n") if ln.strip()]
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"health.inbox: could not read inbox.jsonl ({exc.__class__.__name__})")
        return out, warnings
    applied = _read_json_file(vault_root / "Sync" / "Inbox" / ".applied.json", "inbox", warnings)
    applied = applied if isinstance(applied, dict) else {}
    out["lines"] = len(lines)
    out["applied"] = sum(1 for v in applied.values() if isinstance(v, dict) and v.get("ok"))
    failures = []
    for k, v in applied.items():
        if not isinstance(v, dict) or v.get("ok"):
            continue
        try:
            n = int(k)
        except ValueError:
            continue
        kind = None
        if 1 <= n <= len(lines):
            try:
                obj = json.loads(lines[n - 1])
                kind = obj.get("type") if isinstance(obj, dict) else None
            except ValueError:
                kind = None
        failures.append({"line": n, "type": kind, "at": v.get("at"), "detail": v.get("detail") or ""})
    failures.sort(key=lambda f: f["line"], reverse=True)
    out["failed"] = len(failures)
    out["pending"] = max(0, len(lines) - len(applied))
    out["failures"] = failures
    return out, warnings


_FAILURE_RE = re.compile(r"\b(ERROR|FAILED|Traceback)\b|: failed\b|\bfailed\b")
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T[0-9:.]+(?:[+-]\d{2}:\d{2}|Z)?)\s+(.*)$")
FAILURE_DAYS = 7
FAILURE_LIMIT = 12


def recent_failures(logs: dict, now: _dt.datetime, watchdog_health: dict | None = None) -> list[dict]:
    """Failure lines from the last 7 days of each log ({label: path}, last 200 lines each) and every watchdog
    monitor not ok: [{source, ts, text}], newest first, at most 12."""
    out = []
    cutoff = now - _dt.timedelta(days=FAILURE_DAYS)
    for label, path in logs.items():
        if not Path(path).exists():
            continue
        try:
            tail = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
        except Exception:  # noqa: BLE001
            continue
        for line in tail:
            m = _TS_RE.match(line.strip())
            if not m or not _FAILURE_RE.search(m.group(2)):
                continue
            ts = _parse_any_iso(m.group(1))
            if ts is None or ts < cutoff:
                continue
            out.append({"source": label, "ts": ts.isoformat(), "text": m.group(2)[:300]})
    for name, mon in ((watchdog_health or {}).get("monitors") or {}).items():
        if isinstance(mon, dict) and mon.get("status") not in (None, "ok"):
            out.append({"source": f"watchdog: {name}", "ts": mon.get("last_check"),
                        "text": f"{mon.get('status')}: {mon.get('reason') or 'no reason given'}"})
    out.sort(key=lambda f: f["ts"] or "", reverse=True)
    return out[:FAILURE_LIMIT]


def data_age(label: str, iso: str | None, now: _dt.datetime) -> dict:
    return {"label": label, "at": iso, "age_minutes": _age_minutes(_parse_any_iso(iso), now)}


def last_ledger_op(ops_path: Path) -> str | None:
    """The `ts` of the last line of Ledger/ops.jsonl (read only), or None."""
    if not ops_path.exists():
        return None
    try:
        with open(ops_path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            tail = fh.read().decode("utf-8", errors="replace").strip().splitlines()
        return json.loads(tail[-1]).get("ts") if tail else None
    except Exception:  # noqa: BLE001
        return None

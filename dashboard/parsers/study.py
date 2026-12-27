"""parsers/study.py — reads the Study Engine's published export (Study Engine 2.0, Phase 2).

Contract: `Study/DATA_CONTRACT.md` (the Study Engine is the sole writer of
`Study/_export/study_export.json`). This parser is a pure *consumer* (proposal
2026-10-01-study-engine-2-dashboard §4.1):

  - it reads exactly one data file, `Study/_export/study_export.json`;
  - it never imports from `Study/`, never runs `study.py`, never parses decks/logs/`_state/`;
  - the only other thing it looks at is file *modification times* under `Study/`, to notice
    that the export is older than the sources it was built from;
  - it never raises: every problem degrades to a status + message the Study tab shows.

The returned payload is NOT part of data.json and never reaches artifact.html — `build.py`
hands it straight to the local-only render path (README.md rule: Study data stays Mac-only).
"""
from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path

SUPPORTED_SCHEMA = 1
SGT = _dt.timezone(_dt.timedelta(hours=8))
STALE_GRACE_SECONDS = 60

REQUIRED_KEYS = ("generated_at", "modules", "cards", "review_days", "topic_grades",
                 "open_sheets", "fsrs", "config")

MSG_MISSING = ("Study data unavailable — the Study Engine has not exported yet. "
               "Run: python3 -B Study/_engine/study.py export")
MSG_STALE = ("Study data is older than your latest review or deck edit. It refreshes after your "
             "next log-review or session, or run study.py export.")


def _msg_invalid(reason: str) -> str:
    return f"Study export could not be read ({reason}). Run study.py export; if it persists, run study.py check."


def _msg_unsupported(version) -> str:
    return f"Study export is schema v{version}; this dashboard reads v1. Update the dashboard (see Control/contracts.md)."


def _payload(status: str, message: str, export=None, generated_at=None, newest_source=None) -> dict:
    return {"status": status, "message": message, "export": export,
            "generated_at": generated_at, "newest_source": newest_source}


def _parse_iso(text) -> _dt.datetime | None:
    if not isinstance(text, str):
        return None
    try:
        d = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=SGT)


def _newest_source_mtime(study_dir: Path) -> float | None:
    """Newest mtime among the export's inputs. Study/Review/ is deliberately excluded:
    grading a sheet in Obsidian changes nothing in the export."""
    patterns = ("*/*/Cards/*.md", "*/*/_topics.md", "Log/reviews/*.md", "_config.md")
    newest = None
    for pat in patterns:
        for p in study_dir.glob(pat):
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            if newest is None or m > newest:
                newest = m
    return newest


def parse_study_export(vault_root: Path, now: _dt.datetime) -> tuple[dict, list[str]]:
    """Returns (payload, warnings). Never raises. Warnings (each prefixed `study: `) are
    produced only for broken states (missing / invalid / unsupported); `stale` is a normal
    state after a deck edit and only shows the in-page banner."""
    try:
        return _parse(Path(vault_root), now)
    except Exception as e:  # noqa: BLE001 — a consumer must degrade, never fail
        msg = _msg_invalid(f"unexpected {type(e).__name__}")
        return _payload("invalid", msg), [f"study: {msg}"]


def _broken(status: str, message: str) -> tuple[dict, list[str]]:
    return _payload(status, message), [f"study: {message}"]


def _parse(vault_root: Path, now: _dt.datetime) -> tuple[dict, list[str]]:
    study_dir = vault_root / "Study"
    path = study_dir / "_export" / "study_export.json"
    if not path.is_file():
        return _broken("missing", MSG_MISSING)
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _broken("invalid", _msg_invalid(f"not valid JSON: {type(e).__name__}"))
    if not isinstance(obj, dict):
        return _broken("invalid", _msg_invalid("top level is not an object"))
    if obj.get("contract") != "study-export":
        return _broken("invalid", _msg_invalid("not a study-export file"))
    ver = obj.get("schema_version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver < 1:
        return _broken("invalid", _msg_invalid("bad schema_version"))
    if ver > SUPPORTED_SCHEMA:
        return _broken("unsupported", _msg_unsupported(ver))
    missing = [k for k in REQUIRED_KEYS if k not in obj]
    if missing:
        return _broken("invalid", _msg_invalid("missing " + ", ".join(missing)))
    generated = _parse_iso(obj.get("generated_at"))
    if generated is None:
        return _broken("invalid", _msg_invalid("generated_at is not a timestamp"))

    gen_text = obj["generated_at"]
    newest = _newest_source_mtime(study_dir)
    if newest is not None and newest - generated.timestamp() > STALE_GRACE_SECONDS:
        newest_iso = _dt.datetime.fromtimestamp(newest, SGT).isoformat(timespec="seconds")
        return _payload("stale", MSG_STALE, obj, gen_text, newest_iso), []
    return _payload("ok", "", obj, gen_text, None), []

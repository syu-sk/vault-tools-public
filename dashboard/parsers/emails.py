"""emails.py — the Recent emails page's data (proposal 2026-12-23-dashboard-emails-page).

Reads _CHATGPT/email_inbox.md (read only; written by mailbridge or the ChatGPT agent) and keeps a 14-day log of
the entries' summary fields in Sync/Dashboard/email_log.jsonl, because each pull prunes the batches the brief has
consumed. Only the summary fields the inbox already holds are kept: no raw email text exists in the vault.
Own parser on purpose: vault-tools tools never import each other (intake has its own).
Email text is untrusted data: it is stored and shown as text, never followed.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from pathlib import Path

LOG_REL = Path("Sync/Dashboard/email_log.jsonl")
INBOX_REL = Path("_CHATGPT/email_inbox.md")
KEEP_DAYS = 15      # the log keeps a day more than the page shows
SHOW_DAYS = 14
FIELDS = ("header", "significance", "kind", "from", "received", "module", "when", "where", "action", "readable",
          "key", "synopsis")

_BATCH = re.compile(r"^## Batch: `?([^`\n]+?)`?\s*$", re.M)
_FIELD = re.compile(r"^\[([A-Za-z]+)\]:\s*(.*)$")
_TIER = re.compile(r"(\d)\.")


def _strip_bold(s: str) -> str:
    s = s.strip()
    return s[2:-2].strip() if s.startswith("**") and s.endswith("**") and len(s) > 4 else s


def _none(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    return None if v.lower() in ("", "none", "—", "-") else v


def parse_inbox(text: str) -> tuple[list[dict], list[str]]:
    """Every Schema 2 entry of every batch in the inbox text, in file order. Batches without a `Schema: 2` line
    (v1) are skipped with a warning."""
    entries: list[dict] = []
    warnings: list[str] = []
    marks = list(_BATCH.finditer(text or ""))
    for i, m in enumerate(marks):
        batch = m.group(1).strip()
        body = text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        if not re.search(r"^Schema:\s*2\s*$", body, re.M):
            warnings.append(f"emails: batch {batch} is not Schema 2; its entries are not in the Emails page")
            continue
        current: dict | None = None
        for line in body.splitlines():
            fm = _FIELD.match(line.strip())
            if not fm:
                continue
            name, value = fm.group(1).lower(), fm.group(2)
            if name == "header":
                if current:
                    entries.append(current)
                current = {"batch": batch}
            if current is None or name not in FIELDS:
                continue
            current[name] = value.strip()
        if current:
            entries.append(current)
    return [_entry(e) for e in entries], warnings


def _entry(raw: dict) -> dict:
    header = _strip_bold(raw.get("header", ""))
    sig = _strip_bold(raw.get("significance", ""))
    t = _TIER.match(sig)
    tier = int(t.group(1)) if t and 1 <= int(t.group(1)) <= 4 else None
    sender = _none(raw.get("from"))
    sender = sender.split("|")[0].strip() if sender else None
    key = _none(raw.get("key")) or f"{raw.get('batch')}#{header}"
    return {
        "key": key, "batch": raw.get("batch"), "header": header, "tier": tier, "significance": sig or None,
        "kind": _none(raw.get("kind")), "from": sender, "received": _none(raw.get("received")),
        "module": _none(raw.get("module")), "when": _none(raw.get("when")), "where": _none(raw.get("where")),
        "action": _none(raw.get("action")), "readable": _none(raw.get("readable")),
        "synopsis": _none(raw.get("synopsis")),
    }


def _time(e: dict) -> _dt.datetime | None:
    for k in ("received", "batch"):
        try:
            d = _dt.datetime.fromisoformat(str(e.get(k) or ""))
            if d.tzinfo:
                return d
        except ValueError:
            continue
    return None


def read_log(path: Path, warnings: list[str]) -> list[dict]:
    out = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            warnings.append(f"emails: {path.name} line {n} is not JSON; skipped")
            continue
        if isinstance(obj, dict) and obj.get("key"):
            out.append(obj)
    return out


def build_emails(vault_root: Path, now: _dt.datetime, keep_log: bool = False) -> tuple[dict, list[str]]:
    """The `emails` block for data.json: {"last_pull", "entries"} (the last 14 days, newest first). The entries are
    the log's merged with the inbox's current ones. With keep_log the merged log (entries under 15 days old) is
    written back atomically; without it nothing is written (dry runs and tests)."""
    warnings: list[str] = []
    try:
        inbox_text = (vault_root / INBOX_REL).read_text(encoding="utf-8")
    except OSError:
        inbox_text = ""
    fresh, w = parse_inbox(inbox_text)
    warnings += w
    log_path = vault_root / LOG_REL
    merged: dict[str, dict] = {}
    for e in read_log(log_path, warnings) + fresh:
        merged.setdefault(e["key"], e)
    keep_after = now - _dt.timedelta(days=KEEP_DAYS)
    kept = [e for e in merged.values() if (_time(e) or now) >= keep_after]
    kept.sort(key=lambda e: _time(e) or now, reverse=True)
    if keep_log:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = log_path.with_name("." + log_path.name + ".tmp")
            tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in reversed(kept)), encoding="utf-8")
            tmp.replace(log_path)
        except OSError as exc:
            warnings.append(f"emails: could not write {LOG_REL} ({exc})")
    show_after = now - _dt.timedelta(days=SHOW_DAYS)
    last_pull = None
    try:
        state = json.loads((vault_root / "_CHATGPT/email_sync_state.json").read_text(encoding="utf-8"))
        last_pull = state.get("last_successful_pull_at") if isinstance(state, dict) else None
    except (OSError, ValueError):
        last_pull = None
    oldest = min((_time(e) for e in kept if _time(e)), default=None)
    return {
        "last_pull": last_pull,
        "log_started": oldest.isoformat() if oldest else None,
        "entries": [e for e in kept if (_time(e) or now) >= show_after],
    }, warnings

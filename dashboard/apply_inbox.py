#!/usr/bin/env python3
"""apply_inbox.py — applies the dashboard's answers (proposal 2026-11-16-dashboard-v2, §4.2, §4.10).

serve.py appends one validated JSON object per line to VAULT/Sync/Inbox/inbox.jsonl and then runs
this script. It reads the lines not yet in Sync/Inbox/.applied.json, validates each one again, runs
the fixed command for its type with validated arguments (an argument list, never a shell, 30 s
timeout each), records {line_number: {"ok", "at", "detail"}} in .applied.json, and rebuilds the
dashboard once if anything was applied. A failed command leaves its line marked failed.

  answer   -> ledger_cli.py answer <question_id> <value> [--always]
  done     -> ledger_cli.py done <item_id>
  skip     -> ledger_cli.py skip <item_id>
  ack      -> ledger_cli.py ack <key>
  note     -> "- <text>" appended to VAULT/Inbox.md
  verdict  -> scout_cli.py verdict <posting_id> <verdict> [--reason <reason>]
              (on since scout-v2 Phase 4 shipped the command: SCOUT_VERDICT_AVAILABLE)
  attempt  -> vault-tools/study/study_cli.py apply-attempt --file <temp file holding that one line>
              (fields defined by proposal 2026-11-16-study-engine-v3 §4.8; study_cli.py computes the mark)

Usage: /usr/local/bin/python3 -B apply_inbox.py [--vault-root PATH] [--no-rebuild]
Exit code 0 (also when a line failed or another applier holds the lock), 1 if the inbox cannot be read.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SGT = _dt.timezone(_dt.timedelta(hours=8))
HERE = Path(__file__).resolve().parent
TOOLS_DIR = HERE.parent
LEDGER_CLI = TOOLS_DIR / "ledger" / "ledger_cli.py"
SCOUT_CLI = TOOLS_DIR / "scout" / "scout_cli.py"
BUILD = HERE / "build.py"
PYTHON = "/usr/local/bin/python3" if os.path.exists("/usr/local/bin/python3") else sys.executable
COMMAND_TIMEOUT_SECONDS = 30
REBUILD_TIMEOUT_SECONDS = 180

# scout_cli.py gained its `verdict` command in scout-v2 Phase 4 (11 Dec 2026), so verdict lines are applied.
# Set this back to False to refuse them again.
SCOUT_VERDICT_AVAILABLE = True


def _vault_root():
    """Where the Obsidian vault is. OBS_VAULT_ROOT wins; then
    the usual folders. Never raises."""
    for c in (os.environ.get("OBS_VAULT_ROOT"), os.path.expanduser("~/vault"),
              os.path.expanduser("~/Documents/vault")):
        if c and os.path.isdir(c):
            return os.path.abspath(c)
    return os.path.expanduser("~/vault")


def inbox_path(vault_root: Path) -> Path:
    return Path(vault_root) / "Sync" / "Inbox" / "inbox.jsonl"


def applied_path(vault_root: Path) -> Path:
    return Path(vault_root) / "Sync" / "Inbox" / ".applied.json"


# ---------------------------------------------------------------------------
# Validation (§4.2 table, §4.10 field patterns). serve.py imports this.
# ---------------------------------------------------------------------------

MAX_BODY_BYTES = 4096
NOTE_MAX_CHARS = 300
REASON_CODES = ("domain", "role_type", "company", "location", "pay", "timing", "ineligible", "low_quality", "other")

PATTERNS = {
    "question_id": re.compile(r"q[0-9a-f]{6,12}"),
    "item_id": re.compile(r"[0-9a-f]{12,16}"),
    "posting_id": re.compile(r"[0-9a-f]{12,16}"),
    "key": re.compile(r"[a-z0-9:_\-\.]{1,80}"),
    "value": re.compile(r"yes|no"),
    "verdict": re.compile(r"apply|applied|later|no"),
}

# type -> (required fields, optional fields)
TYPES = {
    "answer": (("question_id", "value"), ("always",)),
    "done": (("item_id",), ()),
    "skip": (("item_id",), ()),
    "ack": (("key",), ()),
    "note": (("text",), ()),
    "verdict": (("posting_id", "verdict"), ("reason",)),
}
# `attempt` (study-engine-v3 §4.8) has its own checks in validate_attempt: its response can be a string, a number
# or a small matrix of strings, which a single pattern cannot describe.
DEFERRED_TYPES: dict[str, str] = {}
ATTEMPT_FIELDS = ("question", "response", "ticked", "seconds")
ATTEMPT_QUESTION = re.compile(r"[a-z0-9]+-a\d{2}-\d{3}")

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")


def clean_text(s: str) -> str:
    return _CONTROL.sub(" ", s).strip()


def _small_int(v, lo, hi) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def validate_attempt(obj: dict) -> tuple[dict | None, str]:
    """study-engine-v3 §4.8: question id; exactly one of response and ticked; seconds 0-7200. Never a mark."""
    extra = set(obj) - {"type"} - set(ATTEMPT_FIELDS)
    if extra:
        return None, f"unexpected field {sorted(extra)[0]}"
    q = obj.get("question")
    if not isinstance(q, str) or not ATTEMPT_QUESTION.fullmatch(q):
        return None, "question does not match its pattern"
    if not _small_int(obj.get("seconds"), 0, 7200):
        return None, "seconds must be a whole number from 0 to 7200"
    if ("response" in obj) == ("ticked" in obj):
        return None, "an attempt has exactly one of response and ticked"
    clean = {"type": "attempt", "question": q, "seconds": obj["seconds"]}
    if "response" in obj:
        r = obj["response"]
        if isinstance(r, bool):
            return None, "response must be text, a number or a matrix"
        if isinstance(r, str):
            if len(r) > 200:
                return None, "response is longer than 200 characters"
            r = clean_text(r)
        elif isinstance(r, (int, float)):
            if r != r or r in (float("inf"), float("-inf")):
                return None, "response must be a finite number"
        elif isinstance(r, list):
            if not r or len(r) > 10 or not all(isinstance(row, list) and 0 < len(row) <= 10 for row in r):
                return None, "a matrix response has 1 to 10 rows of 1 to 10 entries"
            if not all(isinstance(x, str) and len(x) <= 20 for row in r for x in row):
                return None, "matrix entries are strings of at most 20 characters"
            r = [[clean_text(x) for x in row] for row in r]
        else:
            return None, "response must be text, a number or a matrix"
        clean["response"] = r
    else:
        t = obj["ticked"]
        if not isinstance(t, list) or len(t) > 20 or not all(_small_int(i, 0, 19) for i in t):
            return None, "ticked is a list of at most 20 whole numbers from 0 to 19"
        clean["ticked"] = t
    return clean, ""


def validate(obj) -> tuple[dict | None, str]:
    """(clean object, "") or (None, reason). Every field is checked; unknown fields are refused."""
    if not isinstance(obj, dict):
        return None, "body is not a JSON object"
    t = obj.get("type")
    if t in DEFERRED_TYPES:
        return None, DEFERRED_TYPES[t]
    if t == "attempt":
        return validate_attempt(obj)
    if not isinstance(t, str) or t not in TYPES:
        return None, "unknown type"
    required, optional = TYPES[t]
    extra = set(obj) - {"type"} - set(required) - set(optional)
    if extra:
        return None, f"unexpected field {sorted(extra)[0]}"
    clean: dict = {"type": t}
    for f in required:
        if f not in obj:
            return None, f"missing field {f}"
    for f in required + optional:
        if f not in obj:
            continue
        v = obj[f]
        if f == "always":
            if not isinstance(v, bool):
                return None, "always must be true or false"
        elif f == "text":
            if not isinstance(v, str):
                return None, "text must be a string"
            v = clean_text(v)
            if not v or len(v) > NOTE_MAX_CHARS:
                return None, f"text must be 1 to {NOTE_MAX_CHARS} characters"
        elif f == "reason":
            if v not in REASON_CODES:
                return None, "reason is not one of the scout's reason codes"
        else:
            if not isinstance(v, str) or not PATTERNS[f].fullmatch(v):
                return None, f"{f} does not match its pattern"
        clean[f] = v
    if t == "verdict" and clean["verdict"] == "no" and "reason" not in clean:
        return None, "a no verdict needs a reason"
    return clean, ""


# ---------------------------------------------------------------------------
# Mapping to fixed commands
# ---------------------------------------------------------------------------

def study_cli(vault_root: Path) -> Path:
    """Study Engine v3 lives in vault-tools (study-engine-v3 §4.3), not in the vault."""
    return (TOOLS_DIR / "study" / "study_cli.py").resolve()


def command_for(line: dict, vault_root: Path) -> list[str] | None:
    """The argument list for a validated line, or None for `note` (handled in-process)."""
    t = line["type"]
    ledger = [PYTHON, "-B", str(LEDGER_CLI), "--vault-root", str(vault_root)]
    if t == "answer":
        return ledger + ["answer", line["question_id"], line["value"]] + (["--always"] if line.get("always") else [])
    if t in ("done", "skip"):
        return ledger + [t, line["item_id"]]
    if t == "ack":
        return ledger + ["ack", line["key"]]
    if t == "verdict":
        return ([PYTHON, "-B", str(SCOUT_CLI), "verdict", line["posting_id"], line["verdict"]]
                + (["--reason", line["reason"]] if line.get("reason") else []))
    if t == "note":
        return None
    raise ValueError(f"no command for {t}")


def summarize_output(stdout: str, stderr: str) -> str:
    """One line for .applied.json. The ledger prints a JSON result for done/skip (applied, held or
    rejected through its policy); other commands print a line of text."""
    try:
        res = json.loads(stdout)
    except ValueError:
        res = None
    if isinstance(res, dict):
        for key, field, prefix in (("applied", "summary", ""), ("held", "text", "held as a question: "),
                                   ("rejected", "reason", "rejected: ")):
            rows = res.get(key) or []
            if rows and isinstance(rows[0], dict):
                return prefix + str(rows[0].get(field) or rows[0].get("question_id") or key)
    lines = [ln for ln in (stdout.strip() or stderr.strip()).splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def run_command(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS,
                           stdin=subprocess.DEVNULL)
        return p.returncode, summarize_output(p.stdout, p.stderr)[:300]
    except subprocess.TimeoutExpired:
        return -1, f"timed out after {COMMAND_TIMEOUT_SECONDS} s"
    except OSError as exc:
        return -1, f"could not start ({exc.__class__.__name__})"


def append_note(vault_root: Path, text: str) -> tuple[int, str]:
    path = Path(vault_root) / "Inbox.md"
    try:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        prefix = "" if existing.endswith("\n") else ("\n" if existing else "# Inbox\n\n")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{prefix}- {clean_text(text)}\n")
        return 0, "added to Inbox.md"
    except OSError as exc:
        return 1, f"could not write Inbox.md ({exc.__class__.__name__})"


def apply_line(line: dict, vault_root: Path, run=None) -> tuple[bool, str]:
    run = run or run_command
    t = line["type"]
    if t == "note":
        rc, detail = append_note(vault_root, line["text"])
        return rc == 0, detail
    if t == "verdict" and not SCOUT_VERDICT_AVAILABLE:
        return False, "verdicts are not available yet (scout_cli.py verdict ships with scout-v2 Phase 4)"
    if t == "attempt":
        return apply_attempt(line, vault_root, run)
    rc, detail = run(command_for(line, vault_root))
    return rc == 0, detail or f"exit {rc}"


def apply_attempt(line: dict, vault_root: Path, run) -> tuple[bool, str]:
    """study_cli.py apply-attempt --file <temp file holding that one line> (study-engine-v3 §4.5, §4.8).
    study_cli.py computes the mark itself from the response or the ticked criteria."""
    fd, tmp = tempfile.mkstemp(prefix="vault-attempt-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({k: v for k, v in line.items() if k != "ts"}, fh)
        rc, detail = run([PYTHON, "-B", str(study_cli(vault_root)), "--vault-root", str(vault_root),
                          "apply-attempt", "--file", tmp])
        return rc == 0, detail or f"exit {rc}"
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# The pass over the inbox
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return _dt.datetime.now(SGT).isoformat(timespec="seconds")


def read_applied(vault_root: Path) -> dict:
    try:
        data = json.loads(applied_path(vault_root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_applied(vault_root: Path, applied: dict) -> None:
    path = applied_path(vault_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".tmp-{path.name}-{os.getpid()}")
    ordered = dict(sorted(applied.items(), key=lambda kv: int(kv[0])))
    tmp.write_text(json.dumps(ordered, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def pending_lines(vault_root: Path, applied: dict) -> list[tuple[int, str]]:
    path = inbox_path(vault_root)
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the file ends with a newline
    return [(i, raw) for i, raw in enumerate(lines, start=1) if str(i) not in applied]


def apply_pending(vault_root: Path, run=None, rebuild=None) -> list[tuple[int, bool, str]]:
    """One line at a time, in order, until no unprocessed line is left. Returns [(line, ok, detail)]."""
    results = []
    applied = read_applied(vault_root)
    while True:
        todo = pending_lines(vault_root, applied)
        if not todo:
            break
        for n, raw in todo:
            try:
                obj = json.loads(raw)
            except ValueError:
                ok, detail = False, "not valid JSON"
            else:
                payload = {k: v for k, v in obj.items() if k != "ts"} if isinstance(obj, dict) else obj
                clean, why = validate(payload)
                if clean is None:
                    ok, detail = False, f"refused: {why}"
                else:
                    try:
                        ok, detail = apply_line(clean, vault_root, run)
                    except Exception as exc:  # noqa: BLE001 - one bad line never stops the rest
                        ok, detail = False, f"applier error ({exc.__class__.__name__})"
            applied[str(n)] = {"ok": ok, "at": _now_iso(), "detail": detail}
            write_applied(vault_root, applied)
            results.append((n, ok, detail))
    if results:
        (rebuild or run_rebuild)(vault_root)
    return results


def run_rebuild(vault_root: Path) -> None:
    try:
        subprocess.run([PYTHON, "-B", str(BUILD), "--vault-root", str(vault_root), "--now"],
                       capture_output=True, text=True, timeout=REBUILD_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        pass


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Apply the dashboard's inbox lines.")
    p.add_argument("--vault-root", type=Path, default=Path(_vault_root()))
    p.add_argument("--no-rebuild", action="store_true", help="do not rebuild the dashboard afterwards")
    args = p.parse_args(argv)
    vault = args.vault_root.resolve()
    path = inbox_path(vault)
    if not path.exists():
        print("inbox: nothing to apply")
        return 0
    try:
        lock_fh = open(path, "r", encoding="utf-8")
    except OSError as exc:
        print(f"inbox: cannot read ({exc.__class__.__name__})", file=sys.stderr)
        return 1
    with lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("inbox: another applier is running")
            return 0
        results = apply_pending(vault, rebuild=(lambda v: None) if args.no_rebuild else None)
    for n, ok, detail in results:
        print(f"line {n}: {'ok' if ok else 'FAILED'} {detail}")
    if not results:
        print("inbox: nothing to apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())

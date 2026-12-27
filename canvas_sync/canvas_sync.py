#!/usr/bin/env python3
"""
Canvas sync script.

Pulls active courses and their assignments from NUS Canvas via the Canvas
REST API and writes Claude-friendly markdown dumps into this same folder
(courses.md, assignments.md). Courses listed in completed_courses.md are
excluded entirely.

A background launchd job (see com.example.canvasnussync.plist) invokes this
script every 5 minutes, but it only actually hits the network at the times
listed in schedule.md — everything else is a cheap no-op. Change when
syncs happen by editing schedule.md; nothing else needs to change.

Requires a Canvas Personal Access Token saved as the sole contents of a
plain-text file named ".token" in this same folder. Never commit/share
that file; it is a secret.

Run:  python3 canvas_sync.py            (normal — only syncs at a scheduled time)
      python3 canvas_sync.py --now      (force an immediate sync regardless of schedule.md)

Exit code 0 = either a successful sync, or a quiet no-op (not a scheduled
time yet). Non-zero = a real failure; existing output files are left
untouched so a failed run never wipes out good data from the previous sync.
"""
import json
import os
import ssl
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone

# macOS's python.org-distributed Python 3 doesn't hook into the system
# keychain, so urllib's default SSL context often can't find a trusted CA
# bundle ("CERTIFICATE_VERIFY_FAILED: unable to get local issuer
# certificate") even though the site's certificate is perfectly valid. Use
# certifi's bundle when available; fall back to the (possibly broken)
# default otherwise so this doesn't hard-crash on import.
try:
    import certifi

    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    _SSL_CONTEXT = None

BASE_URL = "https://canvas.example.edu/api/v1"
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

DATA_DIR = os.path.join(_vault_root(), "Sync", "Canvas")
TOKEN_PATH = os.path.join(DATA_DIR, ".token")
COMPLETED_PATH = os.path.join(DATA_DIR, "completed_courses.md")
SCHEDULE_PATH = os.path.join(DATA_DIR, "schedule.md")
COURSES_OUT = os.path.join(DATA_DIR, "courses.md")
ASSIGNMENTS_OUT = os.path.join(DATA_DIR, "assignments.md")
STATE_PATH = os.path.join(DATA_DIR, ".sync_state.json")

# How wide a window (in minutes) counts as "on time" for a scheduled slot.
# Must be at least as long as the launchd StartInterval (currently 5 min);
# kept wider than that here so a delayed wake (sleep, slow boot, etc.)
# doesn't cause a slot to be missed entirely.
CHECK_WINDOW_MINUTES = 10

DEFAULT_SCHEDULE = [(0, 0), (4, 0), (8, 0), (12, 0), (16, 0), (20, 0)]
FORCE_FLAGS = {"--now", "--force", "-f"}


def _keychain_secret(service, account=os.environ.get("VAULT_KEYCHAIN_ACCOUNT", "vault-tools")):
    """Read one secret from the macOS Keychain. Returns None, never raises."""
    try:
        import subprocess
        out = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True, text=True, timeout=10)
        if out.returncode != 0:
            return None
        return out.stdout.strip() or None
    except Exception:
        return None


def load_token():
    if not os.path.isfile(TOKEN_PATH):
        sys.exit(
            f"ERROR: token file not found at {TOKEN_PATH}. "
            f"Create it containing only your Canvas Personal Access Token."
        )
    with open(TOKEN_PATH, "r") as f:
        token = f.read().strip()
    if not token:
        sys.exit(f"ERROR: token file at {TOKEN_PATH} is empty.")
    if token == "keychain":
        token = _keychain_secret("vault-canvas-token")
        if not token:
            sys.exit("ERROR: .token says 'keychain' but the Keychain has no item "
                     "'vault-canvas-token'. See Control/controls.md.")
    return token


def extract_list_lines(path):
    """Returns cleaned content lines from a markdown file: strips a leading
    YAML frontmatter block, single- and multi-line HTML comments, '#'
    comment lines, blank lines, and leading bullet markers ('-', '*').
    Shared by completed_courses.md and schedule.md so both follow the same
    editing rules.
    """
    if not os.path.isfile(path):
        return []
    with open(path, "r") as f:
        lines = f.readlines()
    i = 0
    if lines and lines[0].strip() == "---":
        i = 1
        while i < len(lines) and lines[i].strip() != "---":
            i += 1
        i += 1
    out = []
    in_comment = False
    for raw in lines[i:]:
        line = raw.strip()
        if not line:
            continue
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.startswith("<!--"):
            if "-->" not in line:
                in_comment = True
            continue
        if line.startswith("#"):
            continue
        cleaned = line.lstrip("-*").strip()
        if cleaned:
            out.append(cleaned)
    return out


def load_completed_courses():
    """Lowercase set of course codes/names to exclude (substring match)."""
    return {line.lower() for line in extract_list_lines(COMPLETED_PATH)}


def load_schedule_times():
    """Sorted list of (hour, minute) tuples parsed from schedule.md. Falls
    back to a default every-4-hours schedule if the file is missing or has
    nothing parseable in it, so a bad edit can't silently kill the sync."""
    times = []
    for line in extract_list_lines(SCHEDULE_PATH):
        token = line.split()[0]
        if ":" not in token:
            continue
        h_str, m_str = token.split(":", 1)
        try:
            h, m = int(h_str), int(m_str)
        except ValueError:
            continue
        if 0 <= h <= 23 and 0 <= m <= 59:
            times.append((h, m))
    return sorted(set(times)) if times else DEFAULT_SCHEDULE


def due_slot(schedule_times, state):
    """Returns a slot key like '2026-09-03T16:00' if now falls within
    CHECK_WINDOW_MINUTES after a scheduled time that hasn't been run yet
    today, else None."""
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    now_minutes = now.hour * 60 + now.minute
    last_slot = state.get("last_run_slot")
    for h, m in schedule_times:
        slot_minutes = h * 60 + m
        delta = (now_minutes - slot_minutes) % 1440
        if 0 <= delta < CHECK_WINDOW_MINUTES:
            slot_key = f"{today}T{h:02d}:{m:02d}"
            if slot_key != last_slot:
                return slot_key
    return None


# Transient-failure handling (added 2026-09-08). The laptop routinely fires a
# sync in the seconds around sleep/wake, before wifi has reconnected, and a
# single attempt turns that into a failed run. Retrying briefly makes those
# self-heal instead of being logged as failures and paging the watchdog.
TRANSIENT_ATTEMPTS = 3
TRANSIENT_BACKOFF = (5, 15)   # seconds before attempts 2 and 3


def api_get_all(path, params, token):
    """GET path with pagination via the Link header. Returns a combined list.

    Transient failures (DNS not up yet, connection refused, read timeouts, 5xx)
    are retried with a short backoff. Auth and other 4xx errors are NOT retried
    — those never fix themselves, so failing fast is better. Every failure path
    raises RuntimeError with a one-line message, so nothing reaches the log as a
    raw traceback (the watchdog reads that log to judge health).
    """
    query = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{BASE_URL}{path}" + (f"?{query}" if query else "")
    results = []
    while url:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        body = link_header = None
        last_error = None
        for attempt in range(TRANSIENT_ATTEMPTS):
            if attempt:
                time.sleep(TRANSIENT_BACKOFF[min(attempt - 1, len(TRANSIENT_BACKOFF) - 1)])
            try:
                with urllib.request.urlopen(req, timeout=30, context=_SSL_CONTEXT) as resp:
                    body = resp.read()
                    link_header = resp.headers.get("Link", "")
                last_error = None
                break
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")[:300]
                last_error = f"HTTP {e.code} calling {url}: {detail}"
                if e.code < 500:
                    break
            except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as e:
                # URLError covers DNS/refused; TimeoutError covers a read that
                # stalls after connecting — the common sleep/wake symptom.
                last_error = (f"Network error calling {url}: "
                              f"{type(e).__name__}: {e} "
                              f"(attempt {attempt + 1}/{TRANSIENT_ATTEMPTS})")
        if last_error:
            raise RuntimeError(last_error)
        data = json.loads(body)
        if isinstance(data, list):
            results.extend(data)
        else:
            results.append(data)
        url = None
        for part in link_header.split(","):
            part = part.strip()
            if part.endswith('rel="next"'):
                url = part[part.index("<") + 1:part.index(">")]
                break
    return results


def is_completed(course, excluded):
    name = (course.get("name") or "").lower()
    code = (course.get("course_code") or "").lower()
    return any(ex in name or ex in code for ex in excluded)


def fmt_dt(s):
    if not s:
        return "—"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except Exception:
        return s


def cell(value):
    """Text that is safe inside a markdown table cell: a "|" would shift every
    column after it."""
    return " ".join(str(value).replace("|", "/").split())


def last_good_rows(path):
    """{course code: table lines} from the assignments page as it stands, so a
    course that cannot be fetched keeps the rows of its last good sync."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return {}
    out, code = {}, None
    for line in lines:
        if line.startswith("## "):
            code = line[3:].split(" — ")[0].strip()
        elif code and line.startswith("|"):
            out.setdefault(code, []).append(line)
    return out


def load_state():
    if os.path.isfile(STATE_PATH):
        try:
            with open(STATE_PATH) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def main():
    forced = any(a in FORCE_FLAGS for a in sys.argv[1:])
    state = load_state()
    schedule_times = load_schedule_times()
    slot_key = due_slot(schedule_times, state)
    if slot_key is None:
        if not forced:
            return  # not a scheduled time yet — quiet no-op, no network call
        # --now / --force: sync immediately, tagged distinctly from a
        # regularly-scheduled slot so it never blocks a real slot from
        # running later and is easy to spot in .sync_state.json.
        slot_key = "manual-" + datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    token = load_token()
    excluded_rules = load_completed_courses()

    try:
        courses = api_get_all(
            "/courses", {"enrollment_state": "active", "include[]": "term", "per_page": "100"}, token
        )
    except RuntimeError as e:
        sys.exit(f"ERROR fetching courses: {e}")

    active_courses, excluded_courses = [], []
    for c in courses:
        (excluded_courses if is_completed(c, excluded_rules) else active_courses).append(c)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    # --- courses.md ---
    lines = [
        f"<!-- Auto-generated by canvas_sync.py. Last synced: {now}. Do not hand-edit; overwritten every sync. -->",
        "",
        "# Canvas Courses",
        "",
        "| Course ID | Code | Name | Term |",
        "|---|---|---|---|",
    ]
    for c in sorted(active_courses, key=lambda c: c.get("course_code") or ""):
        term = (c.get("term") or {}).get("name", "—")
        lines.append(f"| {c.get('id')} | {cell(c.get('course_code', '—'))} | {cell(c.get('name', '—'))} | {cell(term)} |")
    courses_md = "\n".join(lines) + "\n"

    # --- assignments.md ---
    a_lines = [
        f"<!-- Auto-generated by canvas_sync.py. Last synced: {now}. Do not hand-edit; overwritten every sync. -->",
        "",
        "# Canvas Assignments",
        "",
    ]
    assignments_state = {}
    previous, failed = last_good_rows(ASSIGNMENTS_OUT), []
    for c in sorted(active_courses, key=lambda c: c.get("course_code") or ""):
        cid = c.get("id")
        code = c.get("course_code") or f"course-{cid}"
        try:
            assignments = api_get_all(
                f"/courses/{cid}/assignments", {"include[]": "submission", "per_page": "100"}, token
            )
        except RuntimeError as e:
            # The watchdog looks for this ERROR line (monitors.md, content_error_pattern).
            failed.append(code)
            a_lines += [f"## {code} — {c.get('name', '')}", "", f"ERROR fetching assignments: {cell(e)}", ""]
            if previous.get(code):
                a_lines += ["Rows from the last good sync:", "", *previous[code], ""]
            assignments_state.update({k: v for k, v in (state.get("assignments") or {}).items()
                                      if v.get("course") == code})
            continue
        a_lines.append(f"## {code} — {c.get('name', '')}")
        a_lines.append("")
        a_lines.append("| Assignment | Due | Unlock | Lock | Points | Submitted |")
        a_lines.append("|---|---|---|---|---|---|")
        for a in sorted(assignments, key=lambda a: a.get("due_at") or "9999"):
            sub = a.get("submission") or {}
            submitted = "yes" if sub.get("workflow_state") in ("submitted", "graded") else "no"
            a_lines.append(
                f"| {cell(a.get('name', '—'))} | {fmt_dt(a.get('due_at'))} | {fmt_dt(a.get('unlock_at'))} | "
                f"{fmt_dt(a.get('lock_at'))} | {a.get('points_possible', '—')} | {submitted} |"
            )
            assignments_state[str(a.get("id"))] = {"name": a.get("name"), "due_at": a.get("due_at"), "course": code}
        a_lines.append("")
    assignments_md = "\n".join(a_lines) + "\n"

    # Atomic write: temp file then rename, so a partial failure never corrupts good data.
    for path, content in ((COURSES_OUT, courses_md), (ASSIGNMENTS_OUT, assignments_md)):
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write(content)
        os.replace(tmp, path)

    with open(STATE_PATH, "w") as f:
        json.dump(
            {"last_synced": now, "last_run_slot": slot_key, "assignments": assignments_state}, f, indent=2
        )

    print(
        f"OK ({slot_key}): synced {len(active_courses)} active course(s) "
        f"(excluded {len(excluded_courses)} course(s) via completed_courses.md)."
        + (f" Could not fetch: {', '.join(failed)}." if failed else "")
    )


if __name__ == "__main__":
    main()

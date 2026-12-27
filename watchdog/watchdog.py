#!/usr/bin/env python3
"""
Telegram watchdog for the vault vault's automated pipelines.

Phase 0: watches the Canvas sync and sends a Telegram message when it looks
broken. Sends one message per incident (not one per check), a recovery message
when things come good again, a weekly heartbeat, and advance warnings before a
credential expires.

Runs as a native launchd job on the user's Mac, NOT as a Claude scheduled task:
Claude's sandboxed environments are blocked from reaching external hosts, and a
Claude task would need the desktop app open — precisely what can't be assumed
when something is broken.

Stdlib only (plus certifi if present, for the python.org SSL cert issue).

Usage:
    watchdog.py              normal run (what launchd calls)
    watchdog.py --status     print resolved config + current state, send nothing
    watchdog.py --dry-run    run checks, print any messages instead of sending
    watchdog.py --test       send a test message to confirm delivery works
    watchdog.py --chatid     list chat IDs that have messaged the bot (setup aid)
"""

import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# --------------------------------------------------------------------------
# Paths. Resolved relative to this file so the vault can be moved/renamed
# without editing the script (the launchd plist still needs an absolute path).
# --------------------------------------------------------------------------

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

VAULT = _vault_root()
DATA_DIR = os.path.join(VAULT, "Sync", "Watchdog")

CONFIG_FILE = os.path.join(DATA_DIR, "monitors.md")
STATE_FILE = os.path.join(DATA_DIR, ".watchdog_state.json")
CREDS_FILE = os.path.join(DATA_DIR, ".telegram")

SCHEMA_VERSION = 1
TELEGRAM_TIMEOUT = 15

# Fallback config, used if monitors.md is missing or unparseable, so a bad edit
# can't silently disable monitoring (same defensive posture as canvas_sync.py).
DEFAULT_SETTINGS = {
    "check_interval_minutes": 15,
    "heartbeat_weekday": 6,          # 0 = Monday ... 6 = Sunday
    "heartbeat_hour": 9,             # local time
    "heartbeat_enabled": True,
}
DEFAULT_MONITORS = [{
    "name": "canvas_sync",
    "label": "Canvas sync",
    "state_file": "Sync/Canvas/.sync_state.json",
    "state_timestamp_field": "last_synced",
    "log_file": "Sync/Canvas/.sync.log",
    "stale_after_minutes": 60,
    "ok_line_prefix": "OK (",
    "error_grace_checks": 3,     # consecutive bad tails before it's an incident
    "count_pattern": r"synced\s+(\d+)\s+active course",
    "min_count": 1,
    # canvas_sync.py catches a per-course assignment fetch failure, writes the
    # error INTO assignments.md, and still exits successfully — so a partial
    # failure looks perfectly healthy from timestamps and logs alone. This is
    # the only signal that catches it.
    "content_error_file": "Sync/Canvas/assignments.md",
    "content_error_pattern": r"ERROR fetching assignments",
    "expiry_date": "2026-12-02",
    "expiry_label": "Canvas API token",
    "hint": "/usr/local/bin/python3 ~/Code/vault-tools/canvas_sync/canvas_sync.py --now",
}]

EXPIRY_WARN_DAYS = [14, 7, 3, 1, 0]

INT_KEYS = {"stale_after_minutes", "min_count", "check_interval_minutes",
            "heartbeat_weekday", "heartbeat_hour", "error_grace_checks"}
BOOL_KEYS = {"heartbeat_enabled"}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def log(msg):
    """Healthy runs print nothing, so the launchd log stays small. Only events
    and problems get a line."""
    print("%s %s" % (datetime.now().strftime("%Y-%m-%dT%H:%M"), msg), flush=True)


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except (IOError, OSError):
        return None


def write_json_atomic(path, data):
    """Temp file + rename, so an interrupted write can never leave a corrupt
    state file behind (same approach canvas_sync.py uses for its outputs)."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


def tail_lines(path, max_bytes=65536):
    """Last chunk of a file as a list of non-empty lines. Reads only the tail so
    this stays cheap as .sync.log grows (~288 lines/day at the 5-min cadence)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            blob = fh.read().decode("utf-8", errors="replace")
    except (IOError, OSError):
        return None
    return [ln.rstrip() for ln in blob.splitlines() if ln.strip()]


def now_utc():
    return datetime.now(timezone.utc)


def parse_iso(text):
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def parse_state_timestamp(raw):
    """canvas_sync.py writes last_synced as '2026-09-05 16:04 UTC'.

    Note the file mixes timezones: last_synced is UTC while last_run_slot is
    LOCAL time. Everything here is parsed as UTC explicitly — assuming local
    would produce a silent 8-hour error in the staleness maths.
    """
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    had_utc = text.upper().endswith("UTC")
    if had_utc:
        text = text[:-3].strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return parse_iso(raw)


def human_delta(minutes):
    minutes = int(round(minutes))
    if minutes < 60:
        return "%dm" % minutes
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return "%dh %dm" % (hours, mins) if mins else "%dh" % hours
    days, hours = divmod(hours, 24)
    return "%dd %dh" % (days, hours) if hours else "%dd" % days


# --------------------------------------------------------------------------
# Config parsing (monitors.md)
# --------------------------------------------------------------------------

def parse_config(text):
    """Parse the human-editable monitors.md.

    Format: '## <block name>' opens a block, 'key: value' lines fill it.
    Prose, blank lines and HTML comment blocks are ignored, so the file can
    carry explanatory text for a human reader without confusing the parser.
    (canvas_sync.py hit exactly this bug once — a multi-line HTML comment being
    read line-by-line as data — so comment state is tracked properly here.)
    """
    settings = dict(DEFAULT_SETTINGS)
    monitors = []
    if not text:
        return settings, list(DEFAULT_MONITORS)

    current = None
    in_comment = False
    for raw in text.splitlines():
        line = raw.strip()
        if in_comment:
            if "-->" in line:
                in_comment = False
                line = line.split("-->", 1)[1].strip()
            else:
                continue
        while "<!--" in line:
            before, rest = line.split("<!--", 1)
            if "-->" in rest:
                line = (before + " " + rest.split("-->", 1)[1]).strip()
            else:
                line = before.strip()
                in_comment = True
                break
        if not line or line.startswith("#") and not line.startswith("## "):
            continue

        if line.startswith("## "):
            name = line[3:].strip()
            if name.lower() == "settings":
                current = "settings"
            else:
                current = {"name": name, "label": name}
                monitors.append(current)
            continue

        if current is None or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lstrip("-* ").strip().lower()
        value = value.strip().strip("`")
        if not key:
            continue
        if key in INT_KEYS:
            try:
                value = int(value)
            except ValueError:
                continue
        elif key in BOOL_KEYS:
            value = value.lower() in ("true", "yes", "on", "1")
        if current == "settings":
            settings[key] = value
        else:
            current[key] = value

    if not monitors:
        monitors = list(DEFAULT_MONITORS)
    # Fill anything the config didn't specify from the built-in defaults.
    for mon in monitors:
        for fallback in DEFAULT_MONITORS:
            if fallback["name"] == mon.get("name"):
                for key, val in fallback.items():
                    mon.setdefault(key, val)
    return settings, monitors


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


def load_credentials():
    """Returns (bot_token, chat_id, thread_id).

    thread_id is optional and only used for forum-style supergroups, where it
    selects which topic the message lands in. Leave it blank for a direct chat
    or a group without topics.
    """
    text = read_text(CREDS_FILE)
    if text is None:
        return None, None, None
    token = chat_id = thread_id = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        sep = "=" if "=" in line else (":" if ":" in line else None)
        if not sep:
            continue
        key, value = line.split(sep, 1)
        key, value = key.strip().lower(), value.strip().strip("'\"")
        if key in ("bot_token", "token"):
            token = value
        elif key in ("chat_id", "chatid"):
            chat_id = value
        elif key in ("thread_id", "message_thread_id", "topic_id"):
            thread_id = value
    if token == "keychain":
        token = _keychain_secret("vault-telegram-bot-token")
    return token or None, chat_id or None, thread_id or None


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

def ssl_context():
    """python.org's macOS Python doesn't use the system keychain, so verification
    fails without certifi — the same issue that broke canvas_sync.py's first run.
    Degrade to the default context rather than crashing if certifi is absent."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def telegram_api(token, method, params):
    url = "https://api.telegram.org/bot%s/%s" % (token, method)
    data = urllib.parse.urlencode(params).encode("utf-8") if params else None
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=TELEGRAM_TIMEOUT,
                                context=ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_message(token, chat_id, text, thread_id=None):
    """Returns True only on confirmed delivery. A False here means the caller
    must NOT mark the incident as alerted — it retries on the next run, so an
    alert delayed by an outage still arrives once the network returns."""
    if not token or not chat_id:
        log("ERROR: missing bot_token or chat_id in .telegram — cannot send")
        return False
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    if thread_id:
        # Forum supergroups only: selects which topic the message lands in.
        params["message_thread_id"] = thread_id
    try:
        result = telegram_api(token, "sendMessage", params)
        if result.get("ok"):
            return True
        log("ERROR: Telegram rejected the message: %s" % result.get("description"))
    except Exception as exc:
        log("ERROR: Telegram send failed (%s: %s) — will retry next run"
            % (type(exc).__name__, exc))
    return False


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------

def resolve(path):
    return path if os.path.isabs(path) else os.path.join(VAULT, path)


def check_monitor(mon, mstate, now, interval_minutes):
    """Return (ok, reason, facts).

    'ok' False means something is wrong right now. 'facts' carries the details
    worth putting in a message or heartbeat.
    """
    facts = {}
    state_path = resolve(mon.get("state_file", ""))
    raw_state = read_text(state_path)
    if raw_state is None:
        return False, "state file missing (%s)" % mon.get("state_file"), facts

    try:
        data = json.loads(raw_state)
    except ValueError:
        return False, "state file is not valid JSON", facts

    field = mon.get("state_timestamp_field", "last_synced")
    last_sync_raw = data.get(field)
    last_sync = parse_state_timestamp(last_sync_raw)
    if last_sync is None:
        return False, "could not read '%s' from state file" % field, facts

    facts["last_sync_raw"] = last_sync_raw
    age_minutes = (now - last_sync).total_seconds() / 60.0
    facts["age_minutes"] = age_minutes

    # --- Sleep-aware staleness -------------------------------------------
    # The Mac sleeps unpredictably and launchd StartInterval jobs don't fire
    # while asleep, so wall-clock age alone would false-alarm every morning.
    # Instead, accumulate time we can PROVE the machine was awake: on each run,
    # credit the gap since our own previous run, capped at one interval so a
    # long sleep contributes only the single interval we actually witnessed.
    prev_run = parse_iso(mstate.get("last_run_seen"))
    if last_sync_raw != mstate.get("last_seen_sync_ts"):
        awake = 0.0                       # sync advanced: reset the clock
    else:
        awake = float(mstate.get("awake_minutes", 0.0))
        if prev_run is not None:
            gap = (now - prev_run).total_seconds() / 60.0
            awake += min(max(gap, 0.0), float(interval_minutes))
    mstate["awake_minutes"] = awake
    mstate["last_seen_sync_ts"] = last_sync_raw
    facts["awake_minutes"] = awake

    # --- Log signals ------------------------------------------------------
    ok_prefix = mon.get("ok_line_prefix", "OK (")
    lines = tail_lines(resolve(mon.get("log_file", ""))) if mon.get("log_file") else None
    last_ok_line = None
    if lines:
        facts["last_log_line"] = lines[-1]
        for line in reversed(lines):
            if line.startswith(ok_prefix):
                last_ok_line = line
                break
        # Only the FINAL line decides current health: an old error that has
        # since been followed by a successful run is history, not an incident.
        #
        # But a SINGLE bad tail is not an incident either. The laptop fires syncs
        # in the seconds around sleep/wake, before wifi is back, and those fail
        # and then self-heal on the next 5-minute cycle. Alerting on the first
        # one produced two false alert/recovery pairs in this thing's first two
        # hours of life (2026-09-08). So the failure has to persist across
        # several consecutive checks before it counts.
        if not lines[-1].startswith(ok_prefix):
            streak = int(mstate.get("error_streak", 0)) + 1
            mstate["error_streak"] = streak
            facts["error_streak"] = streak
            grace = int(mon.get("error_grace_checks", 3))
            if streak >= grace:
                return (False,
                        "the last %d checks all found a failed run in the log "
                        "(latest: %s)" % (streak, lines[-1][:160]),
                        facts)
            # Under the grace threshold: fall through to the remaining checks,
            # so a run that is ALSO stale still alerts on its own merits.
        else:
            mstate["error_streak"] = 0

    stale_after = int(mon.get("stale_after_minutes", 60))
    if awake >= stale_after:
        return (False,
                "no successful run in %s of awake time" % human_delta(awake),
                facts)

    # --- Content sanity: a "successful" run that returned nothing ----------
    # Catches the December semester rollover, where Canvas legitimately returns
    # zero active courses and the sync reports success over empty data.
    pattern = mon.get("count_pattern")
    if pattern and last_ok_line:
        match = re.search(pattern, last_ok_line)
        if match:
            count = int(match.group(1))
            facts["count"] = count
            if count < int(mon.get("min_count", 1)):
                return False, "last run synced %d items (expected at least %s)" % (
                    count, mon.get("min_count", 1)), facts

    # --- Content sanity: partial failure written into the output ----------
    err_file = mon.get("content_error_file")
    err_pattern = mon.get("content_error_pattern")
    if err_file and err_pattern:
        blob = read_text(resolve(err_file))
        if blob:
            match = re.search(err_pattern, blob)
            if match:
                return (False,
                        "%s contains an error marker: '%s'"
                        % (os.path.basename(err_file), match.group(0)[:120]),
                        facts)

    return True, "", facts


def check_expiry(mon, mstate, today):
    """Advance warning before a credential expires. Fires once per threshold in
    EXPIRY_WARN_DAYS rather than nagging daily. A new expiry_date (a renewed
    credential) starts the thresholds again."""
    raw = mon.get("expiry_date")
    if not raw:
        return None
    try:
        expiry = datetime.strptime(str(raw).strip(), "%Y-%m-%d").date()
    except ValueError:
        return None
    days_left = (expiry - today).days
    if mstate.get("expiry_warned_for") != expiry.isoformat():
        mstate["expiry_warned_for"] = expiry.isoformat()
        mstate["expiry_warned"] = []
    warned = set(mstate.get("expiry_warned", []))
    for threshold in sorted(EXPIRY_WARN_DAYS, reverse=True):
        if days_left <= threshold and threshold not in warned:
            warned.add(threshold)
            mstate["expiry_warned"] = sorted(warned, reverse=True)
            label = mon.get("expiry_label", "credential")
            if days_left < 0:
                return "[EXPIRED] %s expired %d day(s) ago (%s). The sync will " \
                       "keep failing until it is replaced." % (label, -days_left, raw)
            if days_left == 0:
                return "[EXPIRY] %s expires TODAY (%s)." % (label, raw)
            return "[EXPIRY] %s expires in %d day(s), on %s." % (label, days_left, raw)
    return None


# --------------------------------------------------------------------------
# Message composition
# --------------------------------------------------------------------------

def alert_text(mon, reason, facts):
    parts = ["[ALERT] %s" % mon.get("label", mon.get("name")), "", reason]
    if facts.get("last_sync_raw"):
        parts.append("Last success: %s (%s ago)"
                     % (facts["last_sync_raw"], human_delta(facts.get("age_minutes", 0))))
    if facts.get("last_log_line"):
        parts.append("Last log line: %s" % facts["last_log_line"][:300])
    if mon.get("hint"):
        parts += ["", "Try: %s" % mon["hint"]]
    return "\n".join(parts)


def recovery_text(mon, facts):
    parts = ["[RECOVERED] %s is healthy again" % mon.get("label", mon.get("name"))]
    if facts.get("last_sync_raw"):
        parts.append("Last success: %s" % facts["last_sync_raw"])
    if facts.get("count") is not None:
        parts.append("Items synced: %s" % facts["count"])
    return "\n".join(parts)


def heartbeat_text(rows):
    parts = ["[HEARTBEAT] Weekly check — everything below is being watched.", ""]
    for label, ok, facts in rows:
        status = "OK" if ok else "PROBLEM"
        line = "%s: %s" % (label, status)
        if facts.get("last_sync_raw"):
            line += " (last success %s" % facts["last_sync_raw"]
            if facts.get("count") is not None:
                line += ", %s items" % facts["count"]
            line += ")"
        parts.append(line)
    return "\n".join(parts)


def heartbeat_due(settings, state, now):
    if not settings.get("heartbeat_enabled", True):
        return False
    last = parse_iso(state.get("last_heartbeat"))
    if last is None:
        return True
    elapsed_days = (now - last).total_seconds() / 86400.0
    if elapsed_days < 7:
        return False
    local = datetime.now()
    # Prefer the configured day/hour, but never let an asleep machine starve the
    # heartbeat indefinitely — after 8 days, send at the next opportunity.
    if elapsed_days >= 8:
        return True
    return local.hour >= int(settings.get("heartbeat_hour", 9))


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def load_state():
    raw = read_text(STATE_FILE)
    if raw:
        try:
            state = json.loads(raw)
            state.setdefault("monitors", {})
            return state
        except ValueError:
            log("WARNING: state file corrupt, starting fresh")
    return {"schema_version": SCHEMA_VERSION, "monitors": {}}


def main():
    args = set(sys.argv[1:])
    dry_run = "--dry-run" in args
    settings, monitors = parse_config(read_text(CONFIG_FILE))
    token, chat_id, thread_id = load_credentials()
    state = load_state()
    now = now_utc()
    interval = int(settings.get("check_interval_minutes", 15))

    if "--chatid" in args:
        if not token:
            print("No bot_token found in %s" % CREDS_FILE)
            return 1
        try:
            result = telegram_api(token, "getUpdates", {})
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("description", "")
            except Exception:
                pass
            print("getUpdates failed: HTTP %s %s" % (exc.code, detail))
            if exc.code == 409:
                # Happens when the token belongs to a bot that already has a
                # webhook set, or that another program is long-polling.
                print("\nThis bot already has a webhook set, or another program is "
                      "polling it.\nNothing is broken — this method just can't be used "
                      "on a busy bot.\n\nEasiest alternative: message @userinfobot on "
                      "Telegram. It replies with\nyour numeric user ID, which is exactly "
                      "the chat_id you need here.")
            return 1
        except Exception as exc:
            print("getUpdates failed: %s" % exc)
            return 1
        seen = {}
        for update in result.get("result", []):
            msg = (update.get("message") or update.get("channel_post")
                   or update.get("edited_message") or {})
            chat = msg.get("chat", {})
            if not chat.get("id"):
                continue
            # In a forum supergroup this is the topic the message sits in.
            thread = msg.get("message_thread_id")
            topic = ((msg.get("reply_to_message") or {})
                     .get("forum_topic_created") or {}).get("name")
            who = chat.get("title") or chat.get("username") or chat.get("first_name") or "?"
            seen[(chat["id"], thread)] = (chat.get("type", "?"), who, topic)
        if not seen:
            print("No chats found.\n"
                  "Send the bot a message first. In a GROUP, a plain message is not "
                  "enough —\nbots only see messages addressed to them unless privacy "
                  "mode is off, so\nsend '@<botname> hi' or '/start@<botname>' inside "
                  "the topic you want.")
            return 0
        for (cid, thread), (ctype, who, topic) in seen.items():
            line = "chat_id=%s" % cid
            if thread:
                line += "  thread_id=%s" % thread
            line += "   (%s: %s" % (ctype, who)
            line += ", topic: %s)" % topic if topic else ")"
            print(line)
        print("\nPut chat_id (and thread_id, if you want a specific topic) in .telegram")
        return 0

    if "--test" in args:
        ok = send_message(token, chat_id,
                          "[TEST] Watchdog is configured correctly. "
                          "This is the only message you should see from this test.",
                          thread_id)
        print("Test message sent." if ok else "Test message FAILED — see above.")
        return 0 if ok else 1

    rows = []
    pending = []          # (kind, monitor_name, text) queued for delivery
    for mon in monitors:
        name = mon.get("name")
        mstate = state["monitors"].setdefault(name, {})
        ok, reason, facts = check_monitor(mon, mstate, now, interval)
        rows.append((mon.get("label", name), ok, facts))
        was = mstate.get("status", "ok")
        mstate.setdefault("status", "ok")

        if not ok and was != "alerting":
            pending.append(("alert", name, alert_text(mon, reason, facts)))
        elif ok and was == "alerting":
            pending.append(("recovery", name, recovery_text(mon, facts)))

        expiry_msg = check_expiry(mon, mstate, datetime.now().date())
        if expiry_msg:
            pending.append(("expiry", name, expiry_msg))

        mstate["last_check"] = now.isoformat()
        mstate["reason"] = reason
        mstate["pending_status"] = "alerting" if not ok else "ok"

    if heartbeat_due(settings, state, now):
        pending.append(("heartbeat", None, heartbeat_text(rows)))

    if "--status" in args:
        print("Vault:      %s" % VAULT)
        print("Config:     %s" % CONFIG_FILE)
        if token and chat_id:
            dest = "chat %s" % chat_id
            if thread_id:
                dest += ", topic %s" % thread_id
            print("Credentials: found (sending to %s)" % dest)
        else:
            print("Credentials: MISSING (see .telegram)")
        print("Monitors:   %d" % len(monitors))
        for label, ok, facts in rows:
            print("  %-18s %-7s last_success=%s (%s ago)  awake=%s  count=%s  errors=%s"
                  % (label, "OK" if ok else "PROBLEM",
                     facts.get("last_sync_raw"),
                     human_delta(facts.get("age_minutes", 0)),
                     human_delta(facts.get("awake_minutes", 0)),
                     facts.get("count"),
                     facts.get("error_streak", 0)))
        print("Would send: %d message(s)" % len(pending))
        for kind, _, text in pending:
            print("--- %s ---\n%s" % (kind, text))
        return 0

    for kind, name, text in pending:
        if dry_run:
            print("--- would send (%s) ---\n%s\n" % (kind, text))
            delivered = True
        else:
            delivered = send_message(token, chat_id, text, thread_id)
        if not delivered:
            continue                     # leave status unchanged so it retries
        if kind == "alert":
            state["monitors"][name]["status"] = "alerting"
            state["monitors"][name]["alerted_at"] = now.isoformat()
            log("ALERT sent for %s" % name)
        elif kind == "recovery":
            state["monitors"][name]["status"] = "ok"
            state["monitors"][name]["recovered_at"] = now.isoformat()
            log("RECOVERY sent for %s" % name)
        elif kind == "heartbeat":
            state["last_heartbeat"] = now.isoformat()
        elif kind == "expiry":
            log("EXPIRY warning sent for %s" % name)

    # last_run_seen is what makes the sleep-awareness above work, and it is also
    # how the daily master brief detects that the watchdog itself has stopped.
    for name, mstate in state["monitors"].items():
        mstate["last_run_seen"] = now.isoformat()
        mstate.pop("pending_status", None)
    state["last_run"] = now.isoformat()
    state["schema_version"] = SCHEMA_VERSION
    if not dry_run:
        write_json_atomic(STATE_FILE, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())

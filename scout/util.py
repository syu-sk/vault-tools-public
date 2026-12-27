"""
Shared helpers for the Opportunity Scout, mirroring canvas_sync.py's
patterns wholesale (config parsing, atomic writes, retry-with-backoff, SSL
context) per the proposal's §8.6 instruction: reuse, don't reinvent.
"""
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    import certifi

    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CONTEXT = None

TRANSIENT_ATTEMPTS = 3
TRANSIENT_BACKOFF = (5, 15)  # seconds before attempts 2 and 3

SGT = timezone(timedelta(hours=8))


def extract_list_lines(path):
    """Cleaned content lines from a markdown config file: strips a leading
    YAML frontmatter block, single- and multi-line HTML comments, and blank
    lines. Verbatim port of canvas_sync.py's helper of the same name, minus
    its unconditional bullet-stripping (split out into parse_bullets below,
    since this version is also used to feed pipe-table parsing, where a
    leading '-' inside a cell must NOT be stripped).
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
        if line.startswith("#") and not line.startswith("##"):
            # a bare '#' is a comment line in canvas_sync's convention;
            # '##' headings are meaningful section markers for our configs
            continue
        out.append(line)
    return out


def parse_sections(path):
    """Splits a config file's cleaned lines into {section_name: [lines]} on
    '## heading' boundaries (section_name lowercased). Lines before the
    first heading are dropped. Returns {} if the file is missing or has no
    headings at all — callers must supply sensible defaults rather than
    assume a section is present."""
    sections = {}
    current = None
    for line in extract_list_lines(path):
        if line.startswith("## "):
            current = line[3:].strip().lower()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return sections


def parse_bullets(lines):
    """'- item' / '* item' -> 'item'; leaves other lines untouched (so a
    stray key:value line in the wrong section doesn't just vanish)."""
    out = []
    for line in lines:
        cleaned = line.lstrip("-*").strip()
        if cleaned:
            out.append(cleaned)
    return out


def parse_kv(lines):
    """'key: value' lines -> {key: value} (key lowercased). Non-matching
    lines are ignored."""
    out = {}
    for line in lines:
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def parse_table(lines):
    """Markdown pipe-table rows -> list of cell-lists (including the header
    row itself — callers check it). Skips separator rows ('| --- | --- |')
    and anything that isn't a '|'-led line."""
    rows = []
    for line in lines:
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if all(re.fullmatch(r"-+", c) for c in cells):
            continue  # header/body separator row
        rows.append(cells)
    return rows


def parse_cadence(text):
    """'3h' / '45m' / '1d' -> seconds. Anything unparseable falls back to
    1 hour, so a malformed Cadence cell degrades to 'check every run'
    rather than crashing the whole config load."""
    m = re.fullmatch(r"(\d+)\s*([hmd])", (text or "").strip().lower())
    if not m:
        return 3600
    n, unit = int(m.group(1)), m.group(2)
    return n * {"h": 3600, "m": 60, "d": 86400}[unit]


def atomic_write(path, content):
    """temp file then os.replace — a failed write never corrupts existing
    good data. Mirrors canvas_sync.py."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(content)
    os.replace(tmp, path)


def append_jsonl(path, records):
    """Append-only history write (proposal §4.1/§11.10: the sieve marks,
    never deletes — everything ever seen stays here). Internal-only fields
    (leading underscore, e.g. sieve's _prescore) are stripped before
    persisting."""
    with open(path, "a") as f:
        for rec in records:
            clean = {k: v for k, v in rec.items() if not k.startswith("_")}
            f.write(json.dumps(clean) + "\n")


def append_lines(path, lines):
    """Append-only plain-text log write (proposal §4.6 Phase 1: '.scout.log
    one line per source per run'). Each entry in lines is written as its own
    line, no timestamp/formatting added here — callers pass fully-formed
    lines so this stays a dumb, never-fails append, same spirit as
    append_jsonl above."""
    with open(path, "a") as f:
        for line in lines:
            f.write(line + "\n")


def load_json(path, default=None):
    if os.path.isfile(path):
        try:
            with open(path) as f:
                return json.load(f)
        except Exception:
            pass
    return {} if default is None else default


def http_get(url, headers=None, timeout=30):
    """GET with the same transient-retry ladder as canvas_sync.py's
    api_get_all: 3 attempts, 5s/15s backoff, retry on URLError/TimeoutError/
    SSLError/OSError/HTTP 5xx, never retry 4xx. Raises RuntimeError with a
    one-line message on final failure — never a raw traceback, so a broken
    source degrades to a logged per-source error instead of killing the
    whole run (scout.py catches this per source)."""
    return _http_request(url, method="GET", data=None, headers=headers, timeout=timeout)


def http_post(url, data, headers=None, timeout=30):
    """POST with the identical retry ladder as http_get above — added for
    llm.py's provider calls (Gemini/Anthropic are both POST JSON APIs).
    data: raw bytes (already-encoded JSON body)."""
    return _http_request(url, method="POST", data=data, headers=headers, timeout=timeout)


def safe_url(url):
    """The address without its query string or Telegram bot token, for error text:
    both can hold a secret, and error text ends up in logs."""
    return re.sub(r"/bot[^/]+/", "/bot***/", url.split("?", 1)[0])


def _http_request(url, method, data, headers, timeout):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    last_error = None
    for attempt in range(TRANSIENT_ATTEMPTS):
        if attempt:
            time.sleep(TRANSIENT_BACKOFF[min(attempt - 1, len(TRANSIENT_BACKOFF) - 1)])
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            last_error = f"HTTP {e.code} calling {safe_url(url)}: {detail}"
            if e.code < 500:
                break
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as e:
            last_error = (
                f"Network error calling {safe_url(url)}: {type(e).__name__}: {e} "
                f"(attempt {attempt + 1}/{TRANSIENT_ATTEMPTS})"
            )
    raise RuntimeError(last_error)


def validate_deadline(value, now=None):
    """Returns a clean 'YYYY-MM-DD' string safe to use as a record's
    deadline, or None meaning unknown/unparseable/already past — never a
    guessed date. Shared (2026-09-14) by llm.py (validating what an LLM
    *claims* a posting's deadline is, per proposal §4.3) and
    fetchers/json_api.py (validating a source's own structured field, e.g.
    MyCareersFuture's `expiresAt`) — same rule regardless of where the
    claimed date came from: it only counts if it parses and is still in
    the future. A trailing 'Z' (common in JSON API timestamps, e.g. the
    'Zulu'/UTC suffix) is normalized to '+00:00' first — Python's
    datetime.fromisoformat() only accepts 'Z' directly from 3.11 onward,
    and this vault's deployment runs 3.10."""
    if not value or value == "unknown":
        return None
    text = value[:-1] + "+00:00" if isinstance(value, str) and value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SGT)
    now = now or datetime.now(SGT)
    if parsed < now:
        return None
    return parsed.date().isoformat()

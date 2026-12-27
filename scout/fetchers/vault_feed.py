"""
L0 fetcher — vault_feed (proposal 2026-11-16-scout-v2 §4.10 Phase 6).

Reads a JSON-lines feed file in the vault that another tool writes. Today
that is Sync/Opportunities/feeds/campus.jsonl, written by
vault-tools/intake/intake_cli.py route-opportunities: one JSON object per
line, {"key","title","text","url","received","from"}, where `key` is a
stable id from the email side. sources.md row: Type vault_feed, Target the
feed path (relative to the vault, or absolute).

Each line is read once: the keys already returned are kept in a small
cursor file beside the feed (`.<feed name>.cursor.json`, e.g.
feeds/.campus.jsonl.cursor.json), so a line is never fetched twice. The
scout writes the cursor only after it has saved the records. A
malformed line, a line without a key or without a title is skipped (and
not remembered, so a corrected line is read later). A missing feed file
returns nothing.

Feed text is untrusted data (it was taken from email), exactly like every
other fetcher's output: nothing here interprets it.
"""
import json
import os
from datetime import datetime, timedelta, timezone

SGT = timezone(timedelta(hours=8))

FULL_TEXT_CAP = 20000


def _cursor_path(feed_path):
    d, name = os.path.split(feed_path)
    return os.path.join(d, f".{name}.cursor.json")


def _load_cursor(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return set(data.get("keys") or []) if isinstance(data, dict) else set()
    except (OSError, ValueError):
        return set()


def _posted_at(received):
    """The feed line's own time in Singapore time, or None when missing or odd."""
    try:
        when = datetime.fromisoformat(received)
        return when.astimezone(SGT).isoformat(timespec="seconds") if when.tzinfo else None
    except (TypeError, ValueError):
        return None


def _save_cursor(path, keys):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"keys": sorted(keys)}, f, ensure_ascii=False, indent=0)
    os.replace(tmp, path)


def fetch(source_id, target, vault_root=None, defer=None):
    """target: the feed path from sources.md. Returns raw items:
    {source_id, raw_title, raw_text, full_text, url, company, location,
    fetched_at}, one per feed line not returned before.
    defer: a list. When given, the lines are not marked read here; a function that marks them is added to it,
    for the caller to call once the records are saved."""
    path = target if os.path.isabs(target) else os.path.join(vault_root or "", target)
    if not os.path.isfile(path):
        return []
    cursor = _cursor_path(path)
    seen = _load_cursor(cursor)
    items, new_keys = [], set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            key, title = obj.get("key"), obj.get("title")
            if not isinstance(key, str) or not key or not isinstance(title, str) or not title.strip():
                continue
            if key in seen or key in new_keys:
                continue
            text = obj.get("text") if isinstance(obj.get("text"), str) else ""
            url = obj.get("url") if isinstance(obj.get("url"), str) and obj.get("url") else None
            items.append({
                "source_id": source_id,
                "raw_title": title.strip(),
                "raw_text": text[:1200],
                "full_text": text[:FULL_TEXT_CAP],
                "url": url,
                "company": None,
                "location": None,
                "fetched_at": None,
                "posted_at": _posted_at(obj.get("received")),
            })
            new_keys.add(key)
    if new_keys:
        if defer is None:
            _save_cursor(cursor, seen | new_keys)
        else:
            defer.append(lambda: _save_cursor(cursor, seen | new_keys))
    return items

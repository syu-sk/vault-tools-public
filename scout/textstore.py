"""
Full posting text store (scout v2, proposal 2026-11-16-scout-v2 §4.3).

texts.jsonl holds one line per change of a posting's full text:
{"id", "sha", "text", "ts"}. The latest line per id wins. A line is
appended only when the text's SHA-256 differs from the stored one, so a
posting re-seen every run with the same text costs nothing.

PATH is None until scout.py calls configure(); while it is None, put()
does nothing and get() returns "". That keeps unit tests that call
normalize.normalize() directly from ever touching the real vault.
"""
import hashlib
import json
import os

import sanitize
from datetime import datetime, timedelta, timezone

SGT = timezone(timedelta(hours=8))

TEXT_CAP = 20000
COMPACT_THRESHOLD_BYTES = 30 * 1024 * 1024

PATH = None
_cache = {}  # path -> {id: (sha, text, ts)}


def configure(path):
    """Set the store's file and drop any cached index (a new run, or a
    test pointing at a fresh temp directory)."""
    global PATH
    PATH = path
    _cache.clear()


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _index(path):
    if path in _cache:
        return _cache[path]
    idx = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    idx[row["id"]] = (row["sha"], row["text"], row.get("ts"))
                except Exception:
                    continue
    _cache[path] = idx
    return idx


def put(record_id, text, path=None):
    """Store text for record_id if it differs from what is stored.
    Returns True when a line was appended."""
    path = path or PATH
    if not path or not record_id:
        return False
    text = sanitize.clean_text((text or "")[:TEXT_CAP])
    idx = _index(path)
    sha = _sha(text)
    current = idx.get(record_id)
    if current and current[0] == sha:
        return False
    row = {"id": record_id, "sha": sha, "text": text,
           "ts": datetime.now(SGT).isoformat(timespec="seconds")}
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        return False  # best-effort: a failed text write never stops a run
    idx[record_id] = (sha, text, row["ts"])
    return True


def get(record_id, path=None):
    """Latest stored text for record_id, or ""."""
    path = path or PATH
    if not path:
        return ""
    entry = _index(path).get(record_id)
    return entry[1] if entry else ""


def load_all(path=None):
    """{id: latest text}."""
    path = path or PATH
    if not path:
        return {}
    return {k: v[1] for k, v in _index(path).items()}


def compact_if_large(live_ids, path=None, threshold=None):
    """When the file exceeds the threshold (30 MB), rewrite it keeping the
    latest line per id that is still in live_ids (the ids present in
    candidates.jsonl). Returns the number of ids kept, or None when
    nothing was done. Any error leaves the original file untouched."""
    path = path or PATH
    threshold = COMPACT_THRESHOLD_BYTES if threshold is None else threshold
    try:
        if not path or not os.path.isfile(path) or os.path.getsize(path) <= threshold:
            return None
        _cache.pop(path, None)
        idx = _index(path)
        live = set(live_ids)
        kept = {k: v for k, v in idx.items() if k in live}
        tmp = path + ".compact.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for rid, (sha, text, ts) in kept.items():
                f.write(json.dumps({"id": rid, "sha": sha, "text": text, "ts": ts}, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        _cache[path] = kept
        return len(kept)
    except Exception:
        return None

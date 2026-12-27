"""
URL sanitizer (proposal 2026-11-16-scout-v2, §11 Phase 4 review, "Scope widened").

LinkedIn alert links carry a one-time sign-in token (otpToken) and other
tracking parameters. The token is treated as a secret everywhere:

- a LinkedIn job link becomes https://www.linkedin.com/jobs/view/<id>/
- any other URL on a linkedin.com host loses its whole query string
- any other URL loses the query parameters whose name contains token,
  otp, sig or auth (case-insensitive)

Nothing else in a text changes. Applied at intake (normalize.normalize and
textstore.put) and by the one-time cleanup (scout_cli.py sanitize-links).
"""
import hashlib
import json
import os
import re
from urllib.parse import urlsplit, urlunsplit

URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}|\\^`]+", re.IGNORECASE)
LINKEDIN_JOB_RE = re.compile(r"^/(?:comm/)?jobs/view/(\d+)(?:/|$)")
SECRET_PARAM_RE = re.compile(r"token|otp|sig|auth", re.IGNORECASE)


def _is_linkedin(host):
    host = (host or "").lower().split(":")[0]
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def clean_url(url):
    """One URL, cleaned. A string that does not parse is returned as is."""
    if not url or "?" not in url and "/jobs/view/" not in url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if _is_linkedin(parts.netloc):
        m = LINKEDIN_JOB_RE.match(parts.path)
        if m:
            return f"https://www.linkedin.com/jobs/view/{m.group(1)}/"
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", parts.fragment))
    if not parts.query:
        return url
    kept = [p for p in parts.query.split("&")
            if p and not SECRET_PARAM_RE.search(p.split("=", 1)[0])]
    query = "&".join(kept)
    if query == parts.query:
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def clean_text(text):
    """Every URL in text cleaned; everything else unchanged."""
    if not isinstance(text, str) or "://" not in text:
        return text
    return URL_RE.sub(lambda m: clean_url(m.group(0)), text)


def clean_obj(obj):
    """Every string inside a JSON value cleaned (only URLs change)."""
    if isinstance(obj, str):
        return clean_text(obj)
    if isinstance(obj, list):
        return [clean_obj(v) for v in obj]
    if isinstance(obj, dict):
        return {k: clean_obj(v) for k, v in obj.items()}
    return obj


def clean_item(raw):
    """A fetched raw item, cleaned before anything is stored: url,
    raw_text, full_text and every other string field."""
    return clean_obj(raw)


# --- one-time cleanup -------------------------------------------------------

def _atomic_write(path, text):
    tmp = path + ".sanitize.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def rewrite_jsonl(path, texts_store=False):
    """Rewrite a .jsonl file with every line cleaned. Same lines, same
    order; a line that does not parse is cleaned as plain text. With
    texts_store, a line's "sha" is recomputed from its cleaned "text" so
    the store keeps matching what intake now writes. Returns the number of
    lines changed."""
    if not os.path.isfile(path):
        return 0
    out = []
    changed = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            body = line.rstrip("\n")
            new = body
            if body.strip():
                try:
                    row = json.loads(body)
                except ValueError:
                    new = clean_text(body)
                else:
                    cleaned = clean_obj(row)
                    if cleaned != row:
                        if texts_store and isinstance(cleaned, dict) and isinstance(cleaned.get("text"), str):
                            cleaned["sha"] = hashlib.sha256(cleaned["text"].encode("utf-8")).hexdigest()
                        new = json.dumps(cleaned, ensure_ascii=False)
            if new != body:
                changed += 1
            out.append(new + ("\n" if line.endswith("\n") else ""))
    if changed:
        _atomic_write(path, "".join(out))
    return changed


def rewrite_text_file(path):
    """Rewrite a markdown/text file in place with every URL cleaned. No
    line is added, removed or reordered. Returns the number of lines
    changed."""
    if not os.path.isfile(path):
        return 0
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    new = [clean_text(l) for l in lines]
    changed = sum(1 for a, b in zip(lines, new) if a != b)
    if changed:
        _atomic_write(path, "\n".join(new))
    return changed


def count_in_tree(roots, needle="otpToken"):
    """{path: occurrences} for every file under roots containing needle."""
    found = {}
    for root in roots:
        for dirpath, _, files in os.walk(root):
            for name in files:
                p = os.path.join(dirpath, name)
                try:
                    with open(p, "rb") as f:
                        n = f.read().count(needle.encode())
                except OSError:
                    continue
                if n:
                    found[p] = n
    return found

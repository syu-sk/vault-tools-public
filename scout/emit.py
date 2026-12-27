"""
L4 (vault-write half) — patches Opportunities.md (and, from Phase 2/3
onward, Watchlist.md / Needs Review.md — same function, different path).
Read-fresh-patch-write by id; a machine-owned file is never
blind-overwritten, and the user's hand-set Status values are respected —
'dismissed' in particular must never be re-surfaced (proposal §4.5).

Row identity: the visible table has no id column (matching the exact
column set the proposal specifies in §4.5), so each row's id is carried in
a hidden HTML comment appended to the Link cell (<!--id:...-->) — invisible
in Obsidian's rendered preview, present in the raw markdown a patch reads
back. This is an implementation choice the proposal didn't spell out
(it says 'patch rows by id' without saying how) — flagged in the
implementation log.
"""
import os
import re

from util import atomic_write

COLUMNS = ["Score", "Role", "Company", "Type", "Salary", "Deadline", "Eligibility", "Why", "Link", "Status", "First seen"]
_ID_RE = re.compile(r"<!--id:([0-9a-f]{16})-->")


def _sanitize_cell(value):
    """A markdown table row must be exactly one physical line with no
    unescaped '|' inside a cell -- found 2026-09-14 from the user's first real
    run: Gmail job-alert subjects routinely contain literal '|' as a visual
    separator ("Production Operator | Fast Hire | No Experience OK"), and
    imap_gmail.py's _decode() doesn't strip the embedded newlines RFC 2822
    header-folding can leave in a decoded Subject. Left unescaped, a '|'
    silently multiplies the row's apparent column count (parse_table()
    then rejects the whole row as malformed on the *next* run, since it
    no longer matches len(COLUMNS) -- the row becomes permanently
    unpatchable by id, a duplicate accumulates instead of an update), and
    an embedded newline splits one row across physical lines, which
    Obsidian and parse_table() both read as a broken table. Every rendered
    cell value goes through this before being written."""
    if value is None:
        return value
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text.replace("|", "\\|")


def _split_row(line):
    r"""Splits a markdown table row into cells on unescaped '|' only.
    _sanitize_cell() escapes a literal '|' inside cell content as
    '\|' (e.g. a Gmail alert subject like 'Title | More | Stuff')
    so it renders as one cell, not extra columns -- a naive
    str.split("|") would still split on those escaped pipes when
    reading the file back, so this has to be escape-aware on both ends
    or the round-trip breaks (found 2026-09-14 alongside the escaping
    fix itself: a row one write encoded correctly was then unparseable
    on the very next read)."""
    stripped = line.strip().strip("|")
    return [c.strip() for c in re.split(r"(?<!\\)\|", stripped)]


def parse_table(path):
    """Returns ({id: {column: value}}, prefix_text). prefix_text is
    everything up to and including the header+separator rows, preserved
    verbatim so frontmatter/notes above the table survive a rewrite.
    Returns ({}, None) if no parseable table is found — callers must treat
    that as 'don't touch this file', not 'start fresh', to avoid silently
    destroying hand-written content above an empty table."""
    if not os.path.isfile(path):
        return {}, None
    with open(path) as f:
        text = f.read()
    lines = text.split("\n")

    def is_separator_row(s):
        s = s.strip()
        if not s.startswith("|"):
            return False
        cells = _split_row(s)
        return bool(cells) and all(re.fullmatch(r":?-+:?", c) for c in cells)

    header_idx = None
    for i, line in enumerate(lines):
        if line.strip().startswith("|") and i + 1 < len(lines) and is_separator_row(lines[i + 1]):
            header_idx = i
            break
    if header_idx is None:
        return {}, None
    rows = {}
    for line in lines[header_idx + 2:]:
        if not line.strip().startswith("|"):
            continue
        cells = _split_row(line)
        if len(cells) != len(COLUMNS):
            continue
        m = _ID_RE.search(cells[COLUMNS.index("Link")])
        if not m:
            continue
        rows[m.group(1)] = dict(zip(COLUMNS, cells))
    prefix = "\n".join(lines[: header_idx + 2])
    return rows, prefix


def render_row(record):
    link = None
    if record.get("sources"):
        link = record["sources"][0].get("url")
    link_cell = f"[link]({link})" if link else "—"
    link_cell += f"<!--id:{record['id']}-->"
    row = {
        "Score": str(record["score"]) if record.get("score") is not None else "—",
        "Role": record.get("role") or record.get("raw_title") or "—",
        "Company": record.get("company") or "—",
        "Type": record.get("type") or "—",
        "Salary": record.get("salary") or "—",
        "Deadline": record.get("deadline") or "—",
        "Eligibility": record.get("eligibility") or "—",
        "Why": record.get("why") or "—",
        "Link": link_cell,
        "Status": record.get("status", "new"),
        "First seen": record.get("first_seen", "—"),
    }
    # sanitize every free-text cell (Link is exempt -- it's built from a URL
    # plus the fixed <!--id:...--> comment, never raw user/email text, and
    # must keep its literal markdown link syntax untouched)
    return {k: (v if k == "Link" else _sanitize_cell(v)) for k, v in row.items()}


def _sort_key(item):
    _id, row = item
    try:
        score = -float(row["Score"])
    except ValueError:
        score = 0.0
    return (score, row.get("First seen", ""))


def write_table(path, rows_by_id, prefix, order=None):
    """order (scout v2): ids to write first, in that sequence; any other
    row follows in the default order. None keeps the default order."""
    lines = [prefix] if prefix else ["| " + " | ".join(COLUMNS) + " |", "| " + " | ".join(["---"] * len(COLUMNS)) + " |"]
    first = [i for i in (order or []) if i in rows_by_id]
    placed = set(first)
    rest = [i for i, _ in sorted(rows_by_id.items(), key=_sort_key, reverse=True) if i not in placed]
    for _id in first + rest:
        row = rows_by_id[_id]
        lines.append("| " + " | ".join(row[c] for c in COLUMNS) + " |")
    atomic_write(path, "\n".join(lines) + "\n")


def upsert(path, records):
    """Patches path's table with records (a list of canonical records) by
    id. A record whose existing row has Status: dismissed keeps that
    Status untouched — never re-surface a dismissed id (proposal §4.5).
    Raises if no table could be found, rather than silently writing a new
    file over whatever was there (a corrupted/hand-edited-away table is a
    'stop and look' situation, not a 'just recreate it' one)."""
    if not records:
        return
    existing, prefix = parse_table(path)
    if prefix is None:
        raise RuntimeError(f"{path}: no parseable table found — refusing to touch this file")
    for rec in records:
        old = existing.get(rec["id"])
        if old and old.get("Status") == "dismissed":
            continue
        existing[rec["id"]] = render_row(rec)
    write_table(path, existing, prefix)


def remove(path, ids, force=False):
    """Drops rows by id — added in Phase 2 so a record can move between
    Opportunities.md/Watchlist.md/Needs Review.md when routing re-decides
    its destination after enrichment (route.py calls this on the two files
    a record did NOT land in). Same dismissed-row protection as upsert():
    a user-dismissed row is never silently removed just because the
    scout's routing logic changed its mind — dismissal is a terminal,
    hand-set state (§4.5). A missing file or missing table is a quiet
    no-op (nothing to remove from), not an error — unlike upsert(), which
    refuses to write into a broken file; removing zero rows from a file
    that doesn't parse is safe because it never writes at all in that
    case. force=True (scout v2 Phase 4) also drops dismissed rows: used
    only once the user's dismissal is recorded as a "no" verdict."""
    if not ids:
        return
    existing, prefix = parse_table(path)
    if prefix is None:
        return
    changed = False
    for _id in ids:
        row = existing.get(_id)
        if row is None:
            continue
        if row.get("Status") == "dismissed" and not force:
            continue
        del existing[_id]
        changed = True
    if changed:
        write_table(path, existing, prefix)

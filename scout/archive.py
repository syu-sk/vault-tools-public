"""
Archive sweep (Phase 5) — moves rows whose Deadline has genuinely passed
out of the three visible destination tables (Opportunities.md,
Watchlist.md, Needs Review.md) into Opportunities/Archive/YYYY-MM.md,
keyed by the month the sweep runs, not the row's original first-seen
date (simplest, matches a normal log-archive convention rather than
needing to bucket by a second date field).

Deliberately conservative about what counts as "expired": a row with no
parseable Deadline is NEVER swept, no matter how old. Most real records
land with Deadline: "—" (deadline genuinely unstated, or the LLM
correctly declined to guess) — silently disappearing those before the user
has reviewed them would defeat the purpose of Needs Review.md, which he
clears by hand via Status: dismissed, not by the scout timing him out.
Only an objectively expired (Deadline in the past, relative to today)
row is swept, regardless of which of the three files it's in — once a
deadline has passed the posting is dead either way.

Note this is NOT redundant with util.validate_deadline(): that function
is a point-in-time sanity check at enrichment time (never store a
deadline the LLM claims is already in the past). A deadline that was
genuinely still in the future when first written naturally becomes past
as real calendar days go by, and nothing re-checks an already-written
row against today's date on later runs — that ongoing lifecycle check is
exactly this module's job.

Uses emit.py's existing parse_table()/remove() so row identity, the
dismissed-row protection, and the hidden <!--id:...--> convention all
stay exactly as emit.py already defines them — this module never
re-implements table I/O, just decides which ids to move and writes the
archive file itself.
"""
import os
import re
from datetime import datetime, timedelta, timezone

import emit
from util import atomic_write

SGT = timezone(timedelta(hours=8))

_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _parse_deadline(value):
    """Returns a date() or None. Deadline cells are always either a clean
    'YYYY-MM-DD' string (util.validate_deadline()'s own output format) or
    the placeholder '—' — both '—' and anything that doesn't match are
    treated as 'no signal, never sweep this row'."""
    if not value or value == "—":
        return None
    m = _DATE_RE.match(value.strip())
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
    except ValueError:
        return None


def _archive_path(archive_dir, today):
    os.makedirs(archive_dir, exist_ok=True)
    return os.path.join(archive_dir, f"{today.strftime('%Y-%m')}.md")


def sweep_expired(paths, archive_dir, today=None):
    """paths: {label: file_path} for the three destination files (label is
    just used in the archived row's provenance note, e.g. "Opportunities",
    "Watchlist", "Needs Review"). Returns the number of rows archived.

    Idempotent and cheap — safe to call on every real run. The proposal
    only pins a monthly cadence to candidates.jsonl rotation, not to this
    table sweep; sweeping continuously keeps Opportunities.md's ~200-row
    ceiling honest rather than letting it balloon for up to a month
    between sweeps, and re-running this against a file with nothing
    expired is just three quick table parses that change nothing."""
    if today is None:
        today = datetime.now(SGT).date()

    to_archive = []  # list of (label, id, row_dict)
    for label, path in paths.items():
        rows, prefix = emit.parse_table(path)
        if prefix is None:
            continue
        for row_id, row in rows.items():
            if row.get("Status") == "dismissed":
                continue  # terminal, hand-set state — leave it where the user put it
            deadline = _parse_deadline(row.get("Deadline"))
            if deadline is not None and deadline < today:
                to_archive.append((label, row_id, row))

    if not to_archive:
        return 0

    by_label = {}
    for label, row_id, row in to_archive:
        by_label.setdefault(label, []).append(row_id)
    for label, ids in by_label.items():
        emit.remove(paths[label], ids)

    archive_file = _archive_path(archive_dir, today)
    _append_archive_rows(archive_file, to_archive, today)
    return len(to_archive)


def _append_archive_rows(archive_file, entries, today, show_why=False):
    """Archive/YYYY-MM.md is plain prose-formatted markdown (matching the
    rest of Opportunities/'s human folders, not Sync/'s machine format) —
    one line per archived row, grouped by the sweep that moved it there.
    Not a patchable-by-id table like the live files (no reason to ever
    re-edit an archived row), so this is a simple read-whole/append/
    write-whole, same append-only spirit as util.append_jsonl, just via
    atomic_write since the file is small and human-read, not line-append
    optimized."""
    if os.path.isfile(archive_file):
        with open(archive_file) as f:
            existing = f.read()
    else:
        existing = (
            f"# Archive — {today.strftime('%Y-%m')}\n\n"
            "Expired rows swept out of Opportunities.md / Watchlist.md / "
            "Needs Review.md once their deadline passed, oldest sweep "
            "first. Read-only history — the scout never reads this file "
            "back in.\n"
        )

    lines = [existing.rstrip("\n"), "", f"## Swept {today.isoformat()}", ""]
    for label, row_id, row in entries:
        role = row.get("Role", "—")
        company = row.get("Company", "—")
        deadline = row.get("Deadline", "—")
        link = row.get("Link", "—")
        line = f"- **{role}** — {company} ({label}, deadline {deadline}) {link}"
        if show_why:
            line += f" — {row.get('Why', '—')}"  # scout v2: the archive reason
        lines.append(line)
    lines.append("")
    atomic_write(archive_file, "\n".join(lines) + "\n")


def append_rows_with_reason(archive_dir, entries, today=None):
    """Scout v2 (§4.8): stale, closed or expired rows move here with the
    reason in the Why cell. entries: (label, id, row) with row["Why"] set
    to the reason. Same file and heading as sweep_expired()."""
    if not entries:
        return 0
    if today is None:
        today = datetime.now(SGT).date()
    archive_file = _archive_path(archive_dir, today)
    _append_archive_rows(archive_file, entries, today, show_why=True)
    return len(entries)

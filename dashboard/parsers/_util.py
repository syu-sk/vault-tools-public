"""_util.py — shared helpers for every parser.

Every parser in this package follows the same discipline (per the proposal,
§4.2 "Rules for the builder"): never crash on a bad source. A missing or
malformed file yields empty data plus a human-readable warning string, never
an exception. build.py collects every warning into data.json's top-level
`warnings` list and also surfaces per-source warnings inline where relevant
(e.g. health.py, notes.py).

Markdown-table parsing here is deliberately by *header name*, never by
column index or position — see DATA_CONTRACT.md and the scout's own
DATA_CONTRACT.md, both of which call this out as a required discipline
because column sets are hand- and machine-edited over time.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable


def read_text(path: Path, warnings: list, label: str) -> str | None:
    """Read a text file. On any failure, append a warning and return None.
    Callers must treat None as "no data from this source" and continue.
    """
    try:
        if not path.exists():
            warnings.append(f"{label}: file not found at {path}")
            return None
        return path.read_text(encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - deliberately broad, see module docstring
        warnings.append(f"{label}: could not read {path} ({exc.__class__.__name__}: {exc})")
        return None


def clean_cell(value: str) -> str | None:
    """Strip a markdown table cell; turn the vault's empty-value marker
    ('—', an em dash, sometimes surrounded by whitespace) into None.
    """
    v = value.strip()
    if v in ("", "—", "-", "n/a", "N/A"):
        return None
    return v


def split_row(line: str) -> list[str]:
    """Split one markdown table row into its cells. Handles a leading/
    trailing pipe and cells that contain escaped pipes (\\|) by treating
    them as literal - none of this vault's sources currently escape pipes,
    but a link title containing '|' would otherwise silently misalign
    columns, so we guard for it anyway.
    """
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    # split on unescaped pipes
    parts = re.split(r"(?<!\\)\|", line)
    return [p.replace("\\|", "|").strip() for p in parts]


def _is_separator_row(cells: list[str]) -> bool:
    """A markdown table's second row, e.g. '| --- | --- |' or
    '| --------- | --------- |'."""
    if not cells:
        return False
    return all(re.fullmatch(r":?-{2,}:?", c.strip()) is not None for c in cells if c.strip() != "")


def parse_table_at(lines: list[str], header_idx: int, warnings: list | None = None) -> tuple[list[dict], int]:
    """Given the full list of lines and the index of a header row (the line
    starting the table), parse that one table: header row, separator row,
    then data rows until a non-table line or EOF. Returns (rows, next_idx)
    where next_idx is the line index just after the table.

    A data row with fewer cells than the header (e.g. a file truncated
    mid-row) is tolerated — missing trailing cells are padded with "" — but
    flagged into `warnings` if given, rather than silently accepted, so a
    truncated source still produces a valid-but-flagged data.json instead of
    either crashing or looking deceptively complete.
    """
    header_cells = split_row(lines[header_idx])
    headers = [h.strip() for h in header_cells]
    i = header_idx + 1
    if i < len(lines) and _is_separator_row(split_row(lines[i])):
        i += 1
    rows = []
    while i < len(lines):
        line = lines[i]
        if not line.strip().startswith("|"):
            break
        cells = split_row(line)
        if _is_separator_row(cells):
            i += 1
            continue
        if warnings is not None and len(cells) < len(headers):
            warnings.append(
                f"table: row has {len(cells)} cell(s), expected {len(headers)} "
                f"(truncated/malformed row, padded with empty values): {line.strip()!r}"
            )
        row = {}
        for idx, h in enumerate(headers):
            row[h] = cells[idx] if idx < len(cells) else ""
        rows.append(row)
        i += 1
    return rows, i


def find_tables(text: str, warnings: list | None = None) -> list[dict]:
    """Find every markdown pipe-table in text. Returns a list of
    {"heading": <nearest preceding '#'-heading text or None>, "rows": [...]}.
    Never raises; see parse_table_at for how row-length mismatches are
    handled.
    """
    lines = text.splitlines()
    tables = []
    current_heading = None
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("#"):
            current_heading = stripped.lstrip("#").strip()
            i += 1
            continue
        if stripped.startswith("|") and i + 1 < len(lines) and _is_separator_row(split_row(lines[i + 1])):
            rows, next_i = parse_table_at(lines, i, warnings)
            tables.append({"heading": current_heading, "rows": rows})
            i = next_i
            continue
        i += 1
    return tables


def first_table(text: str, warnings: list | None = None) -> list[dict]:
    tables = find_tables(text, warnings)
    return tables[0]["rows"] if tables else []


def extract_synced_at_comment(text: str) -> str | None:
    """Pull 'Last synced: YYYY-MM-DD HH:MM UTC' out of the leading
    '<!-- Auto-generated ... -->' comment Canvas files carry."""
    m = re.search(r"Last synced:\s*([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} UTC)", text)
    return m.group(1) if m else None


def extract_hidden_id(link_cell: str | None) -> str | None:
    """Pull the 16-hex-char <!--id:XXXXXXXXXXXXXXXX--> out of an
    opportunity row's Link cell. This id, never row position or visible
    text, is the row's stable identity (per the scout's own DATA_CONTRACT.md
    §1)."""
    if not link_cell:
        return None
    m = re.search(r"<!--id:([0-9a-fA-F]{16})-->", link_cell)
    return m.group(1) if m else None

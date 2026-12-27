"""check_answer.py — mark a response (Study Engine v3, proposal §4.3, §4.8).

Auto-checked types: mcq (exact option key), numeric (relative tolerance, default 1e-3),
matrix (exact equality of fractions). Other types: earned = sum of the ticked rubric criteria.
A response that does not parse is wrong, never an error.
"""
from __future__ import annotations

import math
import re
from fractions import Fraction

DEFAULT_TOL = 1e-3
MAX_EXPONENT = 300  # a larger one is not a real answer, and working it out exactly can take minutes
_NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_FRAC_RE = re.compile(r"^[+-]?\d+\s*/\s*[+-]?\d+$")


def parse_number(v) -> Fraction | None:
    """An int, float, or a string holding an integer, a fraction p/q or a decimal. None when it is not
    a number, or is too large for a float."""
    n = _parse(v)
    try:
        float(n or 0)
    except OverflowError:
        return None
    return n


def _parse(v) -> Fraction | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return Fraction(v)
    if isinstance(v, float):
        return Fraction(v) if math.isfinite(v) else None
    if not isinstance(v, str):
        return None
    s = v.strip().replace("−", "-")
    try:
        if _FRAC_RE.match(s):
            p, q = s.split("/")
            q = int(q)
            return None if q == 0 else Fraction(int(p), q)
        m = _NUM_RE.match(s)
        if m:
            if m.group(3) and abs(int(m.group(3)[1:])) > MAX_EXPONENT:
                return None
            return Fraction(s)
    except (ValueError, ZeroDivisionError):
        return None
    return None


def parse_matrix_text(s: str) -> list[list[str]] | None:
    """Sheet form: rows separated by ';' or new lines, entries by ',' or spaces."""
    if not isinstance(s, str) or not s.strip():
        return None
    rows = [r for r in re.split(r"[;\n]", s.strip()) if r.strip()]
    out = [[e for e in re.split(r"[,\s]+", r.strip()) if e] for r in rows]
    return out or None


def matrix_equal(answer, response) -> bool:
    if not isinstance(response, list) or len(response) != len(answer):
        return False
    for ra, rr in zip(answer, response):
        if not isinstance(rr, list) or len(rr) != len(ra):
            return False
        for a, r in zip(ra, rr):
            fa, fr = parse_number(a), parse_number(r)
            if fa is None or fr is None or fa != fr:
                return False
    return True


def numeric_close(answer, response, tol=None) -> bool:
    fr = parse_number(response)
    fa = parse_number(answer)
    if fr is None or fa is None:
        return False
    tol = DEFAULT_TOL if tol is None else float(tol)
    a, r = float(fa), float(fr)
    if a == 0:
        return abs(r) <= tol
    return abs(r - a) <= tol * abs(a)


def check(question: dict, response=None, ticked=None) -> tuple[int, int]:
    """(earned, available). For auto types `response` is used; for the others `ticked`
    (rubric indices; out-of-range or repeated indices raise ValueError)."""
    marks = int(question["marks"])
    t = question["type"]
    if t == "mcq":
        ok = isinstance(response, str) and response.strip().upper() == str(question["answer"]).upper()
        return (marks if ok else 0), marks
    if t == "numeric":
        return (marks if numeric_close(question["answer"], response, question.get("tolerance")) else 0), marks
    if t == "matrix":
        resp = parse_matrix_text(response) if isinstance(response, str) else response
        return (marks if matrix_equal(question["answer"], resp) else 0), marks
    rubric = question.get("rubric") or []
    ticked = list(ticked or [])
    if len(set(ticked)) != len(ticked):
        raise ValueError("a rubric criterion is ticked twice")
    for i in ticked:
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(rubric):
            raise ValueError(f"rubric index {i!r} is out of range")
    return sum(int(rubric[i]["marks"]) for i in ticked), marks

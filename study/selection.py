"""selection.py — choose the next questions to practise (proposal §4.3, "select.pick").

Named selection.py, not select.py: a select.py beside study_cli.py would shadow the standard
library's `select` module, which subprocess imports (deviation recorded in the proposal's §11).
"""
from __future__ import annotations

import datetime as _dt

import mastery

RECENT_DAYS = 3
PER_ARCHETYPE = 2


def last_attempts(attempts: list[dict]) -> dict[str, _dt.date]:
    out: dict[str, _dt.date] = {}
    for a in attempts:
        d = mastery.attempt_date(a)
        q = a.get("question")
        if d and q and (q not in out or d > out[q]):
            out[q] = d
    return out


def pick(bp, live: list[dict], attempts: list[dict], today: _dt.date, n: int = 5,
         archetype: str | None = None) -> list[dict]:
    last = last_attempts(attempts)
    by_arch: dict[str, list[dict]] = {}
    for q in live:
        d = last.get(q["id"])
        if d is not None and (today - d).days < RECENT_DAYS:
            continue
        by_arch.setdefault(q["archetype"], []).append(q)
    for qs in by_arch.values():
        # never attempted first (by id), then the one attempted longest ago
        qs.sort(key=lambda q: (q["id"] in last, last.get(q["id"], _dt.date.min), q["id"]))

    if archetype is not None:
        a = bp.by_id().get(archetype)
        if a is None or not a.examined:
            return []
        return by_arch.get(archetype, [])[:n]

    scored = []
    for a in bp.examined():
        m, sd, _ = mastery.estimate(attempts, a.id, today)
        scored.append((-(a.share * (1 - m) * (1 + 2 * sd)), a.id))
    scored.sort()
    out: list[dict] = []
    for _s, aid in scored:
        for q in by_arch.get(aid, [])[:PER_ARCHETYPE]:
            if len(out) >= n:
                return out
            out.append(q)
    return out

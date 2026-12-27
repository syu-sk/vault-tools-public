"""mastery.py — Beta estimate of mastery per archetype, and readiness (proposal §4.3, §4.8)."""
from __future__ import annotations

import datetime as _dt
import math

HALF_LIFE_DAYS = 45
SGT = _dt.timezone(_dt.timedelta(hours=8))


def attempt_date(a: dict) -> _dt.date | None:
    try:
        ts = _dt.datetime.fromisoformat(str(a["ts"]))
    except (KeyError, ValueError):
        return None
    if ts.tzinfo is not None:
        ts = ts.astimezone(SGT)
    return ts.date()


def beta_mean_sd(alpha: float, beta: float) -> tuple[float, float]:
    s = alpha + beta
    return alpha / s, math.sqrt(alpha * beta / (s * s * (s + 1)))


def estimate(attempts: list[dict], archetype: str, today: _dt.date) -> tuple[float, float, int]:
    """(mastery, sd, number of attempts) for one archetype. Start Beta(1, 1); each attempt adds
    w*f to alpha and w*(1-f) to beta, f = earned/available, w = 0.5 ** (age_days / 45)."""
    alpha = beta = 1.0
    n = 0
    for a in attempts:
        if a.get("archetype") != archetype:
            continue
        d = attempt_date(a)
        avail = a.get("available") or 0
        if d is None or avail <= 0:
            continue
        f = max(0.0, min(1.0, a.get("earned", 0) / avail))
        w = 0.5 ** (max(0, (today - d).days) / HALF_LIFE_DAYS)
        alpha += w * f
        beta += w * (1 - f)
        n += 1
    m, sd = beta_mean_sd(alpha, beta)
    return m, sd, n


def readiness(bp, attempts: list[dict], today: _dt.date) -> dict:
    """The readiness block of `readiness --json` for one module."""
    rows = []
    for a in bp.examined():
        m, sd, n = estimate(attempts, a.id, today)
        rows.append({"id": a.id, "name": a.name, "basis": a.basis, "share": a.share,
                     "mastery": round(m, 4), "sd": round(sd, 4),
                     "at_stake": round(a.share * (1 - m), 4), "attempts": n})
    rows.sort(key=lambda r: (-r["at_stake"], r["id"]))
    examined_ids = {a.id for a in bp.examined()}
    mine = [a for a in attempts if a.get("archetype") in examined_ids]
    dates = [d for d in (attempt_date(a) for a in attempts) if d]
    pct = round(sum(r["share"] * r["mastery"] for r in rows)) if rows else 0
    return {"module": bp.module, "semester": bp.semester, "readiness_pct": pct,
            "coverage": {"tried": sum(1 for r in rows if r["attempts"] > 0), "total": len(rows)},
            "attempts": len(mine), "last_attempt": max(dates).isoformat() if dates else None,
            "confidence": bp.confidence, "archetypes": rows}

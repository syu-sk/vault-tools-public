"""
Scout v2 playbook reader (proposal 2026-11-16-scout-v2 §4.5, format §4.7).

load(path) parses Sync/Opportunities/playbook.md into the dict the judge
reads. check(path) lists human-readable problems. Neither touches the
network or any other file. load_places(path) reads places.md (§4.5a).
"""
import hashlib
import json
import re
from datetime import date

import util

KINDS = ["internship", "part_time", "temp_contract", "full_time", "graduate_programme",
         "programme", "competition", "hackathon", "event", "scholarship", "research",
         "volunteer", "other"]
DOMAINS = ["data_analytics", "software_engineering", "ai_ml", "finance_banking", "accounting",
           "consulting", "product", "marketing", "sales", "operations_logistics", "hr",
           "research", "design", "public_sector", "education", "other"]
HOURS = ["full_time", "part_time"]
POSTER_POLICIES = ["allow", "penalise", "exclude"]
WORK_ELIGIBILITY = ["", "citizen", "pr", "pass_holder"]

_MONTH_RE = re.compile(r"(\d{4})-(0[1-9]|1[0-2])")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _month(text):
    m = _MONTH_RE.fullmatch((text or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _date(text):
    text = (text or "").strip()
    if not _DATE_RE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _csv(value):
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _int_or_none(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _float_or_none(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _table(lines, header):
    rows = util.parse_table(lines)
    if not rows or [c.lower() for c in rows[0]] != [h.lower() for h in header]:
        return []
    return [dict(zip(header, r)) for r in rows[1:] if len(r) == len(header)]


def _parse(path):
    """Returns (playbook dict, raw pieces used by check())."""
    sections = util.parse_sections(path)
    identity = util.parse_kv(sections.get("identity", []))
    kinds_kv = util.parse_kv(sections.get("kinds", []))
    domains_kv = util.parse_kv(sections.get("domains", []))
    skills = util.parse_kv(sections.get("skills", []))
    fields = util.parse_kv(sections.get("fields", []))
    companies = util.parse_kv(sections.get("companies", []))
    posters = util.parse_kv(sections.get("posters", []))
    loc_lines = sections.get("location", [])
    loc_kv = util.parse_kv([l for l in loc_lines if not l.startswith("|")])

    availability = []
    for row in _table(sections.get("availability", []), ["Label", "Start", "End", "Hours"]):
        availability.append({"label": row["Label"], "start": row["Start"], "end": row["End"],
                             "hours": row["Hours"].strip().lower()})
    nodes = []
    for row in _table(loc_lines, ["Node", "Lat", "Lon"]):
        nodes.append({"name": row["Node"], "lat": _float_or_none(row["Lat"]),
                      "lon": _float_or_none(row["Lon"])})

    pb = {
        "programme": identity.get("programme", ""),
        "matriculated": identity.get("matriculated", ""),
        "expected_graduation": identity.get("expected_graduation", ""),
        "work_eligibility": (identity.get("work_eligibility") or "").strip().lower(),
        "availability": availability,
        "kinds": {k: _int_or_none(v) for k, v in kinds_kv.items()},
        "domains": {k: _int_or_none(v) for k, v in domains_kv.items()},
        "skills_have": [s.lower() for s in _csv(skills.get("have"))],
        "skills_learning": [s.lower() for s in _csv(skills.get("learning"))],
        "fields_match": _csv(fields.get("match")),
        "nodes": nodes,
        "remote_ok": (loc_kv.get("remote_ok") or "").strip().lower(),
        "companies_prefer": _csv(companies.get("prefer")),
        "companies_avoid": _csv(companies.get("avoid")),
        "recruitment_agency": (posters.get("recruitment_agency") or "allow").strip().lower(),
        "dealbreakers": util.parse_bullets(sections.get("dealbreakers", [])),
    }
    return pb, {"sections": sections, "identity": identity}


def playbook_hash(pb):
    """Stable hash of everything the judge reads (comments, About me and
    the change log do not change it)."""
    keys = sorted(k for k in pb if k not in ("playbook_hash", "places"))
    canon = json.dumps({k: pb[k] for k in keys}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def load(path):
    pb, _ = _parse(path)
    pb["playbook_hash"] = playbook_hash(pb)
    return pb


def year_of_study(pb, on):
    """1 + the number of 1 Augusts after the matriculation month that have
    passed by `on`. Matriculated 2026-08: year 1 until 31 Jul 2027, year 2
    from 1 Aug 2027. Returns None if matriculated is not YYYY-MM."""
    m = _month(pb.get("matriculated"))
    if not m:
        return None
    my, mm = m
    first = my + 1 if mm >= 8 else my  # first 1 August after the matriculation month
    if on < date(first, 8, 1):
        return 1
    return 1 + (on.year - first + 1 if (on.month, on.day) >= (8, 1) else on.year - first)


def final_year(pb):
    """The year of study on the first day of the expected graduation month."""
    g = _month(pb.get("expected_graduation"))
    if not g:
        return None
    return year_of_study(pb, date(g[0], g[1], 1))


def check(path):
    """Human-readable problems: missing key, bad date, weight outside
    -3..3, unknown kind or domain, plus malformed tables."""
    pb, raw = _parse(path)
    problems = []
    sections = raw["sections"]
    for name in ("identity", "availability", "kinds", "domains", "skills", "location",
                 "companies", "posters"):
        if name not in sections:
            problems.append(f"missing section: ## {name.title()}")
    for key in ("programme", "matriculated", "expected_graduation"):
        if not raw["identity"].get(key):
            problems.append(f"Identity: missing key {key}")
    if "work_eligibility" not in raw["identity"]:
        problems.append("Identity: missing key work_eligibility (it may be empty)")
    for key in ("matriculated", "expected_graduation"):
        if raw["identity"].get(key) and not _month(raw["identity"][key]):
            problems.append(f"Identity: {key} must be YYYY-MM, got {raw['identity'][key]!r}")
    if pb["work_eligibility"] not in WORK_ELIGIBILITY:
        problems.append(f"Identity: work_eligibility must be citizen, pr, pass_holder or empty, got {pb['work_eligibility']!r}")
    if _month(pb["matriculated"]) and _month(pb["expected_graduation"]) and \
            _month(pb["expected_graduation"]) <= _month(pb["matriculated"]):
        problems.append("Identity: expected_graduation is not after matriculated")

    if "availability" in sections and not pb["availability"]:
        problems.append("Availability: no rows (table header must be Label | Start | End | Hours)")
    for w in pb["availability"]:
        s, e = _date(w["start"]), _date(w["end"])
        if not s:
            problems.append(f"Availability {w['label']}: bad start date {w['start']!r}")
        if not e:
            problems.append(f"Availability {w['label']}: bad end date {w['end']!r}")
        if s and e and e < s:
            problems.append(f"Availability {w['label']}: end is before start")
        if w["hours"] not in HOURS:
            problems.append(f"Availability {w['label']}: Hours must be full_time or part_time, got {w['hours']!r}")

    for label, weights, known in (("Kinds", pb["kinds"], KINDS), ("Domains", pb["domains"], DOMAINS)):
        for k, v in weights.items():
            if k not in known:
                problems.append(f"{label}: unknown {label[:-1].lower()} {k!r}")
            elif v is None:
                problems.append(f"{label}: {k} has no integer weight")
            elif not -3 <= v <= 3:
                problems.append(f"{label}: {k} weight {v} is outside -3..3")
        for k in known:
            if k not in weights:
                problems.append(f"{label}: missing key {k}")

    if "location" in sections and not pb["nodes"]:
        problems.append("Location: no nodes (table header must be Node | Lat | Lon)")
    for n in pb["nodes"]:
        if n["lat"] is None or n["lon"] is None:
            problems.append(f"Location: node {n['name']} has a non-numeric Lat or Lon")
    if pb["recruitment_agency"] not in POSTER_POLICIES:
        problems.append(f"Posters: recruitment_agency must be allow, penalise or exclude, got {pb['recruitment_agency']!r}")
    for pattern in pb["dealbreakers"]:
        try:
            re.compile(pattern)
        except re.error as e:
            problems.append(f"Dealbreakers: bad regular expression {pattern!r}: {e}")
    return problems


def load_places(path):
    """places.md table Name | Lat | Lon -> [{name, lat, lon}]. Rows with a
    non-numeric coordinate are skipped."""
    places = []
    for row in _table(util.extract_list_lines(path), ["Name", "Lat", "Lon"]):
        lat, lon = _float_or_none(row["Lat"]), _float_or_none(row["Lon"])
        if row["Name"] and lat is not None and lon is not None:
            places.append({"name": row["Name"], "lat": lat, "lon": lon})
    return places

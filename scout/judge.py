"""
Scout v2 judge (proposal 2026-11-16-scout-v2 §4.5, §4.5a).

judge(record, playbook, rules, learned, today) is pure: no network, no
file access, no clock other than `today`. It reads only the record's
extracted facts (plus its sources, has_full_text, deepcheck and the full
text the caller attaches as record["_full_text"]), the playbook dict from
playbook.load() (with the places.md table attached as playbook["places"]),
the rules dict from scout.load_rules() and learned.json's content.

Returns {verdict, score, raw_score, components, reasons, flags}. verdict
is "blocked", "quarantine", or the eligibility result ("eligible",
"unclear", "not_yet"); a record without facts gets "pending" and no
score. raw_score is 50 + the components, unclamped (Phase 3 amendment A):
destinations and every ranking use it; score is raw_score clamped to
0-100, for display. route.destination() turns this into a table.
"""
import math
import re
import unicodedata
from datetime import date, timedelta

import playbook as playbook_mod

STRONG_RED_FLAGS = {"fee_to_apply", "commission_only", "recruit_others", "asks_personal_documents",
                    "insurance_or_financial_advisory_recruiting"}
NO_TIMING_KINDS = {"event", "competition", "hackathon", "scholarship"}
REGION_NAMES = {"central", "east", "north", "north-east", "west"}
LEARNED_CLAMP = 15
_INTERN_TITLE_RE = re.compile(r"(?i)\bintern(?:ship)?s?\b")
_HOURLY_RE = re.compile(r"(?i)\$?\s*(\d+(?:\.\d+)?)\s*(?:/|per)\s*(?:h|hr|hour)")

# Scout soft-skill fix (14 Dec 2026): soft skills are never counted as missing.
SOFT_SKILLS = {
    "analytical", "analytical thinking", "analytic", "communication", "written communication",
    "verbal communication", "written and verbal communication", "interpersonal", "teamwork",
    "team player", "collaboration", "collaborative", "detail-oriented", "detail oriented",
    "attention to detail", "meticulous", "problem solving", "problem-solving", "critical thinking",
    "time management", "organisation", "organization", "organisational", "organizational",
    "self-motivated", "self motivated", "proactive", "initiative", "independent", "adaptability",
    "adaptable", "flexibility", "leadership", "multitasking", "multi-tasking", "presentation",
    "stakeholder management", "creativity", "creative", "curiosity", "curious", "fast learner",
    "quick learner", "willingness to learn", "eager to learn", "work ethic", "positive attitude",
    "resilience", "responsible", "reliable", "logical thinking", "business acumen",
}
_SOFT_SUFFIX_RE = re.compile(r"\s+(skills?|abilit(?:y|ies))$")
# Scout soft-skill fix: business-analyst roles with requirements, automation or data duties
# score as data_analytics even when extraction did not list that domain.
_BA_TITLE_RE = re.compile(r"(?i)\bbusiness\s+analy(?:st|sts|tics)\b")
_BA_DUTY_RE = re.compile(r"(?i)requirement|automat|\bdata\b|dashboard|report|analys")


def is_soft_skill(skill):
    s = _SOFT_SUFFIX_RE.sub("", (skill or "").strip().lower())
    return s in SOFT_SKILLS


def scoring_domains(facts, record):
    """The extracted domains, plus data_analytics for a business-analyst
    role whose duties or summary mention requirements, automation or data."""
    domains = list(facts.get("domains") or [])
    if "data_analytics" in domains:
        return domains
    title = " ".join(unicodedata.normalize("NFKC", t or "")
                     for t in (facts.get("role"), record.get("raw_title")))
    duties = " ".join(list(facts.get("duties") or []) + [facts.get("summary") or ""])
    if _BA_TITLE_RE.search(title) and _BA_DUTY_RE.search(duties):
        domains.append("data_analytics")
    return domains


# ----------------------------------------------------------------- helpers

def whole_word(name, text):
    """Case-insensitive whole-word match: the name must be bounded by
    non-alphanumeric characters or the ends of the string ("QX" matches
    "QX Singapore", not "Aqxel"; "ZOR" does not match "Zorbex")."""
    name = (name or "").strip()
    if not name or not text:
        return False
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", text, re.I) is not None


def joined_brand(name, text):
    """A preferred name run together with a capitalised word, as brands
    write sub-brands ("TrundleFood", "FKMarlowGroup"). The name must start
    at a word boundary, end in a lower-case letter and be followed by an
    upper-case letter, so "ZOR" still does not match "ZORBEX"."""
    name = (name or "").strip()
    if not name or not text or not name[-1].isalpha():
        return False
    for m in re.finditer(r"(?<![A-Za-z0-9])" + re.escape(name), text, re.I):
        end = m.end()
        if end < len(text) and text[end - 1].islower() and text[end].isupper():
            return True
    return False


def first_company_match(names, company):
    for n in names:
        if whole_word(n, company):
            return n
    for n in names:
        if joined_brand(n, company):
            return n
    return None


def _regex_hit(patterns, text):
    for p in patterns:
        try:
            if re.search(p, text or "", re.I):
                return p
        except re.error:
            continue
    return None


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _month_start(text):
    m = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", text or "")
    return date(int(m.group(1)), int(m.group(2)), 1) if m else None


def _month_end(d):
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def agency_by_name(company, patterns):
    """Phase 5 amendment: the company name reads like a recruitment agency."""
    name = (company or "").strip()
    return bool(name) and any(p.search(name) for p in patterns or [])


def company_missing(company):
    """Phase 3 amendment B: null, empty or "unknown" counts as no company."""
    return (company or "").strip().lower() in ("", "unknown")


def effective_facts(record):
    """Phase 5: the facts the judge uses. Deep-check values override the
    extracted ones where the check states a value: deadline (with its
    quote), year_requirement (with its quote) and pay_text. Returns
    (facts, checked field names). The stored facts are never changed."""
    facts = dict(record.get("facts") or {})
    if facts.get("kind") == "other" and "unverified_quote:kind" in (record.get("extract_flags") or []) and \
            _INTERN_TITLE_RE.search(unicodedata.normalize("NFKC", record.get("raw_title") or "")):
        facts["kind"] = "internship"  # accuracy test fix (22 Dec 2026): the title states the kind
    dc = record.get("deepcheck") or {}
    checked = []
    if dc.get("deadline") not in (None, "", "unknown"):
        facts["deadline"], facts["deadline_quote"] = dc["deadline"], dc.get("deadline_quote") or ""
        checked.append("deadline")
    if dc.get("year_requirement") not in (None, "", "not_stated"):
        facts["year_requirement"], facts["year_quote"] = dc["year_requirement"], dc.get("year_quote") or ""
        checked.append("year_requirement")
    if dc.get("pay_text"):
        facts["pay_text"] = dc["pay_text"]
        checked.append("pay_text")
    return facts, checked


def _company(record):
    facts = record.get("facts") or {}
    return facts.get("company") or record.get("company") or ""


# -------------------------------------------------------------- components

def pay_points(facts, scoring):
    """§4.5a. Returns (points, detail)."""
    monthly = facts.get("pay_monthly_sgd")
    how = "month"
    if not isinstance(monthly, (int, float)) or isinstance(monthly, bool) or monthly <= 0:
        monthly = None
        m = _HOURLY_RE.search(facts.get("pay_text") or "")
        if m and float(m.group(1)) > 0:
            monthly = float(m.group(1)) * scoring["pay_hours_per_month"]
            how = f"month (from S${m.group(1)}/h)"
    if monthly is None:
        return 0, "pay not stated"
    try:
        pts = round(scoring["pay_scale"] * math.log2(monthly / scoring["pay_reference_monthly_sgd"]))
    except (ValueError, OverflowError):  # infinite, not a number, or too large or small to compare
        return 0, "pay not stated"
    pts = max(scoring["pay_min_points"], min(scoring["pay_max_points"], pts))
    return pts, f"pay S${monthly:,.0f}/{how}"


def resolve_place(location_text, places):
    """Longest place name first, whole words, case-insensitive; region
    rows only when nothing more specific matched. None when unresolved."""
    text = location_text or ""
    specific = [p for p in places if p["name"].lower() not in REGION_NAMES]
    regions = [p for p in places if p["name"].lower() in REGION_NAMES]
    for group in (specific, regions):
        for p in sorted(group, key=lambda p: len(p["name"]), reverse=True):
            if whole_word(p["name"], text):
                return p
    return None


def location_points(facts, record, pb, scoring):
    """§4.5a. Returns (points, detail)."""
    mode = facts.get("mode")
    if mode == "remote":
        return 0, "remote"
    place = resolve_place(facts.get("location") or record.get("location") or "", pb.get("places") or [])
    nodes = [n for n in pb.get("nodes") or [] if n.get("lat") is not None and n.get("lon") is not None]
    if place is None or not nodes:
        return 0, "location not recognised"
    dist, node = min((haversine_km(place["lat"], place["lon"], n["lat"], n["lon"]), n["name"]) for n in nodes)
    raw = -scoring["location_coef"] * max(0.0, dist - scoring["location_free_km"]) ** scoring["location_power"]
    raw = max(raw, scoring["location_min_points"])
    if mode == "hybrid":
        raw /= 2
    pts = round(raw) + 0  # "+ 0" turns -0 into 0
    detail = f"{place['name']} {dist:.0f} km from {node}" + (" (hybrid, half)" if mode == "hybrid" else "")
    return pts, detail


def eligibility(facts, pb, today):
    """§4.5 Step 3. Returns (result, year_on_start)."""
    req = facts.get("year_requirement")
    on = _month_start(facts.get("start_month")) or today
    year = playbook_mod.year_of_study(pb, on)
    final = playbook_mod.final_year(pb)
    if req in ("any_year", "year_1_ok"):
        return "eligible", year
    if req == "year_2_plus":
        return ("eligible" if year is not None and year >= 2 else "not_yet"), year
    if req == "penultimate":
        return ("eligible" if year is not None and final is not None and year == final - 1 else "not_yet"), year
    if req == "final_year":
        return ("eligible" if year is not None and final is not None and year == final else "not_yet"), year
    if req == "graduate":
        return "not_yet", year
    return "unclear", year


def timing(facts, pb):
    """§4.5 Step 4. Returns (result, window_label) where result is
    "fits", "clash", "unknown" or None (kind skips timing)."""
    if facts.get("kind") in NO_TIMING_KINDS:
        return None, None
    start = _month_start(facts.get("start_month"))
    if start is None:
        return "unknown", None
    end = _month_end(start)
    hours = facts.get("hours")
    weeks = facts.get("duration_weeks")
    hit = []
    for w in pb.get("availability") or []:
        try:
            ws, we = date.fromisoformat(w["start"]), date.fromisoformat(w["end"])
        except (TypeError, ValueError):
            continue
        if ws <= end and start <= we:
            hit.append((w, ws, we))
    for w, ws, we in hit:
        compatible = w["hours"] == "full_time" or hours in ("part_time", "flexible")
        long_enough = not isinstance(weeks, (int, float)) or ((we - ws).days + 1) / 7 >= weeks - 2
        if compatible and long_enough:
            return "fits", w["label"]
    if not hit:
        return "clash", None
    for w, _ws, _we in hit:
        if w["hours"] == "part_time" and hours == "full_time":
            return "clash", w["label"]
    return "unknown", None


def learned_features(record):
    facts = record.get("facts") or {}
    feats = [f"domain:{d}" for d in facts.get("domains") or []]
    if facts.get("kind"):
        feats.append(f"kind:{facts['kind']}")
    company = _company(record).strip().lower()
    if company:
        feats.append(f"company:{company}")
    if facts.get("poster"):
        feats.append(f"poster:{facts['poster']}")
    for s in record.get("sources") or []:
        if s.get("source_id"):
            feats.append(f"source:{s['source_id']}")
    return feats


def learned_points(record, learned):
    """Sum of matching learned.json adjustments, clamped to ±15.
    learned: {"features": {"domain:x": {"yes", "no", "adjustment"}, ...}}."""
    table = (learned or {}).get("features") or {}
    total, used = 0, []
    for f in learned_features(record):
        adj = (table.get(f) or {}).get("adjustment")
        if isinstance(adj, (int, float)) and not isinstance(adj, bool) and adj:
            total += adj
            used.append(f)
    total = max(-LEARNED_CLAMP, min(LEARNED_CLAMP, total))
    return int(round(total)), ("learned " + ", ".join(used) if used else "no learned adjustment")


# ------------------------------------------------------------------- judge

def _label(weight):
    return "wanted" if weight > 0 else ("unwanted" if weight < 0 else "neutral")


def judge(record, playbook, rules, learned, today):
    facts = record.get("facts")
    if not facts:
        return {"verdict": "pending", "score": None, "raw_score": None, "components": [], "reasons": [],
                "flags": ["no_facts"]}
    facts = effective_facts(record)[0]  # Phase 5: deep-check values win
    pb = playbook
    scoring = rules["scoring"]
    text = record.get("_full_text") or ""
    company = _company(record)
    flags = []
    comps = []

    def add(name, points, detail):
        comps.append({"name": name, "points": int(points), "detail": detail})

    kind = facts.get("kind")
    kind_w = pb["kinds"].get(kind) or 0
    req_res = facts.get("residency_requirement")
    elig_have = pb.get("work_eligibility") or ""
    poster_policy = pb.get("recruitment_agency") or "allow"
    # Phase 5 amendment: one agency value, from extraction or the company name
    preferred = first_company_match(pb.get("companies_prefer") or [], company)
    by_name = not preferred and facts.get("poster") != "recruitment_agency" and \
        agency_by_name(company, rules.get("agency_name_patterns"))
    # Agency tag amendment: a preferred company is never treated as an agency
    is_agency = (facts.get("poster") == "recruitment_agency" and not preferred) or by_name

    # Step 1 — blocks
    blocks = []
    if kind_w == -3:
        blocks.append(f"kind {kind}")
    avoided = first_company_match(pb.get("companies_avoid") or [], company)
    if avoided:
        blocks.append(f"avoided company {avoided}")
    dealbreaker = _regex_hit(pb.get("dealbreakers") or [], text)
    if dealbreaker:
        blocks.append(f"dealbreaker {dealbreaker}")
    # Phase 5 amendment: title blocks at judge time, on the raw title and the extracted role
    for title in (record.get("raw_title"), facts.get("role")):
        hit = next((p.pattern for p in rules.get("exclude_title_patterns") or [] if p.search(title or "")), None)
        if hit:
            blocks.append(f"excluded title keyword {hit}")
            break
    if req_res in ("citizen_only", "citizen_or_pr"):
        if not elig_have:
            flags.append("residency_unchecked")
        elif (req_res == "citizen_only" and elig_have != "citizen") or \
                (req_res == "citizen_or_pr" and elig_have not in ("citizen", "pr")):
            blocks.append(f"residency {req_res}")
    exp = facts.get("experience_years_min")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool) and exp >= 2:
        blocks.append(f"needs {exp:g} years experience")
    if is_agency and poster_policy == "exclude":
        blocks.append("recruitment agency")

    # Step 2 — quarantine
    red = [f["flag"] for f in facts.get("red_flags") or []]
    strong = [f for f in red if f in STRONG_RED_FLAGS]
    weak = [f for f in red if f not in STRONG_RED_FLAGS]
    quarantine = []
    if strong:
        quarantine.append("red flag " + ", ".join(strong))
    if len(weak) >= 2:
        quarantine.append("red flags " + ", ".join(weak))
    scam = _regex_hit(rules.get("scam_patterns") or [], text)
    if scam:
        quarantine.append(f"scam pattern {scam}")

    # Step 3 — eligibility; Step 4 — timing
    elig, year = eligibility(facts, pb, today)
    tim, window = timing(facts, pb)

    # Step 5 — score components
    add("kind", kind_w * scoring["kind_step"], f"{kind} ({_label(kind_w)})")
    dom_weights = [(pb["domains"].get(d) or 0, d) for d in scoring_domains(facts, record)]
    dw, dname = max(dom_weights) if dom_weights else (0, "none")
    add("domain", dw * scoring["domain_step"], f"{dname} domain ({_label(dw)})")

    have, learning = set(pb.get("skills_have") or []), set(pb.get("skills_learning") or [])
    req_sk = [s.lower() for s in facts.get("skills_required") or []]
    matched = [s for s in req_sk if s in have]
    learn = [s for s in req_sk if s not in have and s in learning]
    missing = [s for s in req_sk if s not in have and s not in learning and not is_soft_skill(s)]
    add("skills_matched", min(12, scoring["skill_have"] * len(matched)),
        "has " + ", ".join(matched) if matched else "no required skill matched")
    add("skills_learning", min(6, scoring["skill_learning"] * len(learn)),
        "learning " + ", ".join(learn) if learn else "none being learned")
    add("skills_missing", max(-12, scoring["skill_missing"] * len(missing)),
        "needs " + ", ".join(missing) if missing else "no missing skill")

    # Proposal 2026-12-17-scout-fit-facts: fields of study
    fields = [f.strip() for f in facts.get("fields_of_study") or [] if (f or "").strip()]
    match_names = pb.get("fields_match") or []
    if not fields or not match_names:
        add("fields", 0, "fields of study not stated")
    else:
        hit = next((f for f in fields if any(whole_word(n, f) for n in match_names)), None)
        if hit:
            add("fields", scoring.get("field_match", 0), f"open to {hit}")
        else:
            add("fields", scoring.get("field_mismatch", -35), "for " + ", ".join(fields[:3]) + " students")

    year_txt = f"year {year}" if year is not None else "year unknown"
    if elig == "eligible":
        add("eligibility", scoring["elig_eligible"], f"eligible ({facts.get('year_requirement')}, {year_txt})")
    elif elig == "unclear":
        add("eligibility", scoring["elig_unclear"], "year requirement not stated")
    else:
        add("eligibility", 0, f"not yet ({facts.get('year_requirement')}, {year_txt} at start)")

    if tim == "fits":
        add("timing", scoring["timing_fits"], f"fits {window}")
    elif tim == "clash":
        add("timing", scoring["timing_clash"], f"clashes with {window}" if window else "outside every availability window")
    else:
        add("timing", 0, "timing not checked for this kind" if tim is None else "timing unknown")

    add("pay", *pay_points(facts, scoring))
    add("location", *location_points(facts, record, pb, scoring))

    agency_detail = f"recruitment agency (by name: {company.strip()})" if by_name else "recruitment agency"
    add("poster", scoring["agency_penalty"] if is_agency and poster_policy == "penalise" else 0,
        agency_detail if is_agency else (facts.get("poster") or "poster unknown"))
    if preferred:
        add("company", scoring["company_prefer"], f"preferred company ({preferred})")
    elif company_missing(company):
        add("company", scoring["company_missing"], "company not stated")
    else:
        add("company", scoring["company_unrecognised"], f"company not on the preferred list ({company.strip()})")
    trusted = [s.get("source_id") for s in record.get("sources") or []
               if s.get("source_id") in (rules.get("trusted_sources") or [])]
    add("source_trust", scoring["trust_bonus"] if trusted else 0,
        f"trusted source ({trusted[0]})" if trusted else "source not on the trusted list")
    one_weak = len(weak) == 1 and not strong
    add("weak_red_flag", scoring["weak_flag"] if one_weak else 0,
        f"red flag: {weak[0]}" if one_weak else "no single weak red flag")
    preview = record.get("has_full_text") is False
    add("preview_only", scoring["preview_only"] if preview else 0,
        "preview only" if preview else "full text")
    checked = (record.get("deepcheck") or {}).get("still_open") == "yes"
    add("deep_check", scoring["deepcheck_verified"] if checked else 0,
        "deep check: still open" if checked else "not deep-checked")
    add("learned", *learned_points(record, learned))

    raw_score = 50 + sum(c["points"] for c in comps)
    score = max(0, min(100, raw_score))
    top = sorted([c for c in comps if c["points"]], key=lambda c: -abs(c["points"]))[:3]
    reasons = [f"{c['points']:+d} {c['detail']}" for c in top]

    if blocks:
        verdict = "blocked"
        flags += ["blocked: " + b for b in blocks]
    elif quarantine:
        verdict = "quarantine"
        flags += ["quarantine: " + q for q in quarantine]
    else:
        verdict = elig
    if tim:
        flags.append(f"timing:{tim}")
    flags.append(f"eligibility:{elig}")
    return {"verdict": verdict, "score": score, "raw_score": raw_score, "components": comps,
            "reasons": reasons, "flags": flags}


def eligibility_of(result):
    for f in result.get("flags") or []:
        if f.startswith("eligibility:"):
            return f.split(":", 1)[1]
    return None


def why_cell(result, facts):
    """The table's Why cell: the three reasons joined by '; ', followed
    by the eligibility quote when there is one."""
    parts = list(result.get("reasons") or [])
    facts = facts or {}
    if facts.get("year_requirement") not in (None, "not_stated") and facts.get("year_quote"):
        parts.append(f'"{facts["year_quote"]}"')
    return "; ".join(parts)

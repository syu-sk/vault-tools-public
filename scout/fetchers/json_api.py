"""
L0 fetcher — json_api. Hits a JSON endpoint and returns raw items via a
small per-source field mapping, so one module serves any 'json_api' row in
sources.md, not just MyCareersFuture. Structured fields the source already
labels (title, company) are read directly here — never paid for with an
LLM call (proposal §4.3).

MyCareersFuture mapping — VERIFIED LIVE 2026-09-14, on the user's Mac
(Claude's own shells still have no network route to confirm this; per §2/
§11.3, verification always has to happen on-device). The endpoint this
module shipped with at Phase 1 (`GET https://api1.mycareersfuture.sg/v2/
jobs?...`, sourced from a third-party GitHub reference as of 8 Sep 2026)
was simply wrong — that host doesn't resolve at all (DNS failure, not a
403/404). The real, live API:

    POST https://api.mycareersfuture.gov.sg/v2/search?limit=<n>&page=<n>
    Body: {"search": "<query>"}
    Header: Content-Type: application/json

Two things caught only by testing the real response, not by reading a
third-party reference:
  - `limit`/`page` must be in the URL's query string, not the POST body —
    a body-supplied limit/page is silently ignored (confirmed: a request
    with `{"search": "internship", "limit": 5, "page": 0}` in the body
    came back with the default limit=20, per its own `_links.self.href`).
  - Each result's real, canonical listing URL is `metadata.jobDetailsUrl`
    (a full slugged mycareersfuture.gov.sg/job/... URL) — Phase 1's code
    never saw this field (it wasn't in the third-party reference used) and
    instead constructed `mycareersfuture.gov.sg/job/<uuid>`, which is NOT
    a valid job URL on the real site. url_builder below now prefers
    jobDetailsUrl and only falls back to the constructed pattern if it's
    ever absent from a result.

sources.md's Target cell keeps the human-readable `?search=...&limit=...
&page=...` shape from Phase 1 for readability and backward compatibility
— fetch() below (via `method: "post_search"` in FIELD_MAPS) pulls `search`
back out of the URL and sends it as the POST body itself, leaving
limit/page in the URL where the API actually wants them. See
_split_search_param().

Known gap, partially closed 2026-09-14: MyCareersFuture's /v2/search
response has no description field (confirmed against a full, un-truncated
single-result response) — only title, company, salary, employment types,
categories, skills, and a coarse district-level location. There's still no
closing/deadline field anywhere on this source, full stop — that part
remains a real ceiling. But there IS a separate, real details endpoint,
found the same day the user asked whether the description was recoverable
some other way:

    GET https://api.mycareersfuture.gov.sg/v2/jobs/<uuid>

— confirmed live (the user curled the same job's uuid from the search result
above and got back its full `description` field, HTML-formatted). This is
NOT called from fetch() above, deliberately: fetch() runs once per source
per cadence and returns every result (up to `limit`, e.g. 100) — calling
the details endpoint for all of them every 6h would be ~100 extra requests
a cycle against an unofficial government API for descriptions that mostly
never reach an LLM call anyway (rules.md's budget caps already only send a
fraction of fetched records to enrichment). Also, per proposal §4.0, L3
(llm.py) is not allowed to fetch on its own — enrichment has to stay a
pure function.

So `enrich_details()` below is a separate step, called by scout.py right
before `llm.enrich()`, ONLY on that run's already budget-capped backlog —
never on every record fetch() returns. It finds each backlog record's
MyCareersFuture uuid from the URL already stored in its `sources[]` entry
(no schema change needed — both `metadata.jobDetailsUrl` and the
constructed fallback URL end in the bare 32-hex-char uuid), fetches that
job's full detail record, strips the description's HTML, and APPENDS it
to whatever raw_text already holds (never replaces — see below, fetch()
now builds real structured context into raw_text too, and losing that
would be a regression). A failed detail fetch (network error, 404,
unexpected shape) just leaves that one record's raw_text as fetch() built
it — never fails the run. Note: since a record whose LLM call itself
later fails (llm_pass stays None) can be re-selected into a future run's
backlog, its details may get re-fetched more than once across retries —
accepted as a minor inefficiency rather than added complexity (an
'already fetched' flag would need its own schema field for a rare case).

Second thing the details endpoint turned out to carry, found 14 Sep 2026
when the user pulled a fuller field list and asked which were worth using:
`expiresAt` — a real, structured application deadline. This directly
narrows what used to be documented as a hard ceiling ('this source can
never have a deadline') — it still can't for listings that never set one
(our own sample job had `expiresAt: null`, `postedAt: null`, `viewCount:
null`, `applicationCount: null`, `vacancies: null`, `salaryCurrency: null`
— apparently optional/rarely populated fields on real postings), but when
it IS set, it's ground truth, more reliable than asking an LLM to infer a
date from prose. enrich_details() validates it with the same
util.validate_deadline() llm.py uses for the LLM's own deadline claims,
and stashes it as the internal-only `_known_deadline` key (stripped by
util.append_jsonl(), same convention as `_llm_error`); scout.py applies it
AFTER llm.enrich() runs, overriding whatever the LLM guessed — llm.py's
_validate_item() always sets `deadline` itself when a provider actually
ran, so setting it before enrich() would just get clobbered.

Also added 14 Sep 2026, from the SAME field-list review: `status` (an
Open/Closed marker present on both /v2/search results AND the details
endpoint) is now checked in fetch() itself — a non-Open result is dropped
before it ever becomes a record, so a stale/closed listing in
MyCareersFuture's own search index never shows up as a placeholder row.
And several fields ARE already present on every /v2/search result, for
free, no extra request needed — salary, position level, minimum years'
experience, employment types, categories, skills — so fetch() now builds
these into raw_text via a per-source `raw_text_builder`, immediately at
L0/L1 for every fetched item (not gated behind the LLM budget the way the
full prose description is), giving the sieve and the LLM real structured
signal instead of a bare title. Fields deliberately left out as low-value
for a student's internship search: employer UEN, vacancy count,
government scheme identifiers, view/application counts, salary currency
(always SGD here) — see the proposal's 14 Sep implementation log for the
full reasoning.

govtech_careersgov mapping — added 2026-09-16 after the user asked to assess
jobs.careers.gov.sg (Careers@Gov, Singapore's Public Service jobs portal --
public-sector only, not a general SG jobs board, confirmed and accepted
by the user before building). That site is a FRONTEND aggregating postings
from several different backend ATS platforms depending on which agency
posted the job: Greenhouse (confirmed for GovTech), Workable (confirmed
for at least one other agency), and an undisclosed internal OData/HRP
endpoint for the core ministries -- found via Singapore's own Open
Government Products team's public scraper repo (opengovsg/
careersgovsg-jobs-data), which keeps that last endpoint's real URL out
of its own open-source code entirely, a strong signal it isn't meant for
outside use. Scoped to GovTech only (the user's choice, given the added
complexity of mapping every agency to its own backend for the rest):

    GET https://boards-api.greenhouse.io/v1/boards/govtech/jobs?content=true

This is Greenhouse's own officially documented public API for job board
embeds (not reverse-engineered), confirmed live 2026-09-16 -- unlike
MyCareersFuture, content=true already returns each posting's full
description in the very same response, so this source needs no
DETAIL_FETCHERS entry / enrich_details() step at all. title/company_name
come back with stray leading/trailing whitespace on every sample seen
(a Greenhouse-board-config quirk, not a parsing bug) -- fetch() below now
strips both generically for every source, a no-op for MyCareersFuture's
already-clean fields. Greenhouse's board-api only ever lists currently-
open postings (closed ones simply drop off the response), so unlike
MyCareersFuture there's no status field to check. Ships Enabled: no in
sources.md pending the user's own live verification, same convention as
every prior source.
"""
import html
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import textstore
from util import http_get, http_post, validate_deadline

FULL_TEXT_CAP = 20000  # scout v2 §4.3


def _dig(obj, path):
    """Same dict-path walker as before, extended to also index into a list
    when a path segment is an int (needed for MyCareersFuture's
    address.districts[0].location — a real list in the live response, not
    something the old dict-only walker could reach). Out-of-range/missing
    at any step returns None rather than raising, same contract as
    before."""
    if path is None:
        return None
    if isinstance(path, str):
        return obj.get(path) if isinstance(obj, dict) else None
    cur = obj
    for key in path:
        if isinstance(key, int):
            if not isinstance(cur, list) or not (-len(cur) <= key < len(cur)):
                return None
            cur = cur[key]
        elif isinstance(cur, dict):
            cur = cur.get(key)
        else:
            return None
    return cur


def _mcf_url(item, uid):
    real_url = _dig(item, ("metadata", "jobDetailsUrl"))
    if real_url:
        return real_url
    return f"https://www.mycareersfuture.gov.sg/job/{uid}" if uid else None


def _join_list_field(item, path, key):
    """MyCareersFuture represents position levels / employment types /
    categories / skills all the same way: a list of dicts, one field of
    interest per dict (e.g. {"id": 10, "position": "Junior Executive"}).
    Joins whichever of those are present into 'A, B, C'; '' if the path is
    missing, empty, or not a list — never raises on a malformed shape."""
    values = _dig(item, path)
    if not isinstance(values, list):
        return ""
    names = [v.get(key) for v in values if isinstance(v, dict) and v.get(key)]
    return ", ".join(names)


def _mcf_salary_text(item):
    """'$2,400-$3,200 Monthly', or None if the posting hides/omits salary
    (isHideSalary is a real field on some listings — a missing salary
    object is expected, not a parsing failure)."""
    salary = _dig(item, ("salary",))
    if not isinstance(salary, dict):
        return None
    lo, hi = salary.get("minimum"), salary.get("maximum")
    kind = _dig(salary, ("type", "salaryType")) or ""
    if lo is None and hi is None:
        return None
    if lo is not None and hi is not None and lo != hi:
        return f"${lo:,}-${hi:,} {kind}".strip()
    return f"${(lo if lo is not None else hi):,} {kind}".strip()


def _mcf_raw_text(item, title):
    """Builds richer context than a bare title, from fields already present
    on every /v2/search result — no extra request needed (contrast with
    enrich_details() below, which needs a per-job fetch for the full prose
    description). Order matters: title and these compact facts come FIRST,
    so if enrich_details() later appends a long description and the whole
    thing gets capped, it's the description's tail that's lost, never the
    structured facts."""
    lines = [title or ""]
    levels = _join_list_field(item, ("positionLevels",), "position")
    if levels:
        lines.append(f"Level: {levels}")
    emp_types = _join_list_field(item, ("employmentTypes",), "employmentType")
    if emp_types:
        lines.append(f"Type: {emp_types}")
    min_exp = _dig(item, ("minimumYearsExperience",))
    if isinstance(min_exp, int):
        lines.append(f"Min experience: {min_exp} yr(s)")
    salary_text = _mcf_salary_text(item)
    if salary_text:
        lines.append(f"Salary: {salary_text}")
    categories = _join_list_field(item, ("categories",), "category")
    if categories:
        lines.append(f"Categories: {categories}")
    skills = _join_list_field(item, ("skills",), "skill")
    if skills:
        lines.append(f"Skills: {skills}")
    return "\n".join(lines)


def _gh_metadata_value(item, name):
    """Greenhouse's per-board custom fields all key off a numeric id, but
    each entry also carries a stable, board-defined 'name' string -- more
    resilient to reuse than the id, which is board-specific and would
    silently break if GovTech's Careers@Gov board config ever adds/removes
    a field. Returns the field's raw 'value' (a string, list, or dict
    depending on value_type), or None if that name isn't present.
    Greenhouse's 'metadata' is a flat list of {id, name, value, value_type}
    dicts, not directly reachable by _dig()'s path walker."""
    entries = _dig(item, ("metadata",))
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if isinstance(entry, dict) and entry.get("name") == name:
            return entry.get("value")
    return None


def _gh_raw_text(item, title):
    """Builds richer context from GovTech's Careers@Gov-specific metadata
    fields (job function, employment type, experience level, a human
    one-liner) plus the full HTML-stripped job description. Unlike
    MyCareersFuture, the board is queried with content=true, so the
    complete posting -- including its description -- is already present
    on this very item; no separate details endpoint/enrich_details() step
    is needed for this source at all.

    A real application_deadline, when the board sets one, is surfaced as
    a plain text line rather than given its own known-deadline pipeline
    stage (contrast MyCareersFuture's enrich_details()/_known_deadline):
    the LLM already reliably extracts an explicitly-stated deadline from
    free text for every other source, and this field was null on every
    sample posting seen while building this fetcher -- a dedicated
    mechanism isn't justified yet. Deliberately left this way, same spirit
    as the JobStreet no_link gap being flagged rather than solved
    speculatively; see sources.md's Notes for this row."""
    lines = [title or ""]
    one_liner = _gh_metadata_value(item, "Careers@Gov 1 Liner Job Description")
    if isinstance(one_liner, str) and one_liner.strip():
        lines.append(one_liner.strip())
    job_function = _gh_metadata_value(item, "Careers@Gov Job Function")
    if isinstance(job_function, str) and job_function.strip():
        lines.append(f"Function: {job_function.strip()}")
    emp_type = _gh_metadata_value(item, "Careers@Gov Employment Type")
    if isinstance(emp_type, str) and emp_type.strip():
        lines.append(f"Type: {emp_type.strip()}")
    exp_level = _gh_metadata_value(item, "Careers@Gov Experience Level")
    if isinstance(exp_level, list) and exp_level:
        lines.append(f"Experience level: {', '.join(str(v) for v in exp_level)}")
    deadline = _dig(item, ("application_deadline",))
    if isinstance(deadline, str) and deadline.strip():
        lines.append(f"Application deadline: {deadline.strip()}")
    description = _html_to_text(_dig(item, ("content",)))
    if description:
        lines.append(description)
    return "\n".join(lines)


FIELD_MAPS = {
    "mycareersfuture": {
        "method": "post_search",
        "results_path": ("results",),
        "title": "title",
        "company": ("postedCompany", "name"),
        "location": ("address", "districts", 0, "location"),
        "id_path": "uuid",
        "url_builder": _mcf_url,
        "status_path": ("status", "jobStatus"),
        "raw_text_builder": _mcf_raw_text,
    },
    "govtech_careersgov": {
        # GovTech's board on Greenhouse, reached via jobs.careers.gov.sg's
        # own aggregation -- see this module's own docstring above (the
        # 'govtech_careersgov mapping' section) for the full story on
        # why this is ONE agency's postings, not all of Careers@Gov.
        "method": "get",
        "results_path": ("jobs",),
        "title": "title",
        "company": "company_name",
        "location": ("location", "name"),
        "id_path": "id",
        "url_builder": lambda item, uid: item.get("absolute_url"),
        "status_path": None,  # Greenhouse's board-api only ever lists open postings
        "raw_text_builder": _gh_raw_text,
    },
}

DEFAULT_MAP = {
    "method": "get",
    "results_path": (),
    "title": "title",
    "company": "company",
    "location": "location",
    "id_path": None,
    "url_builder": lambda item, uid: item.get("url"),
    "status_path": None,
    "raw_text_builder": None,
}


def _split_search_param(url):
    """For method='post_search' sources: pulls the 'search' query param out
    of sources.md's Target URL, returning (url_without_search,
    search_value) — 'search' goes in the POST body instead, everything
    else (limit, page, ...) stays in the URL's query string exactly as
    written. A Target with no 'search' param at all just yields an empty
    search string (matches everything) rather than erroring — an empty
    query is a valid, if broad, MyCareersFuture search."""
    parts = urlsplit(url)
    params = parse_qsl(parts.query, keep_blank_values=True)
    remaining = [(k, v) for k, v in params if k != "search"]
    search_values = [v for k, v in params if k == "search"]
    search = search_values[0] if search_values else ""
    new_query = urlencode(remaining)
    new_url = urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))
    return new_url, search


def fetch(source_id, target, _fetch_fn=None):
    """target: the full endpoint URL including query params (sources.md's
    Target cell). _fetch_fn: test injection point, callable(url) -> bytes
    — for a 'post_search' source this is called with the already-
    search-stripped URL, standing in for whatever real request (GET or
    POST) would have gone out; production callers never pass this
    (defaults route through util.http_get/http_post, neither of which has
    a route out of any Claude shell — real use only works on the user's Mac).

    Returns raw item dicts: {source_id, raw_title, raw_text, url, company,
    location, fetched_at}. fetched_at is left None here — normalize.py
    fills it in with now_iso() when absent, since a batch fetch doesn't
    have a distinct per-item timestamp worth inventing. A result whose
    field_map has a status_path and that path's value isn't 'open'
    (case-insensitive) is skipped entirely — never becomes a record at
    all, so a stale/closed listing in the source's own search index never
    shows up as a placeholder row (added 14 Sep 2026 for mycareersfuture).
    """
    field_map = FIELD_MAPS.get(source_id, DEFAULT_MAP)
    method = field_map.get("method", "get")

    if method == "post_search":
        url, search = _split_search_param(target)
        body = json.dumps({"search": search}).encode()
        headers = {"Content-Type": "application/json"}
        getter = _fetch_fn or (lambda u: http_post(u, body, headers=headers))
        raw = getter(url)
    else:
        getter = _fetch_fn or http_get
        raw = getter(target)

    data = json.loads(raw)

    results = _dig(data, field_map["results_path"]) if field_map["results_path"] else data
    if not isinstance(results, list):
        results = []

    status_path = field_map.get("status_path")
    raw_text_builder = field_map.get("raw_text_builder")

    items = []
    for item in results:
        if status_path:
            status_val = _dig(item, status_path)
            if isinstance(status_val, str) and status_val.strip().lower() != "open":
                continue
        title = _dig(item, field_map["title"])
        if isinstance(title, str):
            title = title.strip()
        company = _dig(item, field_map["company"])
        if isinstance(company, str):
            company = company.strip()
        location = _dig(item, field_map["location"])
        uid = _dig(item, field_map["id_path"])
        url = field_map["url_builder"](item, uid)
        raw_text = raw_text_builder(item, title) if raw_text_builder else (title or "")
        items.append({
            "source_id": source_id,
            "raw_title": title or "",
            "raw_text": raw_text[:1200],
            # scout v2 §4.3: the untruncated raw_text_builder output
            "full_text": raw_text[:FULL_TEXT_CAP],
            "url": url,
            "company": company,
            "location": location,
            "fetched_at": None,
        })
    return items


# --------------------------------------------------------- detail backfill

_MCF_UUID_RE = re.compile(r"([0-9a-f]{32})(?:[/?#]|$)")

DETAIL_FETCHERS = {
    "mycareersfuture": {
        "detail_url": lambda uid: f"https://api.mycareersfuture.gov.sg/v2/jobs/{uid}",
        "description_path": "description",
        "deadline_path": "expiresAt",
    },
}

RAW_TEXT_CAP_WITH_DESCRIPTION = 2000  # generous vs. normalize.py's 1200 title-only
# cap — a real description is worth the extra LLM prompt tokens; still bounded so
# one verbose posting can't blow up a batch's prompt size. Structured facts from
# fetch()'s raw_text_builder are always first, so a cap only ever truncates the
# (lower-priority, already-somewhat-redundant) tail of the appended description.


def _mcf_uuid_from_url(url):
    """Both real URL shapes a mycareersfuture record's `sources[]` entry
    can hold end in the bare 32-hex-char uuid: the real
    metadata.jobDetailsUrl ('.../sales-executive-internship-...-46c51c...')
    and the constructed fallback ('.../job/46c51c...') used when
    jobDetailsUrl was ever absent. Deliberately reads this back out of the
    already-stored url rather than adding a new schema field for it."""
    if not url:
        return None
    m = _MCF_UUID_RE.search(url)
    return m.group(1) if m else None


def _html_to_text(raw_html):
    """Good-enough HTML->text for a job description: strip tags, unescape
    entities, collapse whitespace. Not a general HTML parser (no bs4
    dependency for one field) — descriptions here are simple <p>/<br>/list
    markup, per the real sample this was built against, not arbitrary
    third-party HTML."""
    if not isinstance(raw_html, str) or not raw_html:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw_html)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def enrich_details(records, _fetch_fn=None):
    """Mutates each record in `records` IN PLACE — safe because scout.py's
    backlog is the same dict objects held in existing_by_key, same
    convention scout.py already relies on elsewhere. Returns nothing.

    For each record with a source this module knows a details endpoint
    for (currently just mycareersfuture) and a uuid recoverable from its
    stored source url: GETs that job's full detail record and
      - APPENDS its HTML-stripped description to whatever raw_text
        already holds (never replaces it — fetch()'s raw_text_builder
        already put real structured facts there; losing those would be a
        regression), capped at RAW_TEXT_CAP_WITH_DESCRIPTION chars;
      - if the detail record has a valid (parseable, still-future)
        expiresAt, stashes it as the internal-only `_known_deadline` key
        (stripped by util.append_jsonl() before it ever reaches a vault
        file, same convention as `_llm_error`). scout.py applies this
        AFTER llm.enrich() runs and overrides whatever the LLM guessed —
        llm.py's _validate_item() unconditionally sets `deadline` itself
        whenever a real provider ran, so setting it here first would just
        get clobbered.
    Any other record — no matching source, no recoverable uuid, a
    failed/malformed fetch — is left exactly as-is; this function never
    raises and never drops a record, it only ever gets to add signal,
    never to break the run.

    _fetch_fn: test injection point, callable(detail_url) -> bytes.
    Production callers never pass this (defaults to util.http_get, which
    has no route out of any Claude shell — real use only works on the user's
    Mac, same caveat as every other network call in this module)."""
    getter = _fetch_fn or http_get
    for rec in records:
        sources = rec.get("sources") or []
        entry = next((s for s in sources if s.get("source_id") in DETAIL_FETCHERS), None)
        if entry is None:
            continue
        spec = DETAIL_FETCHERS[entry["source_id"]]
        uid = _mcf_uuid_from_url(entry.get("url"))
        if not uid:
            continue
        try:
            raw = getter(spec["detail_url"](uid))
            data = json.loads(raw)
        except Exception:
            continue

        text = _html_to_text(_dig(data, spec["description_path"]))
        if text:
            # scout v2 §4.3: append the description to the stored full
            # text (cap 20,000; RAW_TEXT_CAP_WITH_DESCRIPTION no longer
            # applies to it). Skipped when it is already there, since the
            # v1 step and the v2 step can both fetch the same record.
            stored = textstore.get(rec.get("id")) or rec.get("raw_text", "")
            if text not in stored:
                full = f"{stored}\n\nFull description:\n{text}"
                textstore.put(rec.get("id"), full[:FULL_TEXT_CAP])
            combined = f"{rec.get('raw_text', '')}\n\nFull description:\n{text}"
            rec["raw_text"] = combined[:RAW_TEXT_CAP_WITH_DESCRIPTION]

        known_deadline = validate_deadline(_dig(data, spec["deadline_path"]))
        if known_deadline:
            rec["_known_deadline"] = known_deadline

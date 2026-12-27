"""Dashboard v2, Phase 1 to Phase 3 tests (and the follow-up after Scout Phase 4) (proposal 2026-11-16-dashboard-v2, §4.6, §4.11). Run from run_tests.py.

Python: schema-2 keys against fixtures, the design-token rules. Server: each rejection rule in §4.2,
each applier mapping with the commands mocked, the rebuild rate limit, loopback-only binding.
The browser checks are in browser_check_home.py (needs Playwright; not part of this suite).
"""
from __future__ import annotations

import datetime as _dt
import http.client
import json
import re
import shutil
import tempfile
import threading
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
DASH_DIR = TESTS_DIR.parent
V2 = TESTS_DIR / "fixtures" / "v2"
APP = DASH_DIR / "app"

import schema2  # noqa: E402
import build  # noqa: E402
import week as week_mod  # noqa: E402
import apply_inbox  # noqa: E402
import serve  # noqa: E402
from parsers import schedule  # noqa: E402
from parsers import notes as notes_mod  # noqa: E402
from parsers import emails as emails_mod  # noqa: E402

SGT = schema2.SGT
WINDOW = ("08:00", "22:00")
CHECK = None


def check(name, cond, detail=""):
    CHECK(name, bool(cond), detail)


# ---------------------------------------------------------------------------
# Fixture runner: replaces the subprocess calls to ledger_cli.py and intake_cli.py
# ---------------------------------------------------------------------------

DEFAULT_OUTPUT = {"agenda": "[]", "changes": '{"applied": [], "held": [], "undone": []}', "unreadable": "[]"}


def fixture_runner(script, args):
    """Reads <vault>/_cli/<command>.json; an empty answer when the fixture has none."""
    root = Path(args[args.index("--vault-root") + 1]) if "--vault-root" in args else None
    cmd = next(a for a in args if a in DEFAULT_OUTPUT)
    path = root / "_cli" / f"{cmd}.json" if root else None
    if path and path.exists():
        return 0, path.read_text(encoding="utf-8"), ""
    return 0, DEFAULT_OUTPUT[cmd], ""


def at(date, hhmm="08:00"):
    return _dt.datetime.fromisoformat(f"{date}T{hhmm}:00+08:00")


def fixture(date, hhmm="08:00"):
    root = V2 / date
    cal, _ = schedule.parse_academic_calendar(root / "Schedule" / "Academic Calendar.md")
    data, warnings = schema2.build_schema2(root, at(date, hhmm), cal, WINDOW, runner=fixture_runner)
    return data, warnings


def entry(**kw):
    e = {"id": "94f431772f0b", "kind": "deadline", "module": None, "title": "x", "start": None, "end": None,
         "venue": None, "status": "active", "obligation": "required", "source_type": "email",
         "unknowns": [], "facts_count": 0}
    e.update(kw)
    return e


def agenda_of(*pairs):
    days = {}
    for date, e in pairs:
        days.setdefault(date, []).append(e)
    return schema2.build_agenda([{"date": d, "period": "Reading", "week": None, "entries": es}
                                 for d, es in sorted(days.items())], {})


# ---------------------------------------------------------------------------
# Python: data keys
# ---------------------------------------------------------------------------

def test_schema2_keys_present():
    data, _ = build.build_data(TESTS_DIR / "fixtures", at("2026-09-19", "22:00"), runner=fixture_runner)
    phase1 = ("schema", "generated_at", "period", "now", "needs_you", "agenda", "changes",
              "modules", "opportunities", "health", "latest_brief", "config", "warnings")
    removed = ("assignments", "events", "classes", "calendar", "week_plan", "vault_freshness")  # gone at the cutover
    missing = [k for k in phase1 if k not in data]
    check("test_schema2_keys_present", not missing and data["schema"] == 2 and not any(k in data for k in removed),
          f"missing {missing}, keys {sorted(data)}")
    p = data["period"]
    check("test_schema2_period_shape", set(p) == {"name", "week", "starts", "ends", "next"}, p)
    json.dumps(data)


def test_period_for_each_calendar_period():
    D = _dt.date
    rows = [
        {"week": 0, "period": "Orientation", "start": D(2026, 8, 3), "end": D(2026, 8, 8)},
        {"week": 1, "period": "Instructional", "start": D(2026, 8, 10), "end": D(2026, 8, 14)},
        {"week": 2, "period": "Instructional", "start": D(2026, 8, 17), "end": D(2026, 8, 21)},
        {"week": None, "period": "Recess", "start": D(2026, 9, 19), "end": D(2026, 9, 27)},
        {"week": None, "period": "Reading", "start": D(2026, 11, 14), "end": D(2026, 11, 20)},
        {"week": None, "period": "Examination", "start": D(2026, 11, 21), "end": D(2026, 12, 5)},
        {"week": None, "period": "Vacation", "start": D(2026, 12, 6), "end": D(2027, 1, 10)},
    ]
    cases = [(D(2026, 8, 5), "vacation", None), (D(2026, 8, 12), "teaching", 1), (D(2026, 8, 15), "teaching", 1),
             (D(2026, 9, 20), "recess", None), (D(2026, 11, 17), "reading", None),
             (D(2026, 11, 25), "exam", None), (D(2026, 12, 8), "vacation", None)]
    bad = []
    for day, name, wk in cases:
        w = []
        p = schema2.build_period(rows, day, w)
        if p["name"] != name or p["week"] != wk or w:
            bad.append((day.isoformat(), p, w))
    check("test_period_for_each_calendar_period", not bad, bad)
    w = []
    p = schema2.build_period(rows, D(2026, 11, 17), w)
    check("test_period_next_boundary", p["ends"] == "2026-11-20" and p["next"] == {"name": "exam", "starts": "2026-11-21"}, p)
    w = []
    p = schema2.build_period(rows, D(2027, 2, 1), w)
    check("test_period_outside_calendar_warns", p["name"] == "vacation" and len(w) == 1, (p, w))


def test_now_orders_exams_before_deadlines():
    ag = agenda_of(("2026-11-15", entry(id="aaaaaaaaaaa1", kind="deadline", title="Report", start="23:59")),
                   ("2026-11-26", entry(id="aaaaaaaaaaa2", kind="exam", title="Final", start="09:00", end="11:00")),
                   ("2026-11-24", entry(id="aaaaaaaaaaa3", kind="exam", title="Other final", start="17:00")))
    now = schema2.build_now(ag, {"name": "reading"}, None, at("2026-11-14"), WINDOW)
    kinds = [(c["kind"], c["item_id"]) for c in now]
    check("test_now_orders_exams_before_deadlines",
          kinds == [("exam", "aaaaaaaaaaa3"), ("exam", "aaaaaaaaaaa2"), ("deadline", "aaaaaaaaaaa1")], kinds)


def test_now_limits_to_four():
    pairs = [(f"2026-11-{15 + i}", entry(id=f"bbbbbbbbbbb{i}", kind="deadline", title=f"D{i}")) for i in range(6)]
    pairs.append(("2026-12-20", entry(id="bbbbbbbbbbbf", kind="deadline", title="too far")))
    now = schema2.build_now(agenda_of(*pairs), {"name": "teaching"}, None, at("2026-11-14"), WINDOW)
    check("test_now_limits_to_four", len(now) == 4 and now[0]["title"] == "D0", [c["title"] for c in now])
    skip = agenda_of(("2026-11-15", entry(kind="deadline", submitted=True)),
                     ("2026-11-15", entry(kind="deadline", obligation="optional")),
                     ("2026-11-15", entry(kind="deadline", status="cancelled")))
    check("test_now_skips_submitted_optional_cancelled",
          schema2.build_now(skip, {"name": "teaching"}, None, at("2026-11-14"), WINDOW) == [])


def test_now_first_card_14_nov():
    data, warnings = fixture("2026-11-14")
    first = data["now"][0] if data["now"] else {}
    check("test_now_first_card_14_nov_is_cs1001a_practical_exam",
          first.get("kind") == "exam" and first.get("title") == "CS1001A Practical Exam" and not warnings,
          (first, warnings))
    check("test_now_free_hours_before_present", isinstance(first.get("free_hours_before"), float), first)


def test_now_vacation_cards():
    board = json.loads((V2 / "2026-11-14" / "Sync" / "Opportunities" / "board.json").read_text())
    now = schema2.build_now([], {"name": "vacation"}, board, at("2026-12-08"), WINDOW, "2027-01-12")
    kinds = [c["kind"] for c in now]
    check("test_now_vacation_opportunities_then_semester",
          kinds == ["opportunity", "semester_start"] and now[0]["posting_id"] == "79853c67423b6ab7"
          and now[1]["date"] == "2027-01-12", now)
    now = schema2.build_now([], {"name": "vacation"}, None, at("2026-12-08"), WINDOW, None)
    check("test_now_vacation_semester_unknown", now and now[-1]["unknowns"] == ["date"], now)


def test_now_opportunity_link_http_only():
    # audit 12 Dec 2026: a job-board link reaches a clickable card only if it is http(s)
    board = {"items": [
        {"id": "a1", "dest": "opportunities", "role": "R1", "link": "javascript:alert(1)", "facts": {"deadline": "2026-12-20"}},
        {"id": "a2", "dest": "opportunities", "role": "R2", "link": " https://example.com/job ", "facts": {"deadline": "2026-12-21"}}]}
    now = schema2.build_now([], {"name": "vacation"}, board, at("2026-12-08"), WINDOW, "2027-01-12")
    links = {c["posting_id"]: c["link"] for c in now if c["kind"] == "opportunity"}
    page = (APP / "js" / "pages" / "home.js").read_text(encoding="utf-8")
    check("test_now_opportunity_link_http_only",
          links == {"a1": None, "a2": "https://example.com/job"}
          and "href: safeHref(c.link)" in page and "c.link || null" not in page, (links,))


def test_needs_you_question():
    data, _ = fixture("2026-11-09")
    qs = [n for n in data["needs_you"] if n["type"] == "question"]
    check("test_needs_you_question",
          [q["question_id"] for q in qs] == ["q4ff2a29"] and qs[0]["can_always"] is True, qs)
    data, _ = fixture("2026-11-14")
    qs = [n for n in data["needs_you"] if n["type"] == "question"]
    check("test_needs_you_question_without_template", len(qs) == 1 and qs[0]["can_always"] is False, qs)


def test_needs_you_confirm_done_window():
    now = at("2026-11-17", "09:00")
    ag = agenda_of(
        ("2026-11-15", entry(id="ccccccccccc1", title="in window")),
        ("2026-11-14", entry(id="ccccccccccc2", title="three days ago", kind="assessment")),
        ("2026-11-13", entry(id="ccccccccccc3", title="four days ago")),
        ("2026-11-15", entry(id="ccccccccccc4", title="submitted", submitted=True)),
        ("2026-11-15", entry(id="ccccccccccc5", title="canvas only", source_type="canvas", submitted=False)),
        ("2026-11-15", entry(id="ccccccccccc6", title="done already", status="done")),
        ("2026-11-15", entry(id="ccccccccccc7", title="optional", obligation="optional")),
        ("2026-11-17", entry(id="ccccccccccc8", title="due later today", start="23:00")),
        ("2026-11-17", entry(id="ccccccccccc9", title="due earlier today", start="08:00")),
        ("2026-11-16", entry(id="cccccccccc10", title="an event", kind="event")),
    )
    got = sorted(n["item_id"] for n in schema2.build_needs_you(ag, [], [], None, now) if n["type"] == "confirm_done")
    check("test_needs_you_confirm_done_window", got == ["ccccccccccc1", "ccccccccccc2", "ccccccccccc9"], got)


def test_needs_you_unread_email():
    data, _ = fixture("2026-11-17", "07:02")
    mails = [n for n in data["needs_you"] if n["type"] == "unread_email"]
    check("test_needs_you_unread_email",
          len(mails) == 1 and mails[0]["header"] == "Registrar examinations notice"
          and mails[0]["from_name"] == "Office of the Registrar" and mails[0]["received"], mails)


def test_needs_you_unknown_and_verdict():
    ag = agenda_of(("2026-11-20", entry(id="ddddddddddd1", kind="exam", unknowns=["venue"])),
                   ("2026-12-20", entry(id="ddddddddddd2", kind="exam", unknowns=["venue"])))
    board = {"items": [{"id": "db75bcac9d7b74a8", "role": "Analyst", "company": "Co", "user_status": "new"},
                       {"id": "fe563ea3e121cdc5", "role": "Done", "company": "Co", "user_status": "to_apply"}],
             "shortlist": ["db75bcac9d7b74a8", "fe563ea3e121cdc5"]}
    got = schema2.build_needs_you(ag, [], [], board, at("2026-11-14"))
    unknown = [n["item_id"] for n in got if n["type"] == "unknown"]
    verdict = [n["posting_id"] for n in got if n["type"] == "verdict"]
    check("test_needs_you_unknown_within_14_days", unknown == ["ddddddddddd1"], unknown)
    check("test_needs_you_verdict_unanswered_shortlist", verdict == ["db75bcac9d7b74a8"], verdict)


def test_agenda_passthrough_keeps_cancelled():
    data, _ = fixture("2026-11-09")
    day = next(d for d in data["agenda"] if d["date"] == "2026-11-09")
    cancelled = {e["title"]: e for e in day["entries"] if e["status"] == "cancelled"}
    it1001 = cancelled.get("IT1001 Tutorial", {})
    raw = json.loads((V2 / "2026-11-09" / "_cli" / "agenda.json").read_text())
    raw_day = next(d for d in raw if d["date"] == "2026-11-09")
    check("test_agenda_passthrough_keeps_cancelled",
          {"BA1001 Tutorial", "IT1001 Tutorial"} <= set(cancelled)
          and it1001.get("reason") == "Holiday: Deepavali (observed)"
          and len(day["entries"]) == len(raw_day["entries"]) and day["period"] == "teaching"
          and day["calendar_period"] == "Instructional", cancelled.keys())
    check("test_agenda_window_past_14_next_60",
          data["agenda"][0]["date"] == "2026-10-26" and data["agenda"][-1]["date"] == "2027-01-08",
          (data["agenda"][0]["date"], data["agenda"][-1]["date"]))


def test_agenda_cli_arguments():
    calls = []

    def runner(script, args):
        calls.append((Path(script).name, list(args)))
        return fixture_runner(script, args)

    root = V2 / "2026-11-14"
    schema2.build_schema2(root, at("2026-11-14"), [], WINDOW, runner=runner)
    expected = [
        ("ledger_cli.py", ["--vault-root", str(root), "agenda", "--from=-14", "--to=+60", "--json"]),
        ("ledger_cli.py", ["--vault-root", str(root), "changes", "--since=-14d", "--json"]),
        ("intake_cli.py", ["--vault-root", str(root), "unreadable"]),
    ]
    check("test_agenda_cli_arguments", calls == expected, calls)


def test_tool_failure_is_a_warning():
    data, w = schema2.build_schema2(V2 / "2026-11-14", at("2026-11-14"), [], WINDOW,
                                    runner=lambda s, a: (2, "", "error: ledger busy"))
    check("test_tool_failure_is_a_warning", data["agenda"] == [] and len(w) >= 3 and "ledger busy" in w[0], w)


def test_missing_board_no_warning():
    tmp = Path(tempfile.mkdtemp(prefix="v2board-"))
    try:
        data, w = schema2.build_schema2(tmp, at("2026-12-08"), [], WINDOW, runner=fixture_runner)
        check("test_missing_board_no_warning", data["now"][-1]["kind"] == "semester_start"
              and not [x for x in w if "board" in x], w)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_changes_newest_first():
    data, _ = fixture("2026-11-14")
    ts = [c["ts"] for c in data["changes"]]
    check("test_changes_newest_first", ts == sorted(ts, reverse=True) and data["changes"][0]["source"]
          and data["changes"][0]["held"] is False, data["changes"])


def test_free_hours_between():
    committed = {"2026-11-14": [(14 * 60, 15 * 60 + 30)]}
    h = week_mod.free_hours_between(committed, at("2026-11-14", "08:00"), at("2026-11-14", "16:00"), WINDOW)
    check("test_free_hours_between", h == 6.5, h)
    ag = agenda_of(("2026-11-14", entry(kind="event", start="10:00")),
                   ("2026-11-14", entry(kind="class", start="12:00", end="13:00", status="cancelled")),
                   ("2026-11-14", entry(kind="event", start="15:00", end="16:00", obligation="optional")))
    check("test_committed_one_hour_default_and_cancelled_excluded",
          schema2.committed_intervals(ag) == {"2026-11-14": [(600, 660)]}, schema2.committed_intervals(ag))


def test_app_written_with_data():
    tmp = Path(tempfile.mkdtemp(prefix="v2app-"))
    try:
        p = build.write_app(tmp, {"schema": 2, "x": 1})
        app = tmp / "Dashboard" / "app"
        ok = (json.loads(p.read_text())["x"] == 1 and (app / "index.html").exists()
              and (app / "css" / "tokens.css").exists() and (app / "js" / "pages" / "home.js").exists())
        check("test_app_written_with_data", ok, sorted(str(x.relative_to(tmp)) for x in tmp.rglob("*")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Python: design tokens
# ---------------------------------------------------------------------------

def _block(css, selector):
    m = re.search(re.escape(selector) + r"\s*\{(.*?)\}", css, re.S)
    return dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*(#[0-9A-Fa-f]{6})\s*;", m.group(1))) if m else {}


def _luminance(hex_):
    rgb = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_token_contrast():
    css = (APP / "css" / "tokens.css").read_text()
    themes = {"light": _block(css, ":root"), "dark": _block(css, ':root[data-theme="dark"]')}
    fails, n = [], 0
    for theme, t in themes.items():
        for fg in ("--text", "--text-muted", "--accent", "--ok", "--warn", "--alert", "--info"):
            for bg in ("--surface", "--bg"):
                n += 1
                r = contrast(t[fg], t[bg])
                if r < 4.5:
                    fails.append(f"{theme} {fg} on {bg}: {r:.2f}")
        n += 1
        r = contrast(t["--accent-contrast"], t["--accent"])
        if r < 4.5:
            fails.append(f"{theme} --accent-contrast on --accent: {r:.2f}")
    check("test_token_contrast", not fails and n == 30, fails or n)
    # the system-dark block must match the switch's dark block
    media = re.search(r"prefers-color-scheme: dark\)\s*\{\s*:root:not\(\[data-theme=\"light\"\]\)\s*\{(.*?)\}", css, re.S)
    sys_dark = dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*(#[0-9A-Fa-f]{6})\s*;", media.group(1))) if media else {}
    check("test_token_dark_blocks_match", sys_dark == themes["dark"], set(sys_dark.items()) ^ set(themes["dark"].items()))


def _mix(colour, surface, share=0.12):
    a = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(surface[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join("%02x" % round(share * x + (1 - share) * y) for x, y in zip(a, b))


def test_pill_tint_contrast():
    """Status pills draw their colour on its 12% tint (§4.7); that text must meet 4.5:1 too (§4.5)."""
    css = (APP / "css" / "tokens.css").read_text()
    app_css = (APP / "css" / "app.css").read_text()
    fails = []
    for theme, sel in (("light", ":root"), ("dark", ':root[data-theme="dark"]')):
        t = _block(css, sel)
        for k in ("ok", "warn", "alert", "info"):
            r = contrast(t[f"--{k}"], _mix(t[f"--{k}"], t["--surface"]))
            if r < 4.5:
                fails.append(f"{theme} --{k} on its tint: {r:.2f}")
        r = contrast(t["--text"], _mix(t["--accent"], t["--surface"]))
        if r < 4.5:
            fails.append(f"{theme} --text on accent tint: {r:.2f}")
    uses = re.findall(r"background: var\(--accent-tint\); color: var\((--[a-z-]+)\)", app_css)
    check("test_pill_tint_contrast", not fails and uses and set(uses) == {"--text"}, (fails, uses))


COLOUR_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
NAMED_COLOUR_RE = re.compile(r":[^;]*\b(white|black|red|green|blue|gr[ae]y|orange|yellow|purple)\b")  # CSS values only
SIZE_RE = re.compile(r"(?<![\w-])\d*\.?\d+(px|rem|em|vh|vw|pt|ch|ex)\b")


def test_no_colour_literals_outside_tokens():
    found = []
    for path in sorted(APP.rglob("*")):
        if path.is_dir() or path.name == "tokens.css" or path.suffix not in (".css", ".js", ".html"):
            continue
        for i, line in enumerate(path.read_text().splitlines(), 1):
            code = line.split("//", 1)[0] if path.suffix == ".js" else line
            if path.suffix == ".css":
                code = re.sub(r"/\*.*?\*/", "", code)
            if COLOUR_RE.search(code) or (path.suffix == ".css" and NAMED_COLOUR_RE.search(code)):
                found.append(f"{path.relative_to(APP)}:{i}: colour")
            if path.suffix == ".css" and code.lstrip().startswith("@media"):
                continue  # a media query cannot read a custom property
            if path.suffix == ".js" and "viewBox" in code:
                continue
            if SIZE_RE.search(code):
                found.append(f"{path.relative_to(APP)}:{i}: size")
    check("test_no_colour_literals_outside_tokens", not found, found)


# ---------------------------------------------------------------------------
# Server and applier
# ---------------------------------------------------------------------------

class Srv:
    """A real serve.py server on an ephemeral loopback port, over a temp vault, with stub runners."""

    def __init__(self, clock=None):
        self.vault = Path(tempfile.mkdtemp(prefix="v2srv-"))
        app = self.vault / "Dashboard" / "app"
        app.mkdir(parents=True)
        (app / "index.html").write_text('<meta name="vault-token" content="__VAULT_TOKEN__">')
        (app / "data.json").write_text('{"generated_at": "2026-11-14T08:00:00+08:00"}')
        self.applier_calls, self.rebuild_calls = [], []
        self.state = serve.ServerState(self.vault, token="ab" * 16, applier_async=False,
                                       run_applier=lambda v: self.applier_calls.append(v),
                                       run_rebuild=lambda v: self.rebuild_calls.append(v) or 0,
                                       clock=clock or (lambda: 0.0))
        self._saved = (serve.ALLOWED_ORIGINS, serve.ALLOWED_HOSTS, serve.Handler.log_message)
        serve.Handler.log_message = lambda *a, **k: None  # keep the suite's output to PASS/FAIL lines
        self.httpd = serve.make_server(self.state, port=0)
        self.port = self.httpd.server_address[1]
        serve.ALLOWED_ORIGINS = (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}")
        serve.ALLOWED_HOSTS = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def request(self, method, path, body=None, headers=None, raw=None):
        h = {"Host": f"127.0.0.1:{self.port}", "Origin": f"http://127.0.0.1:{self.port}",
             "X-Vault-Token": "ab" * 16, "Content-Type": "application/json"}
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            conn.putheader(k, v)
        conn.putheader("Content-Length", str(len(data)))
        conn.endheaders()
        if data:
            conn.send(data)
        r = conn.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        conn.close()
        return out

    def inbox(self):
        p = apply_inbox.inbox_path(self.vault)
        return p.read_text().splitlines() if p.exists() else []

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        serve.ALLOWED_ORIGINS, serve.ALLOWED_HOSTS, serve.Handler.log_message = self._saved
        shutil.rmtree(self.vault, ignore_errors=True)


GOOD = {"type": "done", "item_id": "fe0ecbf008a8"}


def test_server_rejections():
    s = Srv()
    try:
        cases = {
            "test_rejects_missing_token": dict(body=GOOD, headers={"X-Vault-Token": None}),
            "test_rejects_wrong_token": dict(body=GOOD, headers={"X-Vault-Token": "cd" * 16}),
            "test_rejects_wrong_origin": dict(body=GOOD, headers={"Origin": "http://evil.example"}),
            "test_rejects_missing_origin": dict(body=GOOD, headers={"Origin": None}),
            "test_rejects_bad_host": dict(body=GOOD, headers={"Host": "evil.example:8765"}),
            "test_rejects_unknown_type": dict(body={"type": "exec", "cmd": "rm"}),
            "test_rejects_attempt_old_shape": dict(body={"type": "attempt", "card": "x"}),
            "test_rejects_oversize_body": dict(raw=json.dumps({"type": "note", "text": "x" * 5000}).encode()),
            "test_rejects_not_json": dict(raw=b"type=done"),
            "test_rejects_extra_field": dict(body={**GOOD, "path": "/etc/passwd"}),
        }
        for name, kw in cases.items():
            status, _, _ = s.request("POST", "/api/inbox", **kw)
            check(name, status == 400 and s.inbox() == [] and s.applier_calls == [], status)
        bad_fields = [
            {"type": "answer", "question_id": "q-ab12", "value": "yes"},
            {"type": "answer", "question_id": "q4ff2a29", "value": "maybe"},
            {"type": "answer", "question_id": "q4ff2a29\n", "value": "yes"},
            {"type": "answer", "question_id": "q4ff2a29", "value": "yes", "always": "true"},
            {"type": "done", "item_id": "0D18FAB05721"},
            {"type": "skip", "item_id": "0d18fab057"},
            {"type": "ack", "key": "Has Spaces"},
            {"type": "note", "text": "x" * 301},
            {"type": "note", "text": "\x00\x01  "},
            {"type": "verdict", "posting_id": "79853c67423b6ab7", "verdict": "maybe"},
            {"type": "verdict", "posting_id": "79853c67423b6ab7", "verdict": "no"},
            {"type": "verdict", "posting_id": "79853c67423b6ab7", "verdict": "no", "reason": "boring"},
            {"type": "done"},
        ]
        statuses = [s.request("POST", "/api/inbox", body=b)[0] for b in bad_fields]
        check("test_rejects_bad_field_pattern", statuses == [400] * len(bad_fields) and s.inbox() == [], statuses)
    finally:
        s.close()


def test_appends_valid_line():
    s = Srv()
    try:
        status, headers, body = s.request("POST", "/api/inbox", body={"type": "note", "text": "MA1001 consult\tFri 3pm"})
        status2, _, body2 = s.request("POST", "/api/inbox", body={"type": "answer", "question_id": "q4ff2a29", "value": "yes", "always": True})
        lines = [json.loads(x) for x in s.inbox()]
        check("test_appends_valid_line",
              status == 200 and json.loads(body)["line"] == 1 and json.loads(body2)["line"] == 2
              and lines[0]["type"] == "note" and lines[0]["text"] == "MA1001 consult Fri 3pm" and "ts" in lines[0]
              and lines[1]["always"] is True and len(s.applier_calls) == 2, (status, body, lines, s.applier_calls))
        check("test_inbox_response_headers",
              headers.get("Cache-Control") == "no-store" and headers.get("X-Content-Type-Options") == "nosniff"
              and headers.get("Content-Security-Policy") == serve.CSP, headers)
    finally:
        s.close()


def test_index_token_and_static():
    s = Srv()
    try:
        status, headers, body = s.request("GET", "/", headers={"Origin": None})
        check("test_index_has_token", status == 200 and ("ab" * 16).encode() in body and b"__VAULT_TOKEN__" not in body
              and headers.get("Cache-Control") == "no-store", (status, body[:80]))
        check("test_static_blocks_traversal", s.request("GET", "/../../etc/passwd")[0] == 404
              and s.request("GET", "/%2e%2e/secret")[0] == 404 and s.request("GET", "/.data.json.tmp")[0] == 404)
        status, _, body = s.request("GET", "/api/health")
        check("test_health", status == 200 and json.loads(body)["data_generated_at"] == "2026-11-14T08:00:00+08:00", body)
    finally:
        s.close()


def test_binds_loopback_only():
    s = Srv()
    try:
        import inspect
        params = inspect.signature(serve.make_server).parameters
        check("test_binds_loopback_only", s.httpd.server_address[0] == "127.0.0.1" and serve.HOST == "127.0.0.1"
              and serve.PORT == 8765 and "host" not in params, s.httpd.server_address)
    finally:
        s.close()


def test_rebuild_rate_limited():
    t = [100.0]
    s = Srv(clock=lambda: t[0])
    try:
        first = s.request("POST", "/api/rebuild", body={})[0]
        t[0] += 10
        second = s.request("POST", "/api/rebuild", body={})[0]
        t[0] += 25
        third = s.request("POST", "/api/rebuild", body={})[0]
        no_token = s.request("POST", "/api/rebuild", body={}, headers={"X-Vault-Token": None})[0]
        check("test_rebuild_rate_limited", (first, second, third, no_token) == (200, 429, 200, 400)
              and len(s.rebuild_calls) == 2, (first, second, third, no_token, s.rebuild_calls))
    finally:
        s.close()


class Applier:
    """A temp vault with inbox lines and a recording command runner."""

    def __init__(self, lines, rc=0):
        self.vault = Path(tempfile.mkdtemp(prefix="v2apply-"))
        p = apply_inbox.inbox_path(self.vault)
        p.parent.mkdir(parents=True)
        p.write_text("".join(json.dumps({"ts": "2026-11-14T08:00:00+08:00", **ln}) + "\n" for ln in lines))
        self.calls, self.rebuilds, self.rc = [], [], rc

    def run(self, argv):
        self.calls.append(argv)
        return self.rc, "ok" if self.rc == 0 else "error: no question"

    def apply(self):
        return apply_inbox.apply_pending(self.vault, run=self.run, rebuild=lambda v: self.rebuilds.append(v))

    def applied(self):
        return apply_inbox.read_applied(self.vault)

    def close(self):
        shutil.rmtree(self.vault, ignore_errors=True)


def _tail(argv):
    """The part after the script path, minus --vault-root <path>."""
    i = next(i for i, a in enumerate(argv) if a.endswith(".py"))
    rest = argv[i + 1:]
    if rest[:1] == ["--vault-root"]:
        rest = rest[2:]
    return Path(argv[i]).name, rest


def test_applier_mappings():
    cases = {
        "test_applier_answer": ({"type": "answer", "question_id": "q4ff2a29", "value": "yes", "always": True},
                                ("ledger_cli.py", ["answer", "q4ff2a29", "yes", "--always"])),
        "test_applier_answer_no": ({"type": "answer", "question_id": "q4ff2a29", "value": "no", "always": False},
                                   ("ledger_cli.py", ["answer", "q4ff2a29", "no"])),
        "test_applier_done": ({"type": "done", "item_id": "fe0ecbf008a8"}, ("ledger_cli.py", ["done", "fe0ecbf008a8"])),
        "test_applier_skip": ({"type": "skip", "item_id": "fe0ecbf008a8"}, ("ledger_cli.py", ["skip", "fe0ecbf008a8"])),
        "test_applier_ack": ({"type": "ack", "key": "unread:abc.1"}, ("ledger_cli.py", ["ack", "unread:abc.1"])),
    }
    for name, (line, want) in cases.items():
        a = Applier([line])
        try:
            res = a.apply()
            got = _tail(a.calls[0]) if a.calls else None
            vault_ok = a.calls and a.calls[0][a.calls[0].index("--vault-root") + 1] == str(a.vault)
            check(name, got == want and vault_ok and res[0][1] and a.applied()["1"]["ok"] and len(a.rebuilds) == 1,
                  (got, res))
        finally:
            a.close()

    a = Applier([{"type": "note", "text": "MA1001 consult Fri 3pm"}])
    try:
        (a.vault / "Inbox.md").write_text("# Inbox\n\nType one line per thing.")
        a.apply()
        text = (a.vault / "Inbox.md").read_text()
        check("test_applier_note", text.endswith("Type one line per thing.\n- MA1001 consult Fri 3pm\n")
              and a.calls == [] and a.applied()["1"]["ok"], text)
    finally:
        a.close()

    line = {"type": "verdict", "posting_id": "79853c67423b6ab7", "verdict": "no", "reason": "domain"}
    saved = apply_inbox.SCOUT_VERDICT_AVAILABLE
    apply_inbox.SCOUT_VERDICT_AVAILABLE = False  # the switch off: refused (on by default since scout-v2 Phase 4)
    a = Applier([line])
    try:
        a.apply()
        refused = a.calls == [] and a.applied()["1"]["ok"] is False and "not available" in a.applied()["1"]["detail"]
    finally:
        a.close()
    apply_inbox.SCOUT_VERDICT_AVAILABLE = True
    a = Applier([line])
    try:
        a.apply()
        got = _tail(a.calls[0]) if a.calls else None
        check("test_applier_verdict", refused and got == ("scout_cli.py", ["verdict", "79853c67423b6ab7", "no", "--reason", "domain"]),
              (refused, got))
    finally:
        apply_inbox.SCOUT_VERDICT_AVAILABLE = saved
        a.close()

    a = Applier([])
    try:
        seen = {}

        def run(argv):
            f = argv[argv.index("--file") + 1]
            seen["argv"], seen["content"] = argv, json.loads(Path(f).read_text())
            return 0, "logged"
        line = {"type": "attempt", "question": "ma1001-a21-003", "response": [["7/10"], ["-7/5"], ["1"]], "seconds": 95}
        ok, detail = apply_inbox.apply_attempt({**line, "ts": "x"}, a.vault, run)
        name, rest = _tail(seen["argv"])
        script = Path(seen["argv"][2])
        check("test_apply_attempt_calls_vault_tools_study_cli",
              ok and name == "study_cli.py" and rest[:2] == ["apply-attempt", "--file"]
              and script == (DASH_DIR.parent / "study" / "study_cli.py").resolve() and "_engine" not in str(script)
              and seen["argv"][seen["argv"].index("--vault-root") + 1] == str(a.vault)
              and seen["content"] == line and not Path(rest[2]).exists(), seen)
    finally:
        a.close()


def test_applier_marks_failure():
    a = Applier([{"type": "answer", "question_id": "q4ff2a29", "value": "yes"},
                 {"type": "done", "item_id": "fe0ecbf008a8"}], rc=1)
    try:
        p = apply_inbox.inbox_path(a.vault)
        p.write_text(p.read_text() + '{"type": "exec"}\nnot json\n')
        res = a.apply()
        ap = a.applied()
        first = [r[0] for r in res]
        again = a.apply()
        check("test_applier_marks_failure",
              first == [1, 2, 3, 4] and all(not v["ok"] for v in ap.values())
              and ap["1"]["detail"] == "error: no question" and ap["3"]["detail"].startswith("refused")
              and ap["4"]["detail"] == "not valid JSON" and again == [] and len(a.rebuilds) == 1, ap)
    finally:
        a.close()


def test_applier_detail_from_ledger_json():
    applied = json.dumps({"applied": [{"summary": "IT1001 exam: status done"}], "held": [], "rejected": []}, indent=1)
    held = json.dumps({"applied": [], "held": [{"question_id": "q1234567", "text": "Mark done?"}], "rejected": []})
    rejected = json.dumps({"applied": [], "held": [], "rejected": [{"reason": "no item fe0ecbf008a8"}]})
    got = [apply_inbox.summarize_output(applied, ""), apply_inbox.summarize_output(held, ""),
           apply_inbox.summarize_output(rejected, ""), apply_inbox.summarize_output("", "error: no question q1\n")]
    check("test_applier_detail_from_ledger_json",
          got == ["IT1001 exam: status done", "held as a question: Mark done?", "rejected: no item fe0ecbf008a8",
                  "error: no question q1"], got)


def test_applier_only_new_lines():
    a = Applier([{"type": "done", "item_id": "fe0ecbf008a8"}])
    try:
        a.apply()
        p = apply_inbox.inbox_path(a.vault)
        p.write_text(p.read_text() + json.dumps({"type": "skip", "item_id": "ca7bfb1d12fa"}) + "\n")
        res = a.apply()
        check("test_applier_only_new_lines", [r[0] for r in res] == [2] and len(a.calls) == 2, res)
    finally:
        a.close()


# ---------------------------------------------------------------------------
# Phase 2: planner, week, modules, the schema-2-only app file
# ---------------------------------------------------------------------------

def app_fixture(date, hhmm="08:00"):
    """data.json (schema 2; the same data the app and the single-file export get) for one v2 fixture."""
    data, warnings = build.build_data(V2 / date, at(date, hhmm), runner=fixture_runner)
    return data, warnings


def week_of(date, hhmm="08:00"):
    return app_fixture(date, hhmm)[0]["week"]


def day_of(week, date):
    return next(d for d in week["days"] if d["date"] == date)


def test_week_expect_14_nov():
    sat = day_of(week_of("2026-11-14"), "2026-11-14")
    exam = [b for b in sat["blocks"] if b["kind"] == "exam"]
    check("test_week_expect_14_nov_saturday_high_with_exam_block",
          sat["pressure"] == "high" and sat["exam_day"] and len(exam) == 1
          and exam[0]["title"] == "CS1001A Practical Exam" and (exam[0]["start"], exam[0]["end"]) == ("14:00", "15:30")
          and exam[0]["required"] and exam[0]["status"] == "active", sat)


def test_week_expect_9_nov():
    mon = day_of(week_of("2026-11-09"), "2026-11-09")
    classes = [b for b in mon["blocks"] if b["kind"] == "class"]
    check("test_week_expect_9_nov_monday_both_classes_cancelled",
          [b["title"] for b in classes] == ["BA1001 Tutorial", "IT1001 Tutorial"]
          and all(b["status"] == "cancelled" for b in classes) and mon["committed_hours"] == 0.0
          and mon["free_hours"] == 14.0, mon)


def _one_day(*entries, deadlines=(), date="2026-11-18"):
    ag = agenda_of(*[(date, e) for e in entries])
    return week_mod.build_agenda_day(ag[0] if ag else {"date": date, "entries": []}, list(deadlines), WINDOW)


def test_exam_day_is_high():
    day = _one_day(entry(kind="exam", start="09:00", end="10:00"))
    plain = _one_day(entry(kind="event", start="09:00", end="10:00"))
    cancelled_exam = _one_day(entry(kind="exam", start="09:00", end="10:00", status="cancelled"))
    check("test_exam_day_is_high",
          day["pressure"] == "high" and day["exam_day"] and day["pressure_score"] < week_mod.PRESSURE_LOW_MAX
          and plain["pressure"] == "low" and cancelled_exam["pressure"] == "low",
          (day["pressure"], plain["pressure"], cancelled_exam["pressure"]))


def test_cancelled_class_not_committed():
    day = _one_day(entry(kind="class", start="10:00", end="12:00", status="cancelled"),
                   entry(kind="class", start="14:00", end="15:00"))
    blocks = {b["start"]: b["status"] for b in day["blocks"]}
    check("test_cancelled_class_not_committed",
          day["committed_hours"] == 1.0 and day["free_hours"] == 13.0 and blocks == {"10:00": "cancelled", "14:00": "active"}
          and day["free_blocks"] == [["08:00", "14:00"], ["15:00", "22:00"]], day)


def test_required_event_is_committed():
    es = (entry(kind="event", start="10:00", end="12:00"), entry(kind="event", start="13:00"),
          entry(kind="event", start="15:00", end="17:00", obligation="optional"), entry(kind="deadline", start="18:00"))
    day = _one_day(*es, deadlines=week_mod.ledger_deadlines(agenda_of(*[("2026-11-18", e) for e in es])))
    opt = [b for b in day["blocks"] if not b["required"]]
    check("test_required_event_is_committed",
          day["committed_hours"] == 3.0 and len(day["blocks"]) == 3 and len(opt) == 1
          and [x["time"] for x in day["deadlines"]] == ["18:00"], day)


def test_planner_counts_canvas_and_ledger_deadlines():
    date = "2026-11-18"
    canvas = week_mod.canvas_deadlines([
        {"module": "MA1001", "title": "Quiz", "due_local": "2026-11-18T23:59:00+08:00", "points": 40, "submitted": False, "no_submission": False},
        {"module": "MA1001", "title": "Done", "due_local": "2026-11-18T23:59:00+08:00", "points": 90, "submitted": True, "no_submission": False},
        {"module": "MA1001", "title": "Video", "due_local": "2026-11-18T23:59:00+08:00", "points": 90, "submitted": False, "no_submission": True}])
    ag = agenda_of((date, entry(kind="deadline", title="Report")),
                   (date, entry(kind="assessment", title="Canvas copy", source_type="canvas", start="23:59")),
                   (date, entry(kind="deadline", title="Optional", obligation="optional")))
    ledger = week_mod.ledger_deadlines(ag)
    day = week_mod.build_agenda_day(ag[0], canvas + ledger, WINDOW)
    check("test_planner_counts_canvas_and_ledger_deadlines",
          [x["title"] for x in canvas] == ["Quiz"] and [x["title"] for x in ledger] == ["Report"]
          and day["pressure_score"] == 4.0 + week_mod.PRESSURE_DEFAULT_DEADLINE_WEIGHT  # 40/10 + 1.5, no hours
          and sorted(x["title"] for x in day["deadlines"]) == ["Quiz", "Report"], (canvas, ledger, day["pressure_score"]))


def test_runway_includes_exams():
    w = week_of("2026-11-14")
    exams = [r for r in w["runway"] if r["kind"] == "exam"]
    first = exams[0] if exams else {}
    ledger = [r for r in w["runway"] if r["kind"] in ("deadline", "assessment")]
    canvas_week = week_mod.build_agenda_week(
        [], [{"module": "BA1001", "title": "Tutorial 10", "due_local": "2026-11-16T09:00:00+08:00", "points": None,
              "submitted": False, "no_submission": False}], {"name": "reading"}, at("2026-11-14"), WINDOW)
    check("test_runway_includes_exams",
          first.get("title") == "CS1001A Practical Exam" and first.get("days_left") == 0.2
          and first.get("free_hours_before") == 6.0 and len(exams) == 6 and w["exams_left"] == exams
          and any(r["title"] == "GENE1001/GEN1001 group report due" for r in ledger)
          and [r["kind"] for r in canvas_week["runway"]] == ["assignment"]
          and canvas_week["runway"][0]["free_hours_before"] == 29.0,  # Sat 14 h + Sun 14 h + Mon 08:00-09:00
          (first, len(exams), canvas_week["runway"]))
    teaching = week_of("2026-11-09")
    check("test_exams_left_only_in_reading_and_exam", teaching["exams_left"] is None and teaching["label"] == "Week 13"
          and w["label"] == "Reading week" and w["starts"] == "2026-11-09" and w["ends"] == "2026-11-15",
          (teaching["exams_left"], teaching["label"], w["label"]))


def test_week_key_shape():
    w = week_of("2026-11-17", "07:02")
    day_keys = {"date", "day", "period", "week", "committed_hours", "free_hours", "pressure", "pressure_score",
                "exam_day", "blocks", "free_blocks", "deadlines", "all_day"}
    run_keys = {"item_id", "title", "module", "when", "time_known", "kind", "days_left", "free_hours_before", "unknowns"}
    check("test_week_key_shape",
          set(w) == {"label", "starts", "ends", "window", "days", "runway", "exams_left"} and len(w["days"]) == 7
          and all(set(d) == day_keys for d in w["days"]) and all(set(r) == run_keys for r in w["runway"]),
          (sorted(w), sorted(w["days"][0])))


def test_app_data_schema2_only():
    app, _ = app_fixture("2026-11-14")
    old_only = ("assignments", "events", "classes", "calendar", "week_plan", "vault_freshness")
    want = ("schema", "generated_at", "period", "now", "needs_you", "agenda", "changes", "modules", "opportunities",
            "week", "health", "latest_brief", "emails", "config", "warnings")
    m = app["modules"][0] if app["modules"] else {}
    check("test_app_data_schema2_only",
          tuple(app) == want and not any(k in app for k in old_only) and app["schema"] == 2
          and "next_exam" in m and "components" in m and isinstance(app["week"], dict) and "items" in app["opportunities"],
          sorted(app))
    json.dumps(app)


def test_app_file_written_by_build():
    tmp = Path(tempfile.mkdtemp(prefix="v2build-"))
    try:
        vault = tmp / "v"
        shutil.copytree(V2 / "2026-11-14", vault)
        saved = schema2.run_tool
        schema2.run_tool = lambda script, args: fixture_runner(script, [a if a != str(vault) else str(V2 / "2026-11-14") for a in args])
        try:
            rc = build.main(["--vault-root", str(vault), "--json-only"])
        finally:
            schema2.run_tool = saved
        app = json.loads((vault / "Dashboard" / "app" / "data.json").read_text())
        sync = json.loads((vault / "Sync" / "Dashboard" / "data.json").read_text())
        check("test_app_file_written_by_build", rc == 0 and "week" in app and "assignments" not in app, (rc, sorted(app)))
        # Phase 3 (option (b) carried through the cutover): one schema, the same data in both files
        check("test_sync_data_is_schema2_too", sync == app and tuple(sync) == build.DATA_KEYS, sorted(sync))
        check("test_json_only_writes_no_export", not (vault / "Dashboard" / "dashboard.html").exists()
              and not (vault / "Plans").exists())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


MODULES_MD = """# Modules

Intro text with a | pipe | that is not a table.

## MA1001 — Linear Algebra

| Component | Weight | Date | Notes |
| --- | --- | --- | --- |
| Quiz 1 | 2.5 | 2026-08-30 | best 4 of 5 |
| Final Exam |  | 2026-11-24 |  |
| Project | 20% | — | |
|  | 5 | 2026-10-01 | no component: skipped |

## IT1001

| Component | Weight | Date | Notes |
| --- | --- | --- | --- |

## Not a module

| Component | Weight | Date | Notes |
| --- | --- | --- | --- |
| Ignored | 1 | | |
"""


def test_modules_components_from_modules_md():
    tmp = Path(tempfile.mkdtemp(prefix="v2mods-"))
    try:
        (tmp / "Modules.md").write_text(MODULES_MD)
        md, warnings = schedule.parse_modules_md(tmp / "Modules.md")
        missing, w2 = schedule.parse_modules_md(tmp / "absent.md")
        (tmp / "bad.md").write_text("## BA1001\n\n| Component | Weight | Date | Notes |\n| --- | --- | --- | --- |\n| Midterm | twenty | 13 Oct | |\n")
        bad, w3 = schedule.parse_modules_md(tmp / "bad.md")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    comps = md.get("MA1001", {}).get("components", [])
    check("test_modules_components_from_modules_md_parse",
          sorted(md) == ["IT1001", "MA1001"] and md["MA1001"]["name"] == "Linear Algebra"
          and comps == [{"name": "Quiz 1", "weight": 2.5, "date": "2026-08-30", "notes": "best 4 of 5"},
                        {"name": "Final Exam", "weight": None, "date": "2026-11-24", "notes": ""},
                        {"name": "Project", "weight": 20.0, "date": None, "notes": ""}]
          and md["IT1001"]["components"] == [] and not warnings and missing == {} and not w2
          and bad["BA1001"]["components"][0]["weight"] is None and len(w3) == 2, (md, warnings, w3))
    mods = schema2.build_modules([], at("2026-10-01"), modules_md=md)
    ma = next((m for m in mods if m["code"] == "MA1001"), {})
    check("test_modules_components_from_modules_md",
          [m["code"] for m in mods] == ["IT1001", "MA1001"] and ma.get("name") == "Linear Algebra"
          and [c["status"] for c in ma["components"]] == ["past", "upcoming", None] and ma["weights_known"]
          and ma["next_exam"] is None and ma["notes"] == {"count": 0, "items": []}, mods)


def test_notes_list_paths():
    root = V2 / "2026-11-14"
    w = []
    items = notes_mod.list_module_notes(root, root / "Documents" / "Y1S1" / "MA1001", w)
    bt = notes_mod.list_module_notes(root, root / "Documents" / "Y1S1" / "BA1001", w)
    none = notes_mod.list_module_notes(root, root / "Documents" / "Y1S1" / "CS1001A", w)
    check("test_notes_list_paths",
          [n["path"] for n in items] == ["Documents/Y1S1/MA1001/Chapter 1 - Linear Systems.md",
                                         "Documents/Y1S1/MA1001/Chapter 2 - Matrix Algebra.md"]
          and [n["title"] for n in items] == ["Linear Systems", "Matrix Algebra"]
          and all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", n["modified"]) for n in items)
          and [n["track"] for n in bt] == ["lab", "lecture"] and none == [] and not w, (items, bt, w))


def test_modules_from_fixture():
    app, _ = app_fixture("2026-11-14")
    by = {m["code"]: m for m in app["modules"]}
    cs, ma, bt = by.get("CS1001A", {}), by.get("MA1001", {}), by.get("BA1001", {})
    sheet = cs.get("exam_sheet") or {}
    check("test_modules_from_fixture",
          [m["code"] for m in app["modules"]][:1] == ["CS1001A"]
          and cs["next_exam"]["title"] == "CS1001A Practical Exam" and cs["next_exam"]["days_left"] == 0.2
          and [e["title"] for e in cs["exams"]] == ["CS1001A Practical Exam", "CS1001A Programming I final exam"]
          and sheet.get("item_id") == "0c0092afeec0" and len(sheet.get("facts", [])) == 1
          and sheet["facts"][0]["source"] == "Migrated from the old tables" and sheet["facts"][0]["added"] == "2026-12-04"
          and len(ma["components"]) == 6 and ma["notes"]["count"] == 2 and bt["components"][4]["weight"] == 50.0
          and cs["next_due"]["title"] == "CS1001A Mock Practical Exam v2 deadline", by.get("CS1001A"))


def test_module_overdue_and_canvas_counts():
    ag = agenda_of(("2026-11-10", entry(kind="deadline", module="BA1001", title="Old report")),
                   ("2026-11-10", entry(kind="assessment", module="BA1001", title="Canvas thing", source_type="canvas")),
                   ("2026-11-20", entry(kind="assessment", module="BA1001", title="Online Video: x", source_type="canvas")),
                   ("2026-11-21", entry(kind="deadline", module="BA1001", title="Real one")))
    canvas = [{"code": "BA1001", "name": "BA1001 Data Analysis I [2610]", "academic": True,
               "assignments_total": 10, "assignments_submitted": 7, "overdue_count": 2},
              {"code": "ORI1002", "name": "x", "academic": False, "assignments_total": 1,
               "assignments_submitted": 0, "overdue_count": 1}]
    mods = schema2.build_modules(ag, at("2026-11-14"), canvas_modules=canvas,
                                 no_submission=lambda t: t.startswith("Online Video:"))
    bt = mods[0] if mods else {}
    check("test_module_overdue_and_canvas_counts",
          len(mods) == 1 and bt["name"] == "Data Analysis I" and bt["canvas_code"] == "BA1001"
          and bt["overdue_count"] == 3 and bt["next_due"]["title"] == "Real one"
          and (bt["assignments_submitted"], bt["assignments_total"]) == (7, 10), mods)


def test_opportunities_from_board():
    app, _ = app_fixture("2026-11-14")
    o = app["opportunities"]
    check("test_opportunities_from_board",
          o["counts"] == {"opportunities": 2, "watchlist": 0, "quarantined": 0} and o["shortlist"] == []
          and [i["id"] for i in o["items"]] == ["79853c67423b6ab7", "28a9164402758ed7"],
          o["counts"])
    check("test_opportunities_missing_board", schema2.build_opportunities(None) ==
          {"shortlist": [], "counts": {"opportunities": 0, "watchlist": 0, "quarantined": 0}, "items": []})


# ---------------------------------------------------------------------------
# Phase 3: the single-file export, the frozen Study copy, Systems and Opportunities data
# ---------------------------------------------------------------------------

def _export(date="2026-11-14"):
    import single_file
    data, _ = app_fixture(date)
    return data, single_file.render(APP, build.export_data(data))


def _embedded(html):
    m = re.search(r'<script type="application/json" id="vault-data">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else None


def test_single_file_has_no_inputs():
    data, html = _export()
    tags = re.findall(r"<(form|input|textarea|select)\b", html, re.I)
    check("test_single_file_has_no_inputs",
          not tags and not re.search(r"<button[^>]*data-post", html, re.I) and 'data-readonly="true"' in html
          and '<meta name="vault-token"' not in html and "__VAULT_TOKEN__" not in html
          and 'src="js/' not in html and 'href="css/' not in html and 'type="module"' not in html, tags)
    emb = _embedded(html)
    check("test_single_file_embeds_schema2", emb is not None and tuple(emb) == build.DATA_KEYS
          and emb["needs_you"] == data["needs_you"] and emb["week"] == data["week"], sorted(emb or {}))
    app_js = (APP / "js" / "app.js").read_text(encoding="utf-8")
    check("test_read_only_mode_never_posts", 'hasAttribute("data-readonly")' in app_js
          and re.search(r"canPost\s*=.*!state\.readOnly|canPost.*readOnly", app_js) is not None)


def test_single_file_has_no_study_data():
    import single_file
    data, _ = app_fixture("2026-11-14")
    data["config"]["study_legacy_saved"] = "2026-12-09"
    html = single_file.render(APP, build.export_data(data))
    emb = _embedded(html) or {}
    check("test_single_file_has_no_study_data",
          "study_legacy_saved" not in emb.get("config", {}) and not any("study" in k for k in emb)
          and "MATHJAX_GZ" not in html and 'id="page-study"' not in html and "<iframe" not in html
          and data["config"]["study_legacy_saved"] == "2026-12-09", emb.get("config"))


def test_bundle_every_module_once():
    import single_file
    js = single_file.bundle(APP / "js")
    names = sorted(p.relative_to(APP / "js").as_posix() for p in (APP / "js").rglob("*.js"))
    defined = re.findall(r'^__mods\["([^"]+)"\] = ', js, re.M)
    order_ok = defined.index("format.js") < defined.index("components.js") < defined.index("app.js") if \
        {"format.js", "components.js", "app.js"} <= set(defined) else False
    check("test_bundle_every_module_once", sorted(defined) == names and len(defined) == len(set(defined))
          and defined[-1] == "app.js" and order_ok
          and not re.search(r"^\s*(import|export)\b", js, re.M), (defined, names))


def test_bundle_rejects_what_it_cannot_convert():
    import single_file
    cases = {
        "default export": {"app.js": "export default 1;\n"},
        "missing module": {"app.js": 'import { a } from "./nope.js";\n'},
        "cycle": {"app.js": 'import { b } from "./b.js";\nexport const a = 1;\n',
                  "b.js": 'import { a } from "./app.js";\nexport const b = 2;\n'},
        "bare import": {"app.js": 'import { x } from "lib";\n'},
        "dynamic import": {"app.js": 'const m = import("./b.js");\n', "b.js": "export const b = 1;\n"},
        "re-export": {"app.js": 'export { b } from "./b.js";\n', "b.js": "export const b = 1;\n"},
    }
    passed = []
    for label, files in cases.items():
        tmp = Path(tempfile.mkdtemp(prefix="v2bundle-"))
        try:
            for n, src in files.items():
                (tmp / n).write_text(src)
            try:
                single_file.bundle(tmp)
            except single_file.BundleError:
                passed.append(label)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    check("test_bundle_rejects_what_it_cannot_convert", passed == list(cases), passed)
    tmp = Path(tempfile.mkdtemp(prefix="v2bundle-"))
    try:
        (tmp / "app.js").write_text('import { a, b as c } from "./lib/x.js";\nimport * as y from "./lib/x.js";\n'
                                    "export function go() { return a + c + y.a; }\n")
        (tmp / "lib").mkdir()
        (tmp / "lib" / "x.js").write_text("export const a = 1;\nexport const b = 2;\n")
        js = single_file.bundle(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    check("test_bundle_converts_imports", 'const { a, b: c } = __mods["lib/x.js"];' in js
          and 'const y = __mods["lib/x.js"];' in js and "return { a, b };" in js and "return { go };" in js, js)


def test_single_file_written_by_build():
    tmp = Path(tempfile.mkdtemp(prefix="v2export-"))
    try:
        vault = tmp / "v"
        shutil.copytree(V2 / "2026-11-14", vault)
        (vault / "Dashboard").mkdir(parents=True, exist_ok=True)
        (vault / "Dashboard" / "study-legacy.html").write_text("<!doctype html><title>old</title>")
        saved = schema2.run_tool
        schema2.run_tool = lambda script, args: fixture_runner(script, [a if a != str(vault) else str(V2 / "2026-11-14") for a in args])
        try:
            rc = build.main(["--vault-root", str(vault), "--now"])
        finally:
            schema2.run_tool = saved
        export = (vault / "Dashboard" / "dashboard.html").read_bytes()
        artifact = (vault / "Sync" / "Dashboard" / "artifact.html").read_bytes()
        app = json.loads((vault / "Dashboard" / "app" / "data.json").read_text())
        emb = _embedded(export.decode("utf-8")) or {}
        plans = list((vault / "Plans").glob("*.md"))
        check("test_single_file_written_by_build", rc == 0 and export == artifact and b'data-readonly="true"' in export
              and b"study-legacy" not in export.split(b'id="vault-data"')[1].split(b"</script>")[0], rc)
        check("test_study_legacy_saved_only_in_local_data", app["config"].get("study_legacy_saved") is not None
              and "study_legacy_saved" not in emb.get("config", {}), (app["config"], emb.get("config")))
        check("test_plans_written_by_build", len(plans) == 1 and "## Free time by day" in plans[0].read_text(), plans)
        check("test_dashboard_readme_names_export", "single-file" in (vault / "Dashboard" / "README.md").read_text(), "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_legacy_route_served_locked_down():
    s = Srv()
    try:
        status, _, _ = s.request("GET", "/study-legacy.html", headers={"Origin": None})
        (s.vault / "Dashboard" / "study-legacy.html").write_text("<!doctype html><p>old Study tab</p>")
        status2, headers, body = s.request("GET", "/study-legacy.html", headers={"Origin": None})
        _, index_headers, _ = s.request("GET", "/", headers={"Origin": None})
        check("test_legacy_route_404_when_missing", status == 404, status)
        check("test_legacy_route_served_locked_down",
              status2 == 200 and b"old Study tab" in body and headers.get("Content-Security-Policy") == serve.LEGACY_CSP
              and headers.get("Cache-Control") == "no-store" and headers.get("X-Content-Type-Options") == "nosniff"
              and index_headers.get("Content-Security-Policy") == serve.CSP, headers)
        status3, _, _ = s.request("POST", "/study-legacy.html", body={})
        check("test_legacy_route_get_only", status3 in (403, 404, 405), status3)
    finally:
        s.close()


def test_study_legacy_saved_date():
    tmp = Path(tempfile.mkdtemp(prefix="v2legacy-"))
    try:
        none = build.study_legacy_saved(tmp)
        (tmp / "Dashboard").mkdir()
        p = tmp / "Dashboard" / "study-legacy.html"
        p.write_text("x")
        import os
        ts = _dt.datetime(2026, 12, 9, 23, 30, tzinfo=SGT).timestamp()
        os.utime(p, (ts, ts))
        check("test_study_legacy_saved_date", none is None and build.study_legacy_saved(tmp) == "2026-12-09",
              build.study_legacy_saved(tmp))
        data = {"schema": 2, "config": {"working_window_start": "08:00", "study_legacy_saved": "2026-12-09"}}
        out = build.export_data(data)
        check("test_export_data_drops_legacy_date", out["config"] == {"working_window_start": "08:00"}
              and data["config"]["study_legacy_saved"] == "2026-12-09", out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_brief_health():
    from parsers import health as h
    now = at("2026-12-09", "09:00")
    tmp = Path(tempfile.mkdtemp(prefix="v2brief-"))
    try:
        p = tmp / ".state.json"
        missing, w0 = h.build_brief_health(p, now)
        base = {"date": "2026-12-09", "last_check": "2026-12-09T08:55:00+08:00", "last_success": "2026-12-09T07:40:00+08:00",
                "last_reason": "email pull in", "last_result": "ok", "failures_today": 0, "attempts_today": 1}
        p.write_text(json.dumps(base))
        ok, _ = h.build_brief_health(p, now)
        p.write_text(json.dumps(dict(base, last_result="failed", failures_today=2)))
        failed, _ = h.build_brief_health(p, now)
        p.write_text(json.dumps(dict(base, health_flag="three failures")))
        flagged, _ = h.build_brief_health(p, now)
        p.write_text(json.dumps(dict(base, date="2026-12-08", attempts_today=5, failures_today=3)))
        yesterday, _ = h.build_brief_health(p, now)
        p.write_text("{not json")
        broken, w5 = h.build_brief_health(p, now)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    check("test_brief_health",
          missing["status"] == "unknown" and not w0 and ok["status"] == "ok" and ok["last_brief"] == base["last_success"]
          and ok["last_check_age_minutes"] == 5.0 and ok["attempts_today"] == 1
          and failed["status"] == "alert" and failed["failures_today"] == 2 and flagged["status"] == "alert"
          and (yesterday["attempts_today"], yesterday["failures_today"]) == (0, 0)
          and broken["status"] == "unknown" and len(w5) == 1,
          (missing, ok, failed["status"], flagged["status"], yesterday, broken, w5))


def test_thermal_log():
    from parsers import health as h
    now = at("2026-12-09", "09:00")
    tmp = Path(tempfile.mkdtemp(prefix="v2thermal-"))
    try:
        p = tmp / "thermal.csv"
        none, _ = h.build_thermal(p, now)
        p.write_text("time,battery_temp_c,lid,power,activity\n"
                     "2026-11-20T10:00:00+08:00,45.0,open,battery,idle\n"      # older than 7 days
                     "2026-12-05T10:00:00+08:00,38.5,closed,ac,brief\n"
                     "2026-12-08T22:00:00+08:00,,closed,ac,brief\n"
                     "garbage line\n"
                     "2026-12-09T08:30:00+08:00,33.1,open,battery,idle\n")
        t, w = h.build_thermal(p, now)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    check("test_thermal_log",
          none == {"latest": None, "max_7d": None, "readings_7d": 0, "lid_closed_7d": 0}
          and t["latest"] == {"time": "2026-12-09T08:30:00+08:00", "temp_c": 33.1, "lid": "open", "power": "battery"}
          and t["max_7d"]["temp_c"] == 38.5 and t["readings_7d"] == 3 and t["lid_closed_7d"] == 2 and not w, t)


def test_inbox_failures_never_show_text():
    from parsers import health as h
    tmp = Path(tempfile.mkdtemp(prefix="v2inbox-"))
    try:
        inbox = tmp / "Sync" / "Inbox"
        inbox.mkdir(parents=True)
        lines = [{"type": "done", "item_id": "a" * 12}, {"type": "note", "text": "SECRET NOTE TEXT"},
                 {"type": "answer", "text": "another private answer"}, {"type": "skip", "item_id": "b" * 12}]
        (inbox / "inbox.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        (inbox / ".applied.json").write_text(json.dumps({
            "1": {"ok": True, "at": "2026-12-09T08:00:00+08:00"},
            "2": {"ok": False, "at": "2026-12-09T08:01:00+08:00", "detail": "ledger_cli add: missing date"},
            "3": {"ok": False, "at": "2026-12-09T08:02:00+08:00", "detail": "no open question"}}))
        out, w = h.build_inbox_health(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    check("test_inbox_failures_never_show_text",
          (out["lines"], out["applied"], out["failed"], out["pending"]) == (4, 1, 2, 1)
          and [f["line"] for f in out["failures"]] == [3, 2] and [f["type"] for f in out["failures"]] == ["answer", "note"]
          and all(set(f) == {"line", "type", "at", "detail"} for f in out["failures"])
          and "SECRET" not in json.dumps(out) and "private" not in json.dumps(out) and not w, out)


def test_recent_failures():
    from parsers import health as h
    now = at("2026-12-09", "09:00")
    tmp = Path(tempfile.mkdtemp(prefix="v2fail-"))
    try:
        log = tmp / "a.log"
        log.write_text("2026-11-20T10:00:00+08:00 ERROR too old\n"
                       "2026-12-08T10:00:00+08:00 run ok\n"
                       "no timestamp ERROR here\n"
                       "2026-12-08T11:00:00+08:00 claude run failed (exit 1)\n"
                       "2026-12-09T07:00:00+08:00 Traceback (most recent call last):\n")
        many = tmp / "b.log"
        many.write_text("".join(f"2026-12-07T{h_:02d}:00:00+08:00 FAILED attempt {h_}\n" for h_ in range(20)))
        wd = {"monitors": {"canvas": {"status": "ok"}, "scout": {"status": "stale", "reason": "no run in 3 h",
                                                                   "last_check": "2026-12-09T08:45:00+08:00"}}}
        one = h.recent_failures({"brief runner": log, "missing": tmp / "nope.log"}, now, wd)
        capped = h.recent_failures({"scout": many}, now)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    check("test_recent_failures",
          [(f["source"], f["text"][:12]) for f in one] == [("watchdog: scout", "stale: no ru"),
                                                           ("brief runner", "Traceback (m"), ("brief runner", "claude run f")]
          and len(capped) == 12 and capped[0]["text"] == "FAILED attempt 19", (one, len(capped)))


def test_systems_rows_brief_alert():
    tmp = Path(tempfile.mkdtemp(prefix="v2sys-"))
    try:
        vault = tmp / "v"
        shutil.copytree(V2 / "2026-11-14", vault)
        (vault / "Sync" / "Brief").mkdir(parents=True)
        (vault / "Sync" / "Brief" / ".state.json").write_text(json.dumps(
            {"date": "2026-11-14", "last_check": "2026-11-14T07:55:00+08:00", "last_result": "failed",
             "last_reason": "cutoff", "failures_today": 1, "attempts_today": 1}))
        data, _ = build.build_data(vault, at("2026-11-14"), runner=lambda s, a: fixture_runner(
            s, [x if x != str(vault) else str(V2 / "2026-11-14") for x in a]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    h = data["health"]
    brief_row = next((r for r in h["rows"] if r["key"] == "brief"), {})
    labels = [a["label"] for a in h["data_ages"]]
    check("test_systems_rows_brief_alert", brief_row.get("status") == "alert" and h["overall"] == "alert"
          and brief_row.get("label") == "Brief runner", (brief_row, h["overall"]))
    check("test_systems_data_ages", labels == ["Canvas sync", "Scout run", "Opportunity board", "Email pull",
                                               "Ledger change", "Brief runner check", "Last brief", "Watchdog run"]
          and next(a for a in h["data_ages"] if a["label"] == "Brief runner check")["age_minutes"] == 5.0
          and all(k in h for k in ("thermal", "inbox", "recent_failures", "expiries")), h["data_ages"])


def test_opportunities_shortlist_passthrough():
    item = {"id": "x1", "dest": "opportunities", "score": 80}
    with_list = schema2.build_opportunities({"items": [item], "shortlist": [{"id": "x1", "reasons": ["fit"]}]})
    bad = schema2.build_opportunities({"items": [item], "shortlist": "not a list"})
    page = (APP / "js" / "pages" / "opportunities.js").read_text(encoding="utf-8")
    check("test_opportunities_shortlist_passthrough",
          with_list["shortlist"] == [{"id": "x1", "reasons": ["fit"]}] and bad["shortlist"] == []
          and "safeHref" in page, (with_list, bad))


# ---------------------------------------------------------------------------
# Follow-up after Scout Phase 4: verdict buttons on Opportunities and Home
# ---------------------------------------------------------------------------

def _page(name):
    return (APP / "js" / "pages" / f"{name}.js").read_text(encoding="utf-8")


def _js_reason_codes(page):
    block = re.search(r"export const REASONS = \[(.*?)\n\];", page, re.S)
    return tuple(re.findall(r'\["([a-z_]+)",', block.group(1))) if block else ()


def test_opportunity_buttons_post_verdict():
    page, home = _page("opportunities"), _page("home")
    fn = re.search(r"export function verdictActions\(ctx, postingId, title\) \{(.*?)\n\}", page, re.S)
    body = fn.group(1) if fn else ""
    pid = "28a9164402758ed7"
    ok_apply, _ = apply_inbox.validate({"type": "verdict", "posting_id": pid, "verdict": "apply"})
    ok_later, _ = apply_inbox.validate({"type": "verdict", "posting_id": pid, "verdict": "later"})
    argv = apply_inbox.command_for(dict(ok_apply or {}), Path("/v"))
    check("test_opportunity_buttons_post_verdict",
          fn is not None and "if (!ctx.canPost" in body
          and 'type: "verdict", posting_id: postingId, verdict' in body
          and 'send("apply")' in body and 'send("later")' in body and body.count("ctx.post(") == 1
          and 'button("Apply"' in body and 'button("Later"' in body and 'button("No"' in body
          and "verdictActions(ctx, it.id || s.id, it.role)" in page      # each shortlist card
          and 'VERDICT_LISTS = ["opportunities", "watchlist"]' in page   # Opportunities and Watchlist rows, not Quarantined
          and "verdictActions(ctx, it.id, it.role)" in page
          and 'import { verdictActions } from "./opportunities.js";' in home
          and "verdictActions(ctx, n.posting_id, n.title)" in home        # Home's verdict requests
          and "Read-only for now" not in page
          and apply_inbox.SCOUT_VERDICT_AVAILABLE is True
          and ok_apply is not None and ok_later is not None
          and argv is not None and argv[-3:] == ["verdict", pid, "apply"], (ok_apply, ok_later, argv))


def test_no_requires_reason():
    page = _page("opportunities")
    pid = "28a9164402758ed7"
    bare, why = apply_inbox.validate({"type": "verdict", "posting_id": pid, "verdict": "no"})
    bad, _ = apply_inbox.validate({"type": "verdict", "posting_id": pid, "verdict": "no", "reason": "boring"})
    good, _ = apply_inbox.validate({"type": "verdict", "posting_id": pid, "verdict": "no", "reason": "pay"})
    argv = apply_inbox.command_for(dict(good or {}), Path("/v"))
    no_btn = re.search(r'button\("No", \{(.*?)\}\)\);', page, re.S)
    dlg = re.search(r"function noDialog\(title, onSend\) \{(.*?)\n\}", page, re.S)
    dbody = dlg.group(1) if dlg else ""
    check("test_no_requires_reason",
          bare is None and "reason" in why and bad is None and good is not None
          and argv is not None and argv[-5:] == ["verdict", pid, "no", "--reason", "pay"]
          and _js_reason_codes(page) == apply_inbox.REASON_CODES
          and no_btn is not None and "data-post" not in no_btn.group(1)        # No itself never posts
          and 'noDialog(name, (reason) => send("no", reason))' in no_btn.group(1)
          and "disabled: true" in dbody and "sendNo.disabled = !select.value" in dbody
          and "if (!REASONS.some(([code]) => code === reason)) return;" in dbody, (why, argv, _js_reason_codes(page)))


def test_export_has_no_verdict_buttons():
    import single_file
    data, _ = app_fixture("2026-11-14")
    items = data["opportunities"]["items"]
    pid = items[0]["id"]
    data["opportunities"]["shortlist"] = [{"id": pid, "reasons": ["fit"]}]
    data["needs_you"].append({"type": "verdict", "posting_id": pid, "title": items[0].get("role"), "company": None})
    html = single_file.render(APP, build.export_data(data))
    emb = _embedded(html) or {}
    page = _page("opportunities")
    check("test_export_has_no_verdict_buttons",
          'data-readonly="true"' in html and not re.search(r"<button\b", html, re.I)
          and not re.search(r"<(select|form|input)\b", html, re.I)
          and emb.get("opportunities", {}).get("shortlist") == [{"id": pid, "reasons": ["fit"]}]
          and "This copy is read-only. Give verdicts from http://127.0.0.1:8765 on the Mac." in html
          and "ctx.canPost ? null" in page, emb.get("opportunities", {}).get("shortlist"))


# ---------------------------------------------------------------------------
# Study Engine v3 Phase 3 (proposal 2026-11-16-study-engine-v3 §4.5, §4.9)
# ---------------------------------------------------------------------------

GOOD_ATTEMPTS = [
    {"type": "attempt", "question": "ma1001-a13-001", "response": "B", "seconds": 40},
    {"type": "attempt", "question": "ma1001-a21-001", "response": [["3/2"], ["4/5"]], "seconds": 120},
    {"type": "attempt", "question": "cs1001a-a02-010", "response": -2.5, "seconds": 0},
    {"type": "attempt", "question": "ma1001-a30-002", "ticked": [0, 2, 3], "seconds": 7200},
    {"type": "attempt", "question": "ma1001-a16-004", "ticked": [], "seconds": 300},
]


def test_inbox_accepts_attempt():
    cleaned = [apply_inbox.validate(dict(b)) for b in GOOD_ATTEMPTS]
    s = Srv()
    try:
        statuses = [s.request("POST", "/api/inbox", body=b)[0] for b in GOOD_ATTEMPTS]
        lines = [json.loads(x) for x in s.inbox()]
        check("test_inbox_accepts_attempt",
              all(c is not None for c, _ in cleaned) and statuses == [200] * len(GOOD_ATTEMPTS)
              and [{k: v for k, v in ln.items() if k != "ts"} for ln in lines] == GOOD_ATTEMPTS
              and "attempt" not in apply_inbox.DEFERRED_TYPES
              and not any("mark" in ln or "earned" in ln for ln in lines), (cleaned, statuses, lines))
    finally:
        s.close()


def test_inbox_rejects_bad_attempt():
    q = "ma1001-a13-001"
    bad = [
        {"type": "attempt", "question": q, "seconds": 10},                                  # neither
        {"type": "attempt", "question": q, "response": "B", "ticked": [0], "seconds": 10},  # both
        {"type": "attempt", "question": "MA1001-a13-001", "response": "B", "seconds": 10},
        {"type": "attempt", "question": "ma1001-13-001", "response": "B", "seconds": 10},
        {"type": "attempt", "question": "../etc-a13-001", "response": "B", "seconds": 10},
        {"type": "attempt", "question": q, "response": "B", "seconds": 7201},
        {"type": "attempt", "question": q, "response": "B", "seconds": -1},
        {"type": "attempt", "question": q, "response": "B", "seconds": 1.5},
        {"type": "attempt", "question": q, "response": "B", "seconds": True},
        {"type": "attempt", "question": q, "response": "B"},
        {"type": "attempt", "question": q, "response": "x" * 201, "seconds": 10},
        {"type": "attempt", "question": q, "response": True, "seconds": 10},
        {"type": "attempt", "question": q, "response": {"a": 1}, "seconds": 10},
        {"type": "attempt", "question": q, "response": [["1"]] * 11, "seconds": 10},
        {"type": "attempt", "question": q, "response": [["1"] * 11], "seconds": 10},
        {"type": "attempt", "question": q, "response": [[1, 2]], "seconds": 10},
        {"type": "attempt", "question": q, "response": [["x" * 21]], "seconds": 10},
        {"type": "attempt", "question": q, "response": [], "seconds": 10},
        {"type": "attempt", "question": q, "ticked": [20], "seconds": 10},
        {"type": "attempt", "question": q, "ticked": [-1], "seconds": 10},
        {"type": "attempt", "question": q, "ticked": list(range(10)) * 3, "seconds": 10},
        {"type": "attempt", "question": q, "ticked": ["0"], "seconds": 10},
        {"type": "attempt", "question": q, "ticked": [True], "seconds": 10},
        {"type": "attempt", "question": q, "response": "B", "seconds": 10, "mark": 2},
        {"type": "attempt", "question": q, "response": "B", "seconds": 10, "correct": True},
    ]
    direct = [apply_inbox.validate(b)[0] for b in bad]
    nan, _ = apply_inbox.validate({"type": "attempt", "question": q, "response": float("nan"), "seconds": 1})
    inf, _ = apply_inbox.validate({"type": "attempt", "question": q, "response": float("inf"), "seconds": 1})
    s = Srv()
    try:
        statuses = [s.request("POST", "/api/inbox", body=b)[0] for b in bad]
        check("test_inbox_rejects_bad_attempt",
              direct == [None] * len(bad) and nan is None and inf is None
              and statuses == [400] * len(bad) and s.inbox() == [] and s.applier_calls == [], (direct, statuses))
    finally:
        s.close()


STUDY_EXPORT = {"schema": 1, "generated_at": "2026-12-12T09:00:00+08:00",
                "modules": [{"module": "MA1001", "active": True, "questions": [],
                             "blueprint": {"archetypes": []},
                             "readiness": {"readiness_pct": 50, "attempts": 0}}]}


def test_api_study_serves_export():
    s = Srv()
    try:
        p = s.vault / "Study" / "_export" / "study_v3.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps(STUDY_EXPORT))
        status, headers, body = s.request("GET", "/api/study", headers={"Origin": None})
        status2, _, _ = s.request("GET", "/api/study", headers={"Origin": None, "Host": "evil.example:8765"})
        status3, _, _ = s.request("POST", "/api/study", body={})
        check("test_api_study_serves_export",
              status == 200 and json.loads(body) == STUDY_EXPORT and "no-store" in headers.get("Cache-Control", "")
              and headers.get("Content-Type", "").startswith("application/json")
              and status2 != 200 and status3 == 404, (status, headers, status2, status3))
    finally:
        s.close()


def test_api_study_empty_when_missing():
    s = Srv()
    try:
        status, headers, body = s.request("GET", "/api/study", headers={"Origin": None})
        check("test_api_study_empty_when_missing",
              status == 200 and json.loads(body) == {"modules": [], "missing": True}
              and "no-store" in headers.get("Cache-Control", ""), (status, headers, body))
    finally:
        s.close()


def test_study_page_treats_missing_as_no_export():
    src = (APP / "js" / "pages" / "study.js").read_text(encoding="utf-8")
    check("test_study_page_treats_missing_as_no_export", 'cache.data.missing ? "none" : null' in src, None)


def test_export_has_no_study_data():
    import single_file
    data, _ = app_fixture("2026-11-14")
    html = single_file.render(APP, build.export_data(data))
    emb = _embedded(html) or {}
    page = _page("study")
    check("test_export_has_no_study_data",
          not any("study" in k.lower() for k in data) and not any("study" in k.lower() for k in emb)
          and "readiness_pct" not in json.dumps(emb) and "Study practice runs on the Mac only" in html
          and "if (ctx.readOnly)" in page and page.index("if (ctx.readOnly)") < page.index("loadStudy(true).then")
          and "MathJax.version" not in html and "<iframe" not in html, list(emb))


def test_study_nav_no_longer_frames_legacy():
    page, home = _page("study"), _page("home")
    check("test_study_nav_no_longer_frames_legacy",
          "iframe" not in page and "study-legacy" not in page and "study_legacy_saved" not in page
          and 'fetch("/api/study"' in page and 'type: "attempt", question: q.id, response' in page
          and 'type: "attempt", question: q.id, ticked' in page
          and "mark" not in re.findall(r"\{ type: \"attempt\"[^}]*\}", page)[0]
          and "studyReadiness(ctx)" in home and "if (ctx.readOnly) return null;" in home
          and serve.LEGACY_URL == "/study-legacy.html", None)


def test_mathjax_copied_with_app():
    vault = Path(tempfile.mkdtemp(prefix="v2mj-"))
    try:
        build.write_app(vault, {"schema": 2})
        mj = vault / "Dashboard" / "app" / "vendor" / "mathjax" / "tex-svg-full.js"
        check("test_mathjax_copied_with_app", mj.is_file() and mj.stat().st_size == build.MATHJAX_SRC.stat().st_size
              and 'MATHJAX_URL = "vendor/mathjax/tex-svg-full.js"' in _page("study"), mj)
    finally:
        shutil.rmtree(vault, ignore_errors=True)


# ---------------------------------------------------------------------------
# Notes from any semester folder (proposal 2026-12-12-dashboard-notes-any-semester)
# ---------------------------------------------------------------------------

def _scratch_docs(*rel_dirs, files=()):
    root = Path(tempfile.mkdtemp(prefix="v2sem-"))
    for d in rel_dirs:
        (root / d).mkdir(parents=True, exist_ok=True)
    for f in files:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("x", encoding="utf-8")
    return root


def test_notes_dir_latest_semester():
    root = _scratch_docs("Documents/Y1S1/MA1001", "Documents/Y1S2/CS2001")
    try:
        w = []
        ma = notes_mod.module_notes_dir(root, "MA1001", w)
        cs = notes_mod.module_notes_dir(root, "CS2001", w)
        check("test_notes_dir_latest_semester",
              ma == root / "Documents/Y1S1/MA1001" and cs == root / "Documents/Y1S2/CS2001" and not w, (ma, cs, w))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_notes_dir_orders_by_number():
    root = _scratch_docs("Documents/Y1S2/X", "Documents/Y2S1/X", "Documents/Y2S1/Z", "Documents/Y10S1/Z")
    try:
        w1, w2 = [], []
        x = notes_mod.module_notes_dir(root, "X", w1)
        z = notes_mod.module_notes_dir(root, "Z", w2)
        check("test_notes_dir_orders_by_number",
              x == root / "Documents/Y2S1/X" and z == root / "Documents/Y10S1/Z"
              and len(w1) == 1 and "Y1S2" in w1[0] and "Y2S1" in w1[0]
              and len(w2) == 1 and "Y2S1" in w2[0] and "Y10S1" in w2[0], (x, z, w1, w2))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_notes_dir_ignores_other_folders():
    root = _scratch_docs("Documents/Archive/MA1001", "Documents/Y1S1", files=("Documents/Y1S1/MA1001.md",))
    try:
        w = []
        got = notes_mod.module_notes_dir(root, "MA1001", w)
        check("test_notes_dir_ignores_other_folders", got is None and not w, (got, w))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_notes_dir_missing_documents():
    root = Path(tempfile.mkdtemp(prefix="v2sem-"))
    try:
        w = []
        got = notes_mod.module_notes_dir(root, "MA1001", w)
        check("test_notes_dir_missing_documents", got is None and not w, (got, w))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_build_notes_from_second_semester():
    tmp = Path(tempfile.mkdtemp(prefix="v2sem-"))
    try:
        root = tmp / "vault"
        shutil.copytree(V2 / "2026-11-14", root)
        (root / "Documents/Y1S2").mkdir(parents=True)
        shutil.move(str(root / "Documents/Y1S1/MA1001"), str(root / "Documents/Y1S2/MA1001"))
        data, warnings = build.build_data(root, at("2026-11-14"), runner=fixture_runner)
        by = {m["code"]: m for m in data["modules"]}
        ma, bt = by.get("MA1001", {}), by.get("BA1001", {})
        paths = [n["path"] for n in ma.get("notes", {}).get("items", [])]
        check("test_build_notes_from_second_semester",
              ma.get("notes", {}).get("count") == 2 and len(paths) == 2
              and all(p.startswith("Documents/Y1S2/MA1001/") for p in paths)
              and all(n["path"].startswith("Documents/Y1S1/BA1001/") for n in bt["notes"]["items"])
              and not [x for x in warnings if x.startswith("notes.")], (paths, warnings))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Home brief, What changed cap, Systems cards (proposal 2026-12-12-dashboard-home-brief-and-fixes)
# ---------------------------------------------------------------------------

def test_brief_text_kept_whole():
    from parsers import briefs as briefs_mod
    tmp = Path(tempfile.mkdtemp(prefix="v2brief-"))
    try:
        (tmp / "2026-12.md").write_text(
            "# Briefs\n\n## Saturday, 12 December 2026 — 00:07:11 SGT\n\n"
            "**What changed** (since the 11 Dec brief)\n- BA1001 final: venue added\n\n"
            "**Needs you**\nNothing.\n\n---\n\n## Friday, 11 December 2026 — 00:09:16 SGT\n\n**Needs you**\nOld.\n",
            encoding="utf-8")
        got, w = briefs_mod.parse_latest_brief(tmp, _dt.date(2026, 12, 12))
        text = (got or {}).get("text", "")
        check("test_brief_text_kept_whole",
              got and got["timestamp"] == "Saturday, 12 December 2026 — 00:07:11 SGT"
              and "**What changed** (since the 11 Dec brief)" in text and "BA1001 final: venue added" in text
              and "**Needs you**" in text and "Old." not in text and not text.endswith("---")
              and got["sections"] == {"needs_you": "Nothing."} and not w, (got, w))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_dl_rule_covers_cards():
    css = (APP / "css" / "app.css").read_text(encoding="utf-8")
    comp = (APP / "js" / "components.js").read_text(encoding="utf-8")
    check("test_dl_rule_covers_cards",
          "dl.kv {" in css and ".dialog dl" not in css and ".expander-body dl" not in css
          and css.index("dl.kv { grid-template-columns: 1fr") > css.index("dl.kv { display: grid")
          and 'h("dl", { class: "kv" }' in comp, None)


def test_what_changed_cap_and_full_list():
    src = (APP / "js" / "pages" / "home.js").read_text(encoding="utf-8")
    check("test_what_changed_cap_and_full_list",
          "recent.slice(0, 10)" in src and '"Full list: "' in src and "recent.slice(0, 15)" not in src, None)


def test_home_draws_latest_brief_safely():
    src = (APP / "js" / "pages" / "home.js").read_text(encoding="utf-8")
    body = src[src.index("function latestBrief("):src.index("// ---------- quick add ----------")]
    check("test_home_draws_latest_brief_safely",
          "latestBrief(d)" in src[src.index("export function render("):src.index("function ", src.index("export function render(") + 10)]
          and "innerHTML" not in body and "href" not in body, None)


def test_calendar_category_rule():
    src = (APP / "js" / "calendar.js").read_text()
    table = dict(re.findall(r"(\w+): \"(\w+)\"", src.split("const CATEGORY_OF = {", 1)[1].split("};", 1)[0]))
    want = {"class": "class", "exam": "exam", "deadline": "deadline", "assessment": "deadline", "event": "event",
            "holiday": "holiday", "admin": "admin", "expected": "admin"}
    body = src.split("export function category(e) {", 1)[1].split("}", 1)[0]
    check("test_calendar_category_rule", table == want and "source_type" not in body and '|| "admin"' in body,
          (table, body))


def test_calendar_tokens_contrast():
    css = (APP / "css" / "tokens.css").read_text()
    themes = {"light": _block(css, ":root"), "dark": _block(css, ':root[data-theme="dark"]')}
    cats = ("--cat-class", "--cat-exam", "--cat-deadline", "--cat-event", "--cat-holiday", "--cat-admin", "--cat-manual")
    fails, n = [], 0
    for theme, t in themes.items():
        for fg in cats:
            for bg in ("--surface", "--bg"):
                n += 1
                if fg not in t or contrast(t[fg], t[bg]) < 3:
                    fails.append(f"{theme} {fg} on {bg}")
    check("test_calendar_tokens_contrast", not fails and n == 28, fails or n)


def test_calendar_on_week_page():
    week = (APP / "js" / "pages" / "week.js").read_text()
    cal = (APP / "js" / "calendar.js").read_text()
    ok = ('import { calendarSection } from "../calendar.js";' in week
          and week.index('section("Runway"') < week.index("calendarSection(d)")
          and "innerHTML" not in cal and "fetch(" not in cal and "data-post" not in cal and "postInbox" not in cal)
    check("test_calendar_on_week_page", ok)


def test_motion_tokens_and_reduced_motion():
    css = (APP / "css" / "tokens.css").read_text()
    light = css.split("@media (prefers-reduced-motion: reduce)", 1)[0]
    reduced = css.split("@media (prefers-reduced-motion: reduce)", 1)[1].split("}", 2)[0]
    have = all(t in light for t in ("--motion-enter:", "--motion-exit:", "--lift:", "--press-scale:"))
    off = all(x in reduced for x in ("--motion-enter: 0ms", "--motion-exit: 0ms", "--lift: 0px", "--press-scale: 1;"))
    check("test_motion_tokens_and_reduced_motion", have and off, (have, reduced))


def test_tap_highlight_off():
    css = (APP / "css" / "app.css").read_text()
    html = (APP / "index.html").read_text()
    check("test_tap_highlight_off", "html { -webkit-tap-highlight-color: transparent; }" in css
          and "viewport-fit=cover" in html and "env(safe-area-inset-bottom" in css)


def test_dialog_closes_softly():
    comp = (APP / "js" / "components.js").read_text()
    body = comp.split("export function dialog(", 1)[1].split("\n}\n", 1)[0]
    stray = [p.name for p in (APP / "js" / "pages").glob("*.js") if re.search(r"\.close\(\)", p.read_text())]
    check("test_dialog_closes_softly", '"cancel"' in body and "closeSoftly" in body and not stray, stray)


def test_brief_sections_fold():
    src = (APP / "js" / "pages" / "home.js").read_text()
    body = src.split("function briefSections(text) {", 1)[1].split("\n}\n", 1)[0]
    ok = ('const BRIEF_CLOSED = ["study", "java"];' in src and "...briefSections(b.text)" in src
          and '"details", { class: "brief-section", open: !BRIEF_CLOSED.includes(name.toLowerCase())' in body
          and "out.push(block)" in body)
    check("test_brief_sections_fold", ok)


# ---------------------------------------------------------------------------
# Emails page (proposal 2026-12-23-dashboard-emails-page)
# ---------------------------------------------------------------------------

def email_inbox_text(batch="2026-11-13T20:00:00+08:00", received="2026-11-13T18:00:00+08:00"):
    """A small synthetic inbox: one v1 batch (skipped) and one Schema 2 batch with three entries."""
    return ("# Email Inbox\n\nOnly unconsumed email-summary batches appear below.\n\n"
            "## Batch: `2026-11-01T08:00:00+08:00`\n\nWindow: x\n\n### 3. Information\n\n[Header]: **Old v1 entry**\n\n"
            f"## Batch: `{batch}`\n\nWindow: x\n\nSchema: 2\n\n### 1. Urgent\n\n"
            "[Header]: **Synthetic urgent notice**\n[Significance]: **1. Urgent**\n[Kind]: info\n"
            f"[From]: Synthetic Office | university_office\n[Received]: {received}\n[Module]: none\n[When]: 2026-11-15\n"
            "[Where]: none\n[Action]: Reply by **Fri**.\n[Readable]: partial\n[Key]: synthetic-1@example.invalid\n"
            "[Synopsis]: A **synthetic** urgent notice.\n\n### 4. Recurring / Spam messages\n\n"
            "[Header]: **Synthetic newsletter**\n[Significance]: **4. Recurring / Spam messages**\n[Kind]: info\n"
            "[From]: Synthetic News | vendor\n[Received]: 2026-11-12T09:00:00+08:00\n[Readable]: full\n"
            "[Key]: synthetic-4@example.invalid\n[Synopsis]: Weekly synthetic newsletter.\n\n### 3. Information\n\n"
            "[Header]: **Synthetic info without a key**\n[Significance]: **3. Information**\n"
            "[Received]: 2026-11-10T09:00:00+08:00\n[Synopsis]: Info.\n")


def test_emails_parse_inbox():
    entries, warnings = emails_mod.parse_inbox(email_inbox_text())
    first = entries[0] if entries else {}
    check("test_emails_parse_inbox",
          [e["tier"] for e in entries] == [1, 4, 3] and first.get("header") == "Synthetic urgent notice"
          and first.get("from") == "Synthetic Office" and first.get("module") is None
          and first.get("action") == "Reply by **Fri**." and first.get("readable") == "partial"
          and entries[2]["key"] == "2026-11-13T20:00:00+08:00#Synthetic info without a key"
          and len(warnings) == 1 and "not Schema 2" in warnings[0], (entries, warnings))


def test_emails_log_keeps_once_and_prunes():
    tmp = Path(tempfile.mkdtemp(prefix="v2emails-"))
    try:
        (tmp / "_CHATGPT").mkdir()
        inbox = tmp / "_CHATGPT" / "email_inbox.md"
        inbox.write_text(email_inbox_text(), encoding="utf-8")
        now = at("2026-11-14")
        emails_mod.build_emails(tmp, now, keep_log=True)
        emails_mod.build_emails(tmp, now, keep_log=True)  # same batch again: no duplicates
        log = tmp / "Sync" / "Dashboard" / "email_log.jsonl"
        once = len(log.read_text().splitlines())
        inbox.write_text("# Email Inbox\n", encoding="utf-8")  # the next pull pruned the batch
        kept, _ = emails_mod.build_emails(tmp, now, keep_log=True)
        later, _ = emails_mod.build_emails(tmp, at("2026-11-26"), keep_log=True)  # the 10 Nov entry is over 15 days old
        dry_tmp = Path(tempfile.mkdtemp(prefix="v2emails-dry-"))
        (dry_tmp / "_CHATGPT").mkdir()
        (dry_tmp / "_CHATGPT" / "email_inbox.md").write_text(email_inbox_text(), encoding="utf-8")
        dry, _ = emails_mod.build_emails(dry_tmp, now)
        wrote = (dry_tmp / "Sync").exists()
        shutil.rmtree(dry_tmp, ignore_errors=True)
        check("test_emails_log_keeps_once_and_prunes",
              once == 3 and len(kept["entries"]) == 3 and [e["tier"] for e in kept["entries"]] == [1, 4, 3]
              and [e["tier"] for e in later["entries"]] == [1, 4] and len(log.read_text().splitlines()) == 2
              and len(dry["entries"]) == 3 and not wrote,
              (once, kept, later, wrote))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_emails_page_safe():
    src = (APP / "js" / "pages" / "emails.js").read_text()
    app = (APP / "js" / "app.js").read_text()
    check("test_emails_page_safe",
          "innerHTML" not in src and "href" not in src and "fetch(" not in src and "data-post" not in src
          and 'const view = { range: "2", sort: "newest", showTier4: false };' in src
          and '{ id: "emails", label: "Emails", page: emailsPage }' in app
          and '{ id: "systems", label: "Systems", page: systems, more: true }' in app)


def run(check_fn) -> None:
    global CHECK
    CHECK = check_fn
    for fn in (test_schema2_keys_present, test_period_for_each_calendar_period, test_now_orders_exams_before_deadlines,
               test_now_limits_to_four, test_now_first_card_14_nov, test_now_vacation_cards, test_needs_you_question,
               test_needs_you_confirm_done_window, test_needs_you_unread_email, test_needs_you_unknown_and_verdict,
               test_agenda_passthrough_keeps_cancelled, test_agenda_cli_arguments, test_tool_failure_is_a_warning,
               test_missing_board_no_warning, test_changes_newest_first, test_free_hours_between,
               test_app_written_with_data, test_token_contrast, test_pill_tint_contrast, test_no_colour_literals_outside_tokens,
               test_server_rejections, test_appends_valid_line, test_index_token_and_static, test_binds_loopback_only,
               test_rebuild_rate_limited, test_applier_mappings, test_applier_marks_failure, test_applier_detail_from_ledger_json,
               test_applier_only_new_lines,
               # Phase 2
               test_week_expect_14_nov, test_week_expect_9_nov, test_exam_day_is_high, test_cancelled_class_not_committed,
               test_required_event_is_committed, test_planner_counts_canvas_and_ledger_deadlines, test_runway_includes_exams,
               test_week_key_shape, test_app_data_schema2_only, test_app_file_written_by_build,
               test_modules_components_from_modules_md, test_notes_list_paths, test_modules_from_fixture,
               test_module_overdue_and_canvas_counts, test_opportunities_from_board,
               # Phase 3
               test_single_file_has_no_inputs, test_single_file_has_no_study_data, test_bundle_every_module_once,
               test_bundle_rejects_what_it_cannot_convert, test_single_file_written_by_build,
               test_legacy_route_served_locked_down, test_study_legacy_saved_date, test_brief_health, test_thermal_log,
               test_inbox_failures_never_show_text, test_recent_failures, test_systems_rows_brief_alert,
               test_opportunities_shortlist_passthrough,
               # Follow-up after Scout Phase 4
               test_opportunity_buttons_post_verdict, test_no_requires_reason, test_export_has_no_verdict_buttons,
               # Study Engine v3 Phase 3
               test_inbox_accepts_attempt, test_inbox_rejects_bad_attempt, test_api_study_serves_export,
               test_api_study_empty_when_missing, test_study_page_treats_missing_as_no_export, test_export_has_no_study_data, test_study_nav_no_longer_frames_legacy,
               test_mathjax_copied_with_app,
               # Notes from any semester folder (proposal 2026-12-12-dashboard-notes-any-semester)
               test_notes_dir_latest_semester, test_notes_dir_orders_by_number, test_notes_dir_ignores_other_folders,
               test_notes_dir_missing_documents, test_build_notes_from_second_semester,
               # Home brief, What changed cap, Systems cards (proposal 2026-12-12-dashboard-home-brief-and-fixes)
               test_brief_text_kept_whole, test_dl_rule_covers_cards, test_what_changed_cap_and_full_list,
               test_home_draws_latest_brief_safely,
               test_calendar_category_rule, test_calendar_tokens_contrast, test_calendar_on_week_page,
               test_motion_tokens_and_reduced_motion, test_tap_highlight_off, test_dialog_closes_softly, test_brief_sections_fold,
               test_emails_parse_inbox, test_emails_log_keeps_once_and_prunes, test_emails_page_safe,
               # Housekeeping audit, 12 Dec 2026
               test_now_opportunity_link_http_only):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - one broken test never hides the rest
            import traceback
            CHECK(fn.__name__, False, f"crashed: {exc.__class__.__name__}: {exc}\n{traceback.format_exc()}")

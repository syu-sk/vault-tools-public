"""
L0 fetcher — imap_gmail. Reads Gmail over IMAP using Gmail's X-GM-RAW
search extension, so a sources.md Target cell can just be a normal Gmail
search string (e.g. 'label:job-alerts newer_than:2d') — the same syntax
the user would type into Gmail's own search box. Returns raw items, verbatim,
no interpretation (proposal §4.0's L0 contract).

Auth: a Gmail app password read from macOS Keychain — never the vault
(proposal §8.3). This can only ever be exercised for real on the user's Mac;
Claude's shells have no route to imap.gmail.com (network egress) and no
mailbox to read regardless. Tested here only via the _imap_client
injection point (see tests/run_tests.py).
"""
import os
import email
import email.utils
import re
import subprocess
from datetime import datetime, timedelta, timezone
from email.header import decode_header

import sanitize

SGT = timezone(timedelta(hours=8))
IMAP_HOST = "imap.gmail.com"
KEYCHAIN_SERVICE = "scout-gmail"
IMAP_TIMEOUT = 30  # seconds -- see fetch()'s real-connection branch below


def read_app_password(account):
    """Reads the Gmail app password from macOS Keychain via the `security`
    CLI. Returns None (never raises) if `security` isn't available or
    nothing is stored yet, so an unconfigured source degrades to a clear
    per-source RuntimeError in fetch() rather than an unhandled crash."""
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
            capture_output=True, text=True, timeout=10,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def _to_text(raw, charset):
    """Bytes as text. An encoding Python does not know is read as UTF-8, so one odd email cannot fail its source."""
    try:
        return raw.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _decode(value):
    if not value:
        return ""
    parts = decode_header(value)
    out = []
    for text, enc in parts:
        out.append(_to_text(text, enc) if isinstance(text, bytes) else text)
    return "".join(out)


def _extract_body(msg):
    if msg.is_multipart():
        for part in msg.walk():
            disp = str(part.get("Content-Disposition", ""))
            if part.get_content_type() == "text/plain" and "attachment" not in disp:
                charset = part.get_content_charset()
                payload = part.get_payload(decode=True)
                return _to_text(payload, charset) if payload else ""
        return ""
    charset = msg.get_content_charset()
    payload = msg.get_payload(decode=True)
    return _to_text(payload, charset) if payload else ""


# 2026-09-15: LinkedIn's job-alert plain-text body always contains one or
# more real "view this job" links -- https://www.linkedin.com/comm/jobs/view/
# <numeric id>/?trackingId=... -- confirmed against a live email via a
# one-off diagnostic script run on the user's Mac (Claude's shells have no
# IMAP route to verify this directly). The first match in reading order is
# the job the alert is actually about; any further matches are "you might
# also like" suggestions further down the same email.
# 2026-12-11 (scout v2 §11, Phase 4 review): the query string carries a
# one-time sign-in token (otpToken), so it is no longer kept. The link is
# stored as https://www.linkedin.com/jobs/view/<id>/ and every URL in the
# body is cleaned by sanitize.clean_text before anything is stored.
#
# JobStreet's alert emails wrap EVERY link (including footer/unsubscribe)
# through an opaque click-tracking redirect (url.jobstreet.com/ss/c/...)
# with no distinguishing path structure, so there's no way to pick out
# "the job link" by pattern alone -- would need to actually resolve each
# redirect via a live HTTP request against a real job-alert sample, which
# hasn't been done yet (the one sample pulled during diagnosis turned out
# to be a non-job marketing email, not representative). Deferred; url
# stays None for jobstreet_alerts-sourced items for now, same as before.
_LINKEDIN_JOB_URL_RE = re.compile(
    r"https://(?:[a-z]{2,3}\.)?linkedin\.com/(?:comm/)?jobs/view/\d+[^\s<>]*"
)


_DASH_LINE_RE = re.compile(r"^-{5,}\s*$")


def split_linkedin_cards(body_text):
    """Proposal 2026-12-17-scout-fit-facts Phase 3. A LinkedIn alert email
    lists several jobs as cards (title, company, location, an optional
    line, "View job: <url>"), separated by lines of dashes. Returns
    [{"title", "company", "location", "text", "url"}], or [] when the
    body has fewer than two LinkedIn job URLs. Cards with fewer than two
    lines or no URL are skipped."""
    if not body_text or len(_LINKEDIN_JOB_URL_RE.findall(body_text)) < 2:
        return []
    segments = body_text.replace("\r\n", "\n").split("View job:")
    cards = []
    for n, seg in enumerate(segments[:-1]):
        lines = seg.split("\n")
        start = 0
        for i, line in enumerate(lines):
            if _DASH_LINE_RE.match(line.strip()):
                start = i + 1
        if n == 0:
            for i, line in enumerate(lines):
                if "based on your alert" in line:
                    start = max(start, i + 1)
        card = [l.strip() for l in lines[start:] if l.strip()]
        m = _LINKEDIN_JOB_URL_RE.match(segments[n + 1].lstrip())
        if len(card) < 2 or not m:
            continue
        cards.append({
            "title": card[0],
            "company": card[1],
            "location": card[2] if len(card) > 2 else None,
            "text": "\n".join(card),
            "url": sanitize.clean_url(m.group(0)),
        })
    return cards


def _extract_job_url(body_text):
    """Best-effort link extraction from a fetched email's full plain-text
    body (call this on the UNTRUNCATED body, not raw_text, since a match
    could sit past the 1200-char point where raw_text gets cut). Returns
    the first recognized job-posting URL, or None if nothing matched --
    None here means the same thing it always has (no_link flag at
    normalize time), not an error."""
    if not body_text:
        return None
    m = _LINKEDIN_JOB_URL_RE.search(body_text)
    return sanitize.clean_url(m.group(0)) if m else None


def _posted_at(msg):
    """The email's Date header in Singapore time, or None when missing or odd."""
    try:
        return email.utils.parsedate_to_datetime(msg.get("Date")).astimezone(SGT).isoformat(timespec="seconds")
    except (TypeError, ValueError, AttributeError, OverflowError):
        return None


def fetch(source_id, target, account=os.environ.get("VAULT_KEYCHAIN_ACCOUNT", "vault-tools"), _imap_client=None):
    """target: a Gmail search string (sources.md's Target cell) — passed
    straight through as X-GM-RAW. _imap_client: test injection point
    (an object with .select/.search/.fetch/.close/.logout) — production
    callers never pass this; when omitted, a real imaplib.IMAP4_SSL
    connection is opened and always closed again before returning.

    Returns a list of raw item dicts: {source_id, raw_title, raw_text,
    url, company, location, fetched_at}. company/location are always None
    here — Phase 1 doesn't parse alert-email bodies for structured fields
    beyond a link (formats differ per job board and belong to a later
    phase once real alert mail has actually been seen). url is populated
    on a best-effort basis via _extract_job_url() (2026-09-15) -- reliable
    for LinkedIn's plain-text job-view links, still None for JobStreet
    (its links are opaquely click-tracked with no recoverable pattern yet
    — see _extract_job_url's comment) and for any board this doesn't
    recognize; a None url still means the same no_link flag it always has
    at normalize time, this just narrows which sources actually hit it.
    """
    close_after = _imap_client is None
    client = _imap_client
    if client is None:
        password = read_app_password(account)
        if password is None:
            raise RuntimeError(
                f"no Gmail app password in Keychain for service '{KEYCHAIN_SERVICE}' "
                f"account '{account}' — run: "
                f"security add-generic-password -s {KEYCHAIN_SERVICE} -a {account} -w"
            )
        import imaplib

        # 2026-09-14: imaplib.IMAP4_SSL has NO timeout by default (plain
        # blocking socket) -- if Gmail's IMAP access isn't enabled for the
        # account, or a network path to imap.gmail.com:993 stalls, this used
        # to hang indefinitely with no way to tell what's stuck (caught live:
        # the user's first real --now run sat for 5+ minutes with no output).
        # A bounded timeout turns that into a clean socket.timeout, which
        # run_source() in scout.py already catches and reports as a normal
        # per-source error line -- same "never crash the whole run" contract
        # as everything else here, just with a ceiling on how long one
        # broken source gets to hang the rest.
        client = imaplib.IMAP4_SSL(IMAP_HOST, timeout=IMAP_TIMEOUT)
        client.login(account, password)

    items = []
    try:
        client.select("INBOX", readonly=True)
        typ, data = client.search(None, "X-GM-RAW", f'"{target}"')
        if typ != "OK":
            raise RuntimeError(f"IMAP search failed for target '{target}': {typ}")
        for msg_id in data[0].split():
            typ, msg_data = client.fetch(msg_id, "(RFC822)")
            if typ != "OK" or not msg_data or not msg_data[0]:
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            body_text = sanitize.clean_text(_extract_body(msg))
            posted_at = _posted_at(msg)
            cards = split_linkedin_cards(body_text) if source_id == "linkedin_alerts" else []
            if len(cards) >= 2:
                fetched_at = datetime.now(SGT).isoformat(timespec="seconds")
                for c in cards:
                    items.append({
                        "source_id": source_id,
                        "raw_title": f"{c['title']} at {c['company']}",
                        "raw_text": c["text"],
                        "full_text": c["text"],
                        "has_full_text": False,
                        "url": c["url"],
                        "company": c["company"],
                        "location": c["location"],
                        "fetched_at": fetched_at,
                        "posted_at": posted_at,
                    })
                continue
            items.append({
                "source_id": source_id,
                "raw_title": _decode(msg.get("Subject")),
                "raw_text": body_text[:1200],
                # scout v2 §4.3: these are alert cards, so a short body is
                # only a preview of the real posting
                "full_text": body_text[:20000],
                "has_full_text": len(body_text) >= 600,
                "url": _extract_job_url(body_text),
                "company": None,
                "location": None,
                "fetched_at": datetime.now(SGT).isoformat(timespec="seconds"),
                "posted_at": posted_at,
            })
    finally:
        if close_after:
            try:
                client.close()
                client.logout()
            except Exception:
                pass
    return items

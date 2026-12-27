"""
L0 fetcher — telegram_user. Reads public Telegram channels (sources.md's
Target cell: a comma-separated list of channel @handles, e.g.
"sginternship, internsg") via a Telethon *user* session, not a bot.
Returns raw items, verbatim, no interpretation (proposal §4.0's L0
contract) -- exactly the same shape as fetchers/imap_gmail.py and
fetchers/json_api.py produce, so normalize.py doesn't care which fetcher
an item came from.

Security posture (proposal §4/§8): meaningfully different from every
other credential in this project. The Watchdog/digest bot token
identifies a bot the user controls; this identifies the user's own Telegram
account. Two secrets (API ID + API hash, from my.telegram.org) live in
Keychain, same pattern as fetchers/imap_gmail.py's app password and
llm.py's provider keys. The *session file* Telethon creates on first login
is a bearer credential on its own -- anyone holding it can act as the user's
account without a password -- so it does NOT go in the vault at all (never
staged, never logged, never synced): it lives at SESSION_PATH below,
outside any Obsidian/iCloud-synced folder, and fetch() tightens it to
mode 0600 after every real connection.

Auth can only ever be exercised for real on the user's Mac, and the first
connection is interactive (Telethon prompts for phone number + the login
code Telegram sends) -- Claude's shells have neither a route to
Telegram's API nor the user's phone to receive that code, so this is a
one-time setup the user has to run himself (Control/controls.md, "Opportunity
Scout: Phase 3 setup"). Every run after that first login reuses the saved
session with no further interaction. Tested here only via the
_client_factory injection point (see tests/run_tests.py) -- telethon
itself is imported lazily, inside fetch(), specifically so this module
(and anything that imports it, i.e. scout.py) stays importable in any
environment that doesn't have telethon installed, tests included.

All fetched channel text is untrusted data, same as every other fetcher's
output (proposal §4.3) -- nothing here interprets or acts on message
content, it's just extracted verbatim into raw_title/raw_text for L3 to
later treat as data-never-instructions (llm.py's SYSTEM_PREAMBLE already
enforces that for every source uniformly; there is nothing
telegram_user.py needs to do differently here).
"""
import os
from datetime import datetime, timedelta, timezone

SGT = timezone(timedelta(hours=8))

TELEGRAM_API_ID_SERVICE = "scout-telegram-api-id"
TELEGRAM_API_HASH_SERVICE = "scout-telegram-api-hash"

# Outside the vault, deliberately (see module docstring) -- NOT under
# ~/vault, so it can never be picked up by Obsidian Sync/
# iCloud/git even by accident.
SESSION_PATH = os.path.expanduser("~/.opportunity_scout/telegram_user.session")

# proposal: "last N per channel per run" -- N was never pinned to a
# specific number, 20 is a reasonable default that keeps a single run
# cheap regardless of how many channels sources.md ends up listing.
MESSAGES_PER_CHANNEL = 20


try:
    from telethon.errors import FloodWaitError
except ImportError:
    class FloodWaitError(Exception):
        """Stand-in used only when telethon isn't installed. fetch()'s real
        (non-test-injected) path never reaches this -- it raises a clear
        RuntimeError first if telethon is missing. This exists purely so
        the module (and anything importing it, e.g. scout.py) stays
        importable without telethon on the classpath, and so tests have a
        concrete, real exception class to raise/catch either way."""
        def __init__(self, seconds=0):
            self.seconds = seconds
            super().__init__(f"FloodWaitError: retry after {seconds}s")


def read_keychain_secret(service, account=os.environ.get("VAULT_KEYCHAIN_ACCOUNT", "vault-tools")):
    """Mirrors fetchers/imap_gmail.py's read_app_password / llm.py's
    read_keychain_secret: `security` CLI, never raises, returns None (not
    an exception) when nothing is stored yet or `security` isn't on this
    machine at all -- this can only ever resolve to a real value on
    the user's own Mac."""
    import subprocess
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True, text=True, timeout=10,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def _posted_at(msg):
    """The message's own date in Singapore time, or None. Editing a message keeps it."""
    date = getattr(msg, "date", None)
    return date.astimezone(SGT).isoformat(timespec="seconds") if isinstance(date, datetime) else None


def _parse_channels(target):
    return [c.strip().lstrip("@") for c in target.split(",") if c.strip()]


def fetch(source_id, target, account=os.environ.get("VAULT_KEYCHAIN_ACCOUNT", "vault-tools"), _client_factory=None):
    """target: sources.md's Target cell -- a comma-separated list of public
    channel @handles (leading @ optional, stripped either way), e.g.
    "sginternship, internsg". _client_factory: test injection point -- a
    zero-arg callable returning an object usable as `with obj:` and
    exposing .get_messages(channel, limit=N) -> list of objects with
    .id/.text; production callers never pass this.

    Returns a list of raw item dicts: {source_id, raw_title, raw_text,
    url, company, location, fetched_at}. company/location are always None
    (message text needs L3/LLM extraction, same as every other fetcher).
    url is a real, permanent, resolvable https://t.me/<channel>/<id> link
    for every item -- unlike imap_gmail.py's best-effort extraction, a
    public channel's post permalink is always constructible, so no item
    from this fetcher should ever carry the no_link flag. Media-only
    messages with no caption text are skipped entirely ("text messages
    only", per the proposal) -- there's nothing for L3 to read otherwise.
    A channel that hits Telegram's flood-wait limit is skipped for this
    run only (never a synchronous sleep inside a scheduled job -- proposal:
    "FloodWaitError respected with sleep-and-skip") and picked back up
    automatically next run; every other channel in the same call still
    gets a chance to contribute items.
    """
    channels = _parse_channels(target)
    now = datetime.now(SGT).isoformat(timespec="seconds")

    if _client_factory is None:
        api_id = read_keychain_secret(TELEGRAM_API_ID_SERVICE, account)
        api_hash = read_keychain_secret(TELEGRAM_API_HASH_SERVICE, account)
        if api_id is None or api_hash is None:
            raise RuntimeError(
                "no Telegram API credentials in Keychain -- see Control/controls.md, "
                "'Opportunity Scout: Phase 3 setup' for how to get an API ID/hash from "
                "my.telegram.org, then run: "
                f"security add-generic-password -s {TELEGRAM_API_ID_SERVICE} -a {account} -w "
                "<api_id>  and  "
                f"security add-generic-password -s {TELEGRAM_API_HASH_SERVICE} -a {account} -w "
                "<api_hash>"
            )
        try:
            from telethon.sync import TelegramClient
        except ImportError:
            raise RuntimeError(
                "telethon isn't installed -- run: pip3 install telethon "
                "(see Control/controls.md, 'Opportunity Scout: Phase 3 setup')"
            )
        os.makedirs(os.path.dirname(SESSION_PATH), mode=0o700, exist_ok=True)
        client = TelegramClient(SESSION_PATH, int(api_id), api_hash)
    else:
        client = _client_factory()

    items = []
    try:
        with client:
            for channel in channels:
                try:
                    messages = client.get_messages(channel, limit=MESSAGES_PER_CHANNEL)
                except FloodWaitError:
                    continue
                for msg in messages:
                    text = (getattr(msg, "text", None) or "").strip()
                    if not text:
                        continue
                    lines = text.splitlines()
                    items.append({
                        "source_id": source_id,
                        "raw_title": lines[0].strip() if lines else "",
                        "raw_text": text,
                        "full_text": text[:20000],  # scout v2 §4.3
                        "url": f"https://t.me/{channel}/{msg.id}",
                        "company": None,
                        "location": None,
                        "fetched_at": now,
                        "posted_at": _posted_at(msg),
                    })
    finally:
        if _client_factory is None and os.path.exists(SESSION_PATH):
            # tighten permissions after every real connection -- Telethon
            # itself doesn't guarantee 0600 on the session file it writes.
            try:
                os.chmod(SESSION_PATH, 0o600)
            except OSError:
                pass

    return items

#!/usr/bin/env python3
"""serve.py — the dashboard's local server (proposal 2026-11-16-dashboard-v2, §4.1, §4.2, §4.10).

Binds 127.0.0.1:8765 only and serves VAULT/Dashboard/app/ (written by build.py).

  GET  /api/health    server state, data age and the inbox's applied/failed/pending counts
  GET  /api/study     VAULT/Study/_export/study_v3.json as it is (study-engine-v3 §4.5); local only, never in
                      data.json or the single-file export; no parameters. With no export: 200
                      {"modules": [], "missing": true}, not a 404, so the browser logs no error
  POST /api/inbox     one JSON object -> one line in VAULT/Sync/Inbox/inbox.jsonl, then apply_inbox.py
  POST /api/rebuild   runs build.py --now, at most once per 30 seconds

Every POST needs: Origin http://127.0.0.1:8765 or http://localhost:8765; X-Vault-Token equal to the
token generated at start (secrets.token_hex(16)) and put into index.html in place of __VAULT_TOKEN__;
a body under 4 KB. /api/inbox also checks the type and every field (apply_inbox.validate). Anything
else is 400 and writes nothing. The server never executes anything from a body and never takes a
path from one. A Host header other than 127.0.0.1:8765 or localhost:8765 is refused (DNS rebinding).

Run: /usr/local/bin/python3 -B serve.py [--vault-root PATH]   (launchd: com.example.vaultserver)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apply_inbox  # noqa: E402  (same tool: the validator and the inbox paths)

HOST = "127.0.0.1"
PORT = 8765
ALLOWED_ORIGINS = (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")
ALLOWED_HOSTS = (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
TOKEN_PLACEHOLDER = "__VAULT_TOKEN__"
REBUILD_MIN_INTERVAL = 30.0
REBUILD_TIMEOUT_SECONDS = 180
PYTHON = apply_inbox.PYTHON
SGT = apply_inbox.SGT

# style-src allows inline styles (the user, 12 Dec 2026, study-engine-v3 Phase 3): MathJax injects its own stylesheet.
# Scripts stay same-origin only, and untrusted text is always set with textContent, never parsed as HTML.
CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; frame-ancestors 'none'"
# The frozen copy of the old Study tab (Dashboard/study-legacy.html, proposal §4.6 Phase 3) is one generated page
# with inline script and style, shown in a frame by the Study page until Phase 4. It may run its own inline code
# and nothing else: no network at all (so it cannot reach /api/*), no forms, no other origin may frame it.
LEGACY_URL = "/study-legacy.html"
LEGACY_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
              "font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8",
}
NO_STORE = ("index.html", "data.json")


def _vault_root():
    """Where the Obsidian vault is. OBS_VAULT_ROOT wins; then
    the usual folders. Never raises."""
    for c in (os.environ.get("OBS_VAULT_ROOT"), os.path.expanduser("~/vault"),
              os.path.expanduser("~/Documents/vault")):
        if c and os.path.isdir(c):
            return os.path.abspath(c)
    return os.path.expanduser("~/vault")


def _now_iso() -> str:
    return _dt.datetime.now(SGT).isoformat(timespec="seconds")


def default_run_applier(vault_root: Path) -> None:
    subprocess.run([PYTHON, "-B", str(HERE / "apply_inbox.py"), "--vault-root", str(vault_root)],
                   capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)


def default_run_rebuild(vault_root: Path) -> int:
    p = subprocess.run([PYTHON, "-B", str(HERE / "build.py"), "--vault-root", str(vault_root), "--now"],
                       capture_output=True, text=True, timeout=REBUILD_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
    return p.returncode


class ServerState:
    """Everything a request handler needs. Tests build one with stub runners and a temp vault."""

    def __init__(self, vault_root: Path, token: str | None = None, run_applier=None, run_rebuild=None,
                 clock=time.monotonic, applier_async: bool = True):
        self.vault_root = Path(vault_root)
        self.app_dir = self.vault_root / "Dashboard" / "app"
        self.token = token or secrets.token_hex(16)
        self.run_applier = run_applier or default_run_applier
        self.run_rebuild = run_rebuild or default_run_rebuild
        self.clock = clock
        self.applier_async = applier_async
        self.started = _now_iso()
        self.append_lock = threading.Lock()
        self.rebuild_lock = threading.Lock()
        self.last_rebuild_at: float | None = None
        self.last_rebuild_iso: str | None = None
        self._applier_lock = threading.Lock()
        self._applier_wanted = False
        self._applier_running = False

    # -- inbox
    def append(self, clean: dict) -> int:
        """Appends one line and returns its 1-based line number."""
        path = apply_inbox.inbox_path(self.vault_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": _now_iso(), **clean}, ensure_ascii=False, separators=(",", ":"))
        with self.append_lock:
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            if existing and not existing.endswith("\n"):
                line = "\n" + line  # never glue onto a partial last line
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            return (existing + line + "\n").count("\n")  # the file now ends with a newline

    def kick_applier(self) -> None:
        """Runs apply_inbox.py, one run at a time; a request during a run causes one more run after it."""
        with self._applier_lock:
            self._applier_wanted = True
            if self._applier_running:
                return
            self._applier_running = True
        if self.applier_async:
            threading.Thread(target=self._applier_loop, daemon=True).start()
        else:
            self._applier_loop()

    def _applier_loop(self) -> None:
        while True:
            with self._applier_lock:
                if not self._applier_wanted:
                    self._applier_running = False
                    return
                self._applier_wanted = False
            try:
                self.run_applier(self.vault_root)
            except Exception:  # noqa: BLE001 - the server keeps running; the line stays pending
                pass

    # -- rebuild
    def try_rebuild(self) -> tuple[int, dict]:
        with self.rebuild_lock:
            now = self.clock()
            if self.last_rebuild_at is not None and now - self.last_rebuild_at < REBUILD_MIN_INTERVAL:
                wait = int(REBUILD_MIN_INTERVAL - (now - self.last_rebuild_at)) + 1
                return 429, {"ok": False, "error": "rebuilt less than 30 seconds ago", "retry_after": wait}
            self.last_rebuild_at = now
            self.last_rebuild_iso = _now_iso()
            try:
                rc = self.run_rebuild(self.vault_root)
            except Exception as exc:  # noqa: BLE001
                return 500, {"ok": False, "error": f"rebuild failed ({exc.__class__.__name__})"}
            return (200, {"ok": True}) if rc == 0 else (500, {"ok": False, "error": f"build.py exit {rc}"})

    # -- health
    def health(self) -> dict:
        applied = apply_inbox.read_applied(self.vault_root)
        lines = 0
        path = apply_inbox.inbox_path(self.vault_root)
        if path.exists():
            lines = sum(1 for ln in path.read_text(encoding="utf-8").split("\n") if ln.strip())
        failed = sorted((int(k), v) for k, v in applied.items() if not v.get("ok"))
        generated = None
        try:
            generated = json.loads((self.app_dir / "data.json").read_text(encoding="utf-8")).get("generated_at")
        except (OSError, ValueError, AttributeError):
            pass
        return {
            "ok": True, "started": self.started, "data_generated_at": generated,
            "last_rebuild": self.last_rebuild_iso,
            "inbox": {"lines": lines, "applied": sum(1 for v in applied.values() if v.get("ok")),
                      "failed": len(failed), "pending": max(0, lines - len(applied)),
                      "recent_failures": [{"line": n, **v} for n, v in failed[-5:]]},
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "VaultServer/1"
    sys_version = ""

    @property
    def state(self) -> ServerState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # one short line per request, no bodies, no tokens
        sys.stderr.write(f"{_now_iso()} {self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}\n")

    # -- responses
    def _headers(self, status: int, ctype: str, length: int, no_store: bool, csp: str = CSP) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Content-Security-Policy", csp)
        self.send_header("X-Frame-Options", "SAMEORIGIN" if csp == LEGACY_CSP else "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store" if no_store else "no-cache")
        self.end_headers()

    def _json(self, status: int, obj: dict) -> None:
        body = json.dumps(obj).encode("utf-8")
        self._headers(status, CONTENT_TYPES[".json"], len(body), True)
        self.wfile.write(body)

    def _host_ok(self) -> bool:
        return (self.headers.get("Host") or "") in ALLOWED_HOSTS

    # -- GET
    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            return self._json(400, {"ok": False, "error": "bad host"})
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path == "/api/health":
            return self._json(200, self.state.health())
        if path == "/api/study":
            return self._study()
        if path.startswith("/api/"):
            return self._json(404, {"ok": False, "error": "not found"})
        if path == LEGACY_URL:
            return self._legacy()
        self._static(path)

    def _study(self) -> None:
        target = self.state.vault_root / "Study" / "_export" / "study_v3.json"
        try:
            body = target.read_bytes()
        except OSError:
            return self._json(200, {"modules": [], "missing": True})
        self._headers(200, CONTENT_TYPES[".json"], len(body), True)
        self.wfile.write(body)

    def _legacy(self) -> None:
        target = self.state.app_dir.parent / "study-legacy.html"
        if not target.is_file():
            return self._json(404, {"ok": False, "error": "not found"})
        body = target.read_bytes()
        self._headers(200, "text/html; charset=utf-8", len(body), True, csp=LEGACY_CSP)
        self.wfile.write(body)

    def do_HEAD(self):  # noqa: N802
        self._json(405, {"ok": False, "error": "method not allowed"})

    def _static(self, url_path: str) -> None:
        rel = url_path.lstrip("/") or "index.html"
        if rel.endswith("/"):
            rel += "index.html"
        root = self.state.app_dir.resolve()
        try:
            target = (root / rel).resolve()
            target.relative_to(root)
        except (ValueError, OSError):
            return self._json(404, {"ok": False, "error": "not found"})
        if any(part.startswith(".") for part in target.relative_to(root).parts) or not target.is_file():
            return self._json(404, {"ok": False, "error": "not found"})
        ctype = CONTENT_TYPES.get(target.suffix.lower())
        if ctype is None:
            return self._json(404, {"ok": False, "error": "not found"})
        body = target.read_bytes()
        if target.name == "index.html" and target.parent == root:
            body = body.replace(TOKEN_PLACEHOLDER.encode(), self.state.token.encode())
        self._headers(200, ctype, len(body), target.name in NO_STORE)
        self.wfile.write(body)

    # -- POST
    def _post_checks(self) -> tuple[bytes | None, str]:
        if not self._host_ok():
            return None, "bad host"
        if (self.headers.get("Origin") or "") not in ALLOWED_ORIGINS:
            return None, "bad origin"
        token = self.headers.get("X-Vault-Token") or ""
        if not hmac.compare_digest(token.encode(), self.state.token.encode()):
            return None, "bad token"
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return None, "bad length"
        if length < 0 or length >= apply_inbox.MAX_BODY_BYTES:
            return None, "body too large"
        return self.rfile.read(length), ""

    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path not in ("/api/inbox", "/api/rebuild"):
            return self._json(404, {"ok": False, "error": "not found"})
        body, why = self._post_checks()
        if body is None:
            return self._json(400, {"ok": False, "error": why})
        if path == "/api/rebuild":
            status, obj = self.state.try_rebuild()
            return self._json(status, obj)
        try:
            obj = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._json(400, {"ok": False, "error": "body is not JSON"})
        clean, why = apply_inbox.validate(obj)
        if clean is None:
            return self._json(400, {"ok": False, "error": why})
        try:
            line = self.state.append(clean)
        except OSError as exc:
            return self._json(500, {"ok": False, "error": f"could not write the inbox ({exc.__class__.__name__})"})
        self.state.kick_applier()
        return self._json(200, {"ok": True, "line": line})


def make_server(state: ServerState, port: int = PORT) -> ThreadingHTTPServer:
    """Always binds HOST (127.0.0.1); there is deliberately no way to pass another address."""
    srv = ThreadingHTTPServer((HOST, port), Handler)
    srv.daemon_threads = True
    srv.state = state  # type: ignore[attr-defined]
    return srv


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="The dashboard's local server (127.0.0.1:8765).")
    p.add_argument("--vault-root", type=Path, default=Path(_vault_root()))
    args = p.parse_args(argv)
    state = ServerState(args.vault_root.resolve())
    srv = make_server(state)
    sys.stderr.write(f"{_now_iso()} serving {state.app_dir} on http://{HOST}:{PORT}\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

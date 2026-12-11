#!/usr/bin/env python3
"""Agent Dashboard: a local page to monitor, restart, stop and diagnose your agents.

    python3 server.py        ->  http://127.0.0.1:8780/?t=<token>    (macOS)
    python server.py                                                 (Windows; or run AgentDashboard.exe)

Binds to 127.0.0.1 only. Every request needs the token (kept in
~/.agent-dashboard/token) and a localhost Host header, so other sites in your
browser can't drive it.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import agents
import diagnose
import history
import notify
import updater
import register
import sprites

PORT = int(os.environ.get("AGENT_DASHBOARD_PORT", "8780"))
# In the Windows exe the page files are unpacked next to the bundle, not next to this file.
HERE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).parent)
agents.STATE_DIR.mkdir(parents=True, exist_ok=True)
TOKEN_FILE = agents.STATE_DIR / "token"
if not TOKEN_FILE.exists():
    TOKEN_FILE.write_text(secrets.token_urlsafe(24), encoding="utf-8")
    try:
        TOKEN_FILE.chmod(0o600)  # harmless on Windows, where the profile folder is already private
    except OSError:
        pass
TOKEN = TOKEN_FILE.read_text(encoding="utf-8").strip()
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentDashboard"

    def log_message(self, *a):
        pass

    # -- plumbing
    def _send(self, code: int, body: bytes, ctype="application/json", headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (headers or {}):
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, default=str).encode())

    def _authorized(self, query: dict) -> bool:
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            return False
        tok = self.headers.get("X-Token") or (query.get("t") or [""])[0]
        return secrets.compare_digest(tok, TOKEN)

    def _cookie_ok(self) -> bool:
        """The page itself (GET /) also accepts the session cookie set on first load, so a plain
        reload (F5, Ctrl+R) still works after app.js removes the token from the address bar. Only the
        page uses it; every API call still needs the token header."""
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            return False
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "ad_session" and secrets.compare_digest(v, TOKEN):
                return True
        return False

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    # -- routes
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._authorized(q) and not (u.path == "/" and self._cookie_ok()):
            return self._send(403, b"Forbidden", "text/plain")
        if u.path == "/":
            page = (HERE / "index.html").read_text(encoding="utf-8").replace("<!--APP_JS-->", (HERE / "app.js").read_text(encoding="utf-8"))
            cookie = {"Set-Cookie": f"ad_session={TOKEN}; Path=/; HttpOnly; SameSite=Strict"}
            return self._send(200, page.encode(), "text/html; charset=utf-8", cookie)
        if u.path == "/prototype":
            proto = HERE / "prototype" / "index.html"  # not shipped in every build
            if not proto.exists():
                return self._send(404, b"Not found", "text/plain")
            return self._send(200, proto.read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/update":
            return self._json(updater.check())
        if u.path == "/api/agents":
            return self._json({"agents": agents.discover_all(), "notes": agents.load_notes(), "platform": sys.platform,
                               "strips": history.strips(24), "history_since": history.first_ts()})
        if u.path == "/api/notifications":
            return self._json({"settings": notify.settings(), "alerts": notify.alerts()})
        if u.path == "/api/quiet":
            return self._json(agents.get_quiet())
        if u.path == "/api/sprites":
            return self._json({"enabled": sprites.enabled()})
        if u.path == "/api/sprite":
            n = sprites.parse_number((q.get("n") or [""])[0])
            data = sprites.get(n) if n else None
            if data is None:
                return self._send(404, b"Not found", "text/plain")
            return self._send(200, data, "image/gif", {"Cache-Control": "private, max-age=86400"})
        if u.path == "/api/timeline":
            rng = min(max(int((q.get("range") or ["86400"])[0]), 3600), 30 * 86400)
            return self._json(history.timeline(rng))
        if u.path == "/api/search":
            kind, text = (q.get("kind") or ["skill"])[0], (q.get("q") or [""])[0]
            if kind == "skill":
                return self._json(agents.search_skills(text, helpers=(q.get("helpers") or ["0"])[0] == "1"))
            return self._json({"results": agents.search(kind, text)})
        if u.path == "/api/analytics":
            aid = (q.get("id") or [""])[0]
            rng = min(max(int((q.get("range") or ["86400"])[0]), 3600), 30 * 86400)
            return self._json(history.analytics(aid, rng))
        if u.path == "/api/logs":
            a = agents.find((q.get("id") or [""])[0])
            if not a:
                return self._json({"error": "Unknown agent"}, 404)
            return self._json({"logs": [{"path": p, "text": agents.tail(p)} for p in a["logs"]]})
        if u.path == "/api/diagnose/stream":
            return self._stream((q.get("job") or [""])[0], int((q.get("from") or ["0"])[0]))
        self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        u = urlparse(self.path)
        if not self._authorized(parse_qs(u.query)):
            return self._send(403, b"Forbidden", "text/plain")
        body = self._body()
        if u.path == "/api/action":
            a = agents.find(body.get("id", ""))
            if not a:
                return self._json({"ok": False, "message": "Unknown agent"}, 404)
            ok, msg = agents.act(a, body.get("action", ""))
            history.log_event(a["id"], "action", f"{body.get('action')}: {'ok' if ok else msg}")
            return self._json({"ok": ok, "message": msg})
        if u.path == "/api/diagnose":
            return self._diagnose(body)
        if u.path == "/api/notes":
            agents.save_note(str(body.get("id", ""))[:200], str(body.get("text", "")))
            return self._json({"ok": True})
        if u.path == "/api/register":
            ok, msg, rid = register.add_item(
                body.get("kind", ""), body.get("name", ""), body.get("path", ""), body.get("description", ""),
                body.get("version_file"), body.get("version_key") or "version", body.get("version_git"),
                body.get("version_url"), body.get("heartbeat"), body.get("max_age_secs"),
                body.get("process_match"), body.get("uses"), "user")
            if ok and body.get("note"):
                agents.save_note(rid, body["note"])
            return self._json({"ok": ok, "message": msg, "id": rid}, 200 if ok else 400)
        if u.path == "/api/skills/hide":
            agents.set_skill_hidden(str(body.get("key", ""))[:200], bool(body.get("hide", True)))
            return self._json({"ok": True})
        if u.path == "/api/skills/restore":
            agents.restore_hidden_skills()
            return self._json({"ok": True})
        if u.path == "/api/update/check":
            return self._json(updater.check(force=True))
        if u.path == "/api/update/install":
            ok, msg = updater.install()
            return self._json({"ok": ok, "message": msg})
        if u.path == "/api/sprites":
            return self._json({"enabled": sprites.set_enabled(body.get("enabled") is True)})
        if u.path == "/api/quiet":
            try:
                return self._json({"ok": True, "quiet": agents.set_quiet(body.get("days", []), body.get("dates", []))})
            except ValueError as e:
                return self._json({"ok": False, "message": str(e)}, 400)
        if u.path == "/api/notifications":
            return self._json({"settings": notify.save_settings(body)})
        if u.path == "/api/notifications/test":
            ok = notify.send("Agent Dashboard", "This is a test notification. If you can read it, alerts work.")
            return self._json({"ok": ok, "message": "Sent." if ok else "The system refused it. Check System Settings > Notifications."})
        if u.path == "/api/describe":
            a = agents.find(str(body.get("id", "")))
            text = str(body.get("text", ""))[:500]
            if not a:
                return self._json({"ok": False, "message": "Unknown agent"}, 404)
            if a["id"].startswith("reg:"):
                ok = register.set_description(a["id"], text)
            else:
                agents.save_config_for(a["label"], description=text.strip() or None)
                ok = True
            return self._json({"ok": ok})
        if u.path == "/api/unregister":
            ok = register.remove_by_id(str(body.get("id", "")))
            return self._json({"ok": ok, "message": "Removed from the dashboard." if ok else "Not registered."})
        if u.path == "/api/config":
            a = agents.find(body.get("id", ""))
            if not a or a["kind"] != "launchd":
                return self._json({"ok": False, "message": "Only scheduled jobs have settings."}, 400)
            hb = (body.get("heartbeat") or "").strip()
            if hb and not Path(os.path.expanduser(hb)).exists():
                return self._json({"ok": False, "message": f"Not found: {hb}"}, 400)
            fields = {"heartbeat": hb or None, "sends_email": bool(body.get("sends_email")) or None}
            if body.get("max_run_secs") not in (None, ""):
                fields["max_run_secs"] = int(body["max_run_secs"])
            if body.get("late_after_secs") not in (None, ""):
                fields["late_after_secs"] = int(body["late_after_secs"])
            codes = [c for c in re.split(r"[,\s]+", str(body.get("ok_exit_codes") or "")) if c]
            if not all(re.fullmatch(r"-?\d+", c) for c in codes):
                return self._json({"ok": False, "message": "Exit codes must be numbers, separated by commas."}, 400)
            fields["ok_exit_codes"] = [int(c) for c in codes] or None
            agents.save_config_for(a["label"], **fields)
            return self._json({"ok": True, "message": "Saved."})
        if u.path == "/api/find":
            job = diagnose.start_find(body.get("kind", "skill"), str(body.get("q", ""))[:300])
            return self._json({"job": job.id})
        self._send(404, b"Not found", "text/plain")

    def _diagnose(self, body: dict):
        a = agents.find(body.get("id", ""))
        if not a:
            return self._json({"error": "Unknown agent"}, 404)
        job = diagnose.JOBS.get(body.get("job") or diagnose.BY_AGENT.get(a["id"], ""))
        text = (body.get("message") or "").strip()
        if body.get("stop") and job:
            diagnose.stop(job)
            return self._json({"job": job.id})
        if job and text:
            try:
                diagnose.reply(job, text, a.get("cwd"))
            except RuntimeError as e:
                return self._json({"error": str(e)}, 409)
        elif not job or body.get("fresh"):
            job = diagnose.start(a)
        return self._json({"job": job.id})

    def _stream(self, job_id: str, start: int):
        job = diagnose.JOBS.get(job_id)
        if not job:
            return self._send(404, b"Unknown job", "text/plain")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        i = start
        try:
            while True:
                with job.cond:
                    while i >= len(job.events):
                        job.cond.wait(timeout=15)
                        if i >= len(job.events):
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                    batch = job.events[i:]
                for ev in batch:
                    self.wfile.write(f"id: {i}\ndata: {json.dumps(ev)}\n\n".encode())
                    i += 1
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def make_server() -> ThreadingHTTPServer:
    """Bind to localhost only and start the history sampler."""
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    history.SAMPLER.start()
    return srv


def start_in_thread() -> ThreadingHTTPServer:
    """Run the server on a background thread (the Windows app does this beside its window)."""
    srv = make_server()
    threading.Thread(target=srv.serve_forever, daemon=True, name="dashboard-server").start()
    return srv


def main():
    srv = make_server()
    print(f"Agent Dashboard: http://127.0.0.1:{PORT}/?t={TOKEN}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()

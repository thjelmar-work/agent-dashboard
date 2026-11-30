"""Alerts when an agent fails, gets stuck, or runs late.

The sampler calls Notifier.process() after every sample. An alert fires once per incident, after the
problem shows up in two samples in a row (about a minute), so a one-off blip doesn't ping you. State
is saved, so restarting the dashboard doesn't repeat an alert you already got.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time

import agents

DEFAULTS = {"enabled": True, "failed": True, "stuck": True, "late": False, "recovered": False, "muted": []}
STATE_PATH = agents.STATE_DIR / "notify-state.json"
ALERTS_PATH = agents.STATE_DIR / "alerts.json"
CONFIRM_SAMPLES = 2
MAX_ALERTS = 60
PROBLEM = {"failed", "stuck", "late"}
GOOD = {"ok", "running"}


def settings() -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(agents.load_config().get("notifications", {}))
    cfg["muted"] = list(cfg.get("muted") or [])
    return cfg


def save_settings(changes: dict) -> dict:
    full = agents.load_config()
    cur = dict(DEFAULTS)
    cur.update(full.get("notifications", {}))
    for k in ("enabled", "failed", "stuck", "late", "recovered"):
        if k in changes:
            cur[k] = bool(changes[k])
    muted = set(cur.get("muted") or [])
    if changes.get("mute_id"):
        (muted.add if changes.get("mute", True) else muted.discard)(str(changes["mute_id"]))
    cur["muted"] = sorted(muted)
    full["notifications"] = cur
    agents.STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = agents.CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(full, indent=2), encoding="utf-8")
    tmp.replace(agents.CONFIG_PATH)
    return cur


def _clean(text: str, n: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(text or ""))[:n]


# A sender the app can plug in: backend(title, body, sound) -> bool. The Windows tray icon sets this so
# alerts come from its own icon. Leave it None to use the platform default below.
backend = None


def send(title: str, body: str, sound: bool = True) -> bool:
    """Show a desktop notification. Returns False if the platform can't (the UI then shows its own toast)."""
    title, body = _clean(title, 80), _clean(body, 220)
    if backend is not None:
        try:
            if backend(title, body, sound):
                return True
        except Exception as e:  # fall through to the platform default
            print("notification backend failed:", e, flush=True)
    if sys.platform == "darwin":
        # Pass text as arguments so quotes in an agent's name or error can't break out of the script.
        script = 'on run {t, b}\ndisplay notification b with title t' + (' sound name "Basso"' if sound else "") + "\nend run"
        code, _ = agents.run(["osascript", "-e", script, title, body], timeout=8)
        return code == 0
    if sys.platform == "win32":
        # A NotifyIcon balloon tip, which Windows shows as a toast. It needs no app ID and no admin rights.
        # The balloon has no sound switch, so `sound` is ignored here.
        import winsched
        return winsched.balloon(title, body)
    return False


def _load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(path, data) -> None:
    agents.STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def alerts() -> list[dict]:
    return _load(ALERTS_PATH, [])


def _log_alert(entry: dict) -> None:
    items = alerts()
    items.insert(0, entry)
    _save(ALERTS_PATH, items[:MAX_ALERTS])


class Notifier:
    def __init__(self):
        self.pending: dict[str, list] = {}      # id -> [status, consecutive samples]
        self.alerted: dict[str, str] = _load(STATE_PATH, {})  # id -> status we already alerted for

    def process(self, items: list[dict]) -> None:
        cfg = settings()
        changed = False
        for a in items:
            aid, status = a["id"], a["status"]
            if status in PROBLEM:
                prev = self.pending.get(aid)
                self.pending[aid] = [status, prev[1] + 1 if prev and prev[0] == status else 1]
                if self.pending[aid][1] >= CONFIRM_SAMPLES and self.alerted.get(aid) != status:
                    self.alerted[aid] = status
                    changed = True
                    if cfg["enabled"] and cfg.get(status) and aid not in cfg["muted"]:
                        self._alert(a, "problem")
            else:
                self.pending.pop(aid, None)
                # A retry that's still running doesn't end the incident. Only a healthy result does,
                # or an always-on agent coming back up.
                recovered = status == "ok" or (status == "running" and a.get("schedule") == "Always on")
                if aid in self.alerted and (recovered or status == "off"):
                    was = self.alerted.pop(aid)
                    changed = True
                    if recovered and cfg["enabled"] and cfg["recovered"] and cfg.get(was) and aid not in cfg["muted"]:
                        self._alert(a, "recovered")
        gone = [k for k in self.alerted if k not in {i["id"] for i in items}]
        for k in gone:
            self.alerted.pop(k)
            changed = True
        if changed:
            _save(STATE_PATH, self.alerted)

    def _alert(self, a: dict, kind: str) -> None:
        if kind == "recovered":
            title, body = f"{a['name']} recovered", "It's healthy again."
        else:
            title = f"{a['name']} {'failed' if a['status'] == 'failed' else 'is ' + a['status']}"
            body = a.get("reason", "")
        delivered = send(title, body, sound=(kind == "problem"))
        _log_alert({"ts": int(time.time()), "id": a["id"], "name": a["name"], "status": a["status"],
                    "type": kind, "reason": _clean(a.get("reason", ""), 200), "delivered": delivered})

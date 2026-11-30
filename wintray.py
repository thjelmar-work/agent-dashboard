"""The Windows tray icon: the counterpart of the Mac's menu bar icon.

It shows a pulse line with a status dot (green healthy, amber late, red failed or stuck, gray when the
server can't be reached), polls /api/agents every 15 seconds, and lists the problem agents in its menu.
It runs in the background process, so it stays while the window is closed.

The pure parts (summarize, tooltip, menu_spec, draw_icon) don't touch Windows, so tests run anywhere.
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import time
from typing import Callable

TITLE = "Agent Dashboard"
POLL_SECS = 15
PROBLEM = ("failed", "stuck", "late")

# The app's own palette (index.html).
COLORS = {"ok": "#3fb97a", "late": "#e0a73c", "bad": "#ef6b6b", "down": "#5d6578"}
PULSE = [(3, 12), (7, 12), (9, 6), (13, 18), (15, 12), (21, 12)]  # the app's pulse icon, on a 24-unit grid


# ------------------------------------------------------------------ pure logic

def summarize(agent_list: list[dict] | None) -> dict:
    """Reduce /api/agents to {state, count, total, problems}. None means the server can't be reached."""
    if agent_list is None:
        return {"state": "down", "count": 0, "total": 0, "problems": []}
    live = [a for a in agent_list if a.get("kind") != "skill" and a.get("status") != "off"]
    problems = [a for a in live if a.get("status") in PROBLEM]
    problems.sort(key=lambda a: (PROBLEM.index(a["status"]) if a["status"] != "late" else 2, a.get("name", "").lower()))
    if any(a["status"] in ("failed", "stuck") for a in problems):
        state = "bad"
    elif problems:
        state = "late"
    else:
        state = "ok"
    return {"state": state, "count": len(problems), "total": len(live),
            "problems": [{"id": a["id"], "name": a.get("name", a["id"]), "status": a["status"]} for a in problems]}


def headline(s: dict) -> str:
    if s["state"] == "down":
        return "Can't reach the dashboard server"
    if s["count"]:
        return f"{s['count']} need{'s' if s['count'] == 1 else ''} attention"
    return f"All {s['total']} agent{'s' if s['total'] != 1 else ''} healthy"


def tooltip(s: dict) -> str:
    """Windows trays can't show a number on the icon, so the count goes in the tooltip."""
    return f"{TITLE}: {headline(s)}"[:120]


def menu_spec(s: dict, max_problems: int = 8, update: str | None = None) -> list[dict]:
    """The menu as plain data: {text, enabled, action, arg} or {separator: True}."""
    items: list[dict] = [{"text": headline(s), "enabled": False}]
    for p in s["problems"][:max_problems]:
        items.append({"text": f"{p['name']} ({p['status']})", "enabled": True, "action": "open_agent", "arg": p["id"]})
    if len(s["problems"]) > max_problems:
        items.append({"text": f"…and {len(s['problems']) - max_problems} more", "enabled": False})
    if update:
        items.append({"text": f"Update available: v{update}", "enabled": True, "action": "open"})
    items += [{"separator": True},
              {"text": "Open Agent Dashboard", "enabled": True, "action": "open", "default": True},
              {"text": "Quit", "enabled": True, "action": "quit"}]
    return items


def draw_icon(state: str, size: int = 64):
    """The tray image: a dark rounded tile, the pulse line, and a status dot. Readable on a light or dark taskbar."""
    from PIL import Image, ImageDraw
    k = 4
    big = size * k
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, big - 1, big - 1], radius=int(big * 0.22), fill="#121722", outline="#2b3447", width=max(1, k))
    def pt(p):
        return (big * (0.10 + 0.80 * (p[0] - 3) / 18), big * (0.14 + 0.46 * (p[1] - 6) / 12))
    pts = [pt(p) for p in PULSE]
    w = int(big * 0.085)
    d.line(pts, fill="#e6e9f0", width=w, joint="curve")
    for x, y in (pts[0], pts[-1]):
        d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill="#e6e9f0")
    r = big * 0.19
    cx, cy = big * 0.75, big * 0.75
    d.ellipse([cx - r - big * 0.05, cy - r - big * 0.05, cx + r + big * 0.05, cy + r + big * 0.05], fill="#121722")
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=COLORS.get(state, COLORS["down"]))
    return img.resize((size, size), Image.LANCZOS)


# ------------------------------------------------------------------- runtime

class Tray:
    """Owns the pystray icon. `open_window(agent_id_or_None)` and `quit_app()` come from the app."""

    def __init__(self, port: int, token: Callable[[], str], open_window: Callable, quit_app: Callable,
                 ensure_server: Callable[[], bool] | None = None, poll_secs: float = POLL_SECS):
        self.port, self.token = port, token
        self.open_window, self.quit_app, self.ensure_server = open_window, quit_app, ensure_server
        self.poll_secs = poll_secs
        self.summary = summarize(None)
        self.update: str | None = None  # newest version on offer, if any
        self.icon = None
        self._stop = threading.Event()

    # -- data
    def fetch(self) -> list[dict] | None:
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
            c.request("GET", "/api/agents", headers={"X-Token": self.token(), "Host": f"127.0.0.1:{self.port}"})
            r = c.getresponse()
            body = r.read()
            return json.loads(body)["agents"] if r.status == 200 else None
        except (OSError, ValueError, KeyError):
            return None

    def fetch_update(self) -> str | None:
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
            c.request("GET", "/api/update", headers={"X-Token": self.token(), "Host": f"127.0.0.1:{self.port}"})
            r = c.getresponse()
            info = json.loads(r.read())
            return info.get("latest") if r.status == 200 and info.get("available") else None
        except (OSError, ValueError):
            return None

    def refresh(self) -> None:
        agent_list = self.fetch()
        if agent_list is None and self.ensure_server:
            try:
                if self.ensure_server():  # the server wasn't up: start it, then look again
                    agent_list = self.fetch()
            except Exception as e:
                print("tray: couldn't start the server:", e, flush=True)
        new = summarize(agent_list)
        update = self.fetch_update() if agent_list is not None else None
        changed = new != self.summary or update != self.update
        self.summary, self.update = new, update
        if self.icon is not None:
            self.icon.icon = draw_icon(new["state"])
            self.icon.title = tooltip(new)
            if changed:
                self.icon.update_menu()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception as e:  # keep polling no matter what
                print("tray refresh error:", e, flush=True)
            self._stop.wait(self.poll_secs)

    # -- menu
    def _handler(self, spec: dict):
        action, arg = spec.get("action"), spec.get("arg")
        def run(icon=None, item=None):
            if action == "open_agent":
                self.open_window(arg)
            elif action == "open":
                self.open_window(None)
            elif action == "quit":
                self.stop()
                self.quit_app()
        return run

    def build_menu(self):
        import pystray
        def items():
            out = []
            for spec in menu_spec(self.summary, update=self.update):
                if spec.get("separator"):
                    out.append(pystray.Menu.SEPARATOR)
                else:
                    out.append(pystray.MenuItem(spec["text"], self._handler(spec) if spec.get("action") else None,
                                                enabled=spec.get("enabled", True), default=spec.get("default", False)))
            return out
        return pystray.Menu(items)

    # -- notifications from the tray's own icon
    def notify(self, title: str, body: str, sound: bool = True) -> bool:
        if self.icon is None or not getattr(self.icon, "visible", False):
            return False
        self.icon.notify(body, title)
        return True

    def stop(self) -> None:
        self._stop.set()
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass

    def run(self) -> None:
        """Show the icon and block until Quit. Call from the main thread."""
        import pystray
        self.icon = pystray.Icon("AgentDashboard", draw_icon("down"), tooltip(self.summary), self.build_menu())
        def setup(icon):
            icon.visible = True
            threading.Thread(target=self._loop, daemon=True, name="tray-poll").start()
        self.icon.run(setup)

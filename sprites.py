"""Optional pixel-art Pokémon next to each agent.

Off by default. When the user turns it on in Settings, the first time a sprite is needed the app downloads that
one animated GIF from the public PokeAPI sprites repository over HTTPS and keeps it in
~/.agent-dashboard/sprites/<number>.gif. After that it is served from disk. Nothing is bundled with the app.
You can also drop your own GIFs in that folder, named by number, and they are used as they are.
Only the fixed URL below is ever fetched, and only a number from 1 to MAX_DEX goes into it.
"""
from __future__ import annotations

import threading
import time
import urllib.request

import agents

MAX_DEX = 649  # the animated set this URL serves
MAX_BYTES = 1024 * 1024
URL = "https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/versions/generation-v/black-white/animated/{n}.gif"
RETRY_AFTER_SECS = 120

_lock = threading.Lock()
_failed: dict[int, float] = {}


def enabled() -> bool:
    cfg = agents.load_config().get("sprites")
    return isinstance(cfg, dict) and cfg.get("enabled") is True


def set_enabled(on: bool) -> bool:
    cfg = agents.load_config()
    if on:
        cfg["sprites"] = {"enabled": True}
    else:
        cfg.pop("sprites", None)
    agents._write_config(cfg)
    return bool(on)


def parse_number(text) -> int | None:
    try:
        n = int(str(text).strip())
    except ValueError:
        return None
    return n if 1 <= n <= MAX_DEX else None


def _path(n: int):
    return agents.STATE_DIR / "sprites" / f"{n}.gif"


def get(n: int) -> bytes | None:
    """The GIF for Pokédex number n, downloading and caching it if needed. None if it isn't available."""
    p = _path(n)
    try:
        return p.read_bytes()
    except OSError:
        pass
    if not enabled():
        return None
    with _lock:
        if time.time() - _failed.get(n, 0) < RETRY_AFTER_SECS:
            return None
        try:
            req = urllib.request.Request(URL.format(n=n), headers={"User-Agent": "AgentDashboard-sprites"})
            with urllib.request.urlopen(req, timeout=12) as r:
                data = r.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES or not data.startswith((b"GIF87a", b"GIF89a")):
                raise ValueError("not a GIF")
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(p)
            _failed.pop(n, None)
            return data
        except (OSError, ValueError):
            _failed[n] = time.time()
            return None

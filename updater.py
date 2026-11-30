"""Check GitHub Releases for a newer AgentDashboard.exe and install it, with the user's go-ahead.

How an update works:
1. check() asks the GitHub API for the latest release of version.UPDATE_REPO (no sign-in; the repo is public).
2. install() downloads the release's AgentDashboard.exe over HTTPS from that same repo, checks its SHA-256
   against the digest GitHub reports for the asset (or a published .sha256 file), and refuses anything
   that doesn't match.
3. Windows lets you rename a running exe, so install() renames the running file to .old, puts the new one
   in its place, and asks the app to restart. The .old file is deleted at the next start.

Nothing installs without a click. Only the owner(s) of the repository can publish a release.
Set "updates": {"check": false} in config.json to stop checking.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request

import agents
import version

CHECK_EVERY_SECS = 6 * 3600
MAX_BYTES = 250 * 1024 * 1024
FROZEN = bool(getattr(sys, "frozen", False))
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

# The app sets this to a function that restarts it after an install. Without one, the user restarts by hand.
restart_hook = None

_lock = threading.Lock()
_state: dict = {"checked": 0.0, "info": None, "installing": False, "message": ""}


def parse_version(tag: str) -> tuple[int, ...] | None:
    """'v1.2.3' or '1.2.3' -> (1, 2, 3). None if it isn't a plain dotted number."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", str(tag or "").strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def is_newer(latest: str, current: str) -> bool:
    a, b = parse_version(latest), parse_version(current)
    if a is None or b is None:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def enabled() -> bool:
    return bool(version.UPDATE_REPO) and agents.load_config().get("updates", {}).get("check", True) is not False


def can_install() -> bool:
    return FROZEN and sys.platform == "win32" and os.access(os.path.dirname(sys.executable), os.W_OK)


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "AgentDashboard-updater"})
    with urllib.request.urlopen(req, timeout=12) as r:
        return json.load(r)


def pick_release(rel: dict, repo: str) -> dict | None:
    """From a GitHub release JSON, the version, notes, exe URL and expected SHA-256. None if unusable."""
    tag = rel.get("tag_name", "")
    if rel.get("draft") or rel.get("prerelease") or parse_version(tag) is None:
        return None
    prefix = f"https://github.com/{repo}/releases/download/"
    exe = sha_file = None
    for a in rel.get("assets", []):
        url = a.get("browser_download_url", "")
        if not url.startswith(prefix):
            continue  # only ever download from this repo's own releases
        if a.get("name") == version.ASSET_NAME:
            exe = a
        elif a.get("name") == version.ASSET_NAME + ".sha256":
            sha_file = a
    if not exe:
        return None
    sha = None
    digest = str(exe.get("digest") or "")
    if digest.startswith("sha256:") and re.fullmatch(r"[0-9a-f]{64}", digest[7:].lower()):
        sha = digest[7:].lower()
    elif sha_file:
        try:
            req = urllib.request.Request(sha_file["browser_download_url"], headers={"User-Agent": "AgentDashboard-updater"})
            with urllib.request.urlopen(req, timeout=12) as r:
                tok = r.read(512).decode("ascii", "replace").split()
            if tok and re.fullmatch(r"[0-9a-fA-F]{64}", tok[0]):
                sha = tok[0].lower()
        except (OSError, ValueError):
            sha = None
    return {"version": tag.lstrip("v"), "tag": tag, "notes": (rel.get("body") or "")[:1500], "published": rel.get("published_at"),
            "url": exe["browser_download_url"], "size": exe.get("size"), "sha256": sha, "page": rel.get("html_url")}


def check(force: bool = False) -> dict:
    """What the UI shows: current version, whether a newer one exists, and why not if we couldn't tell."""
    out = {"current": version.__version__, "enabled": enabled(), "can_install": can_install(), "available": False,
           "latest": None, "notes": "", "page": None, "error": None, "installing": _state["installing"],
           "message": _state["message"]}
    if not out["enabled"]:
        return out
    with _lock:
        fresh = time.time() - _state["checked"] < CHECK_EVERY_SECS
        if _state["info"] is not None and fresh and not force:
            info, err = _state["info"], None
        else:
            info = err = None
            repo = version.UPDATE_REPO
            try:
                if not REPO_RE.match(repo):
                    raise ValueError("The update repository name is invalid.")
            except ValueError as e:
                return {**out, "error": str(e)}
            try:
                info = pick_release(_get_json(f"https://api.github.com/repos/{repo}/releases/latest"), repo)
                _state["info"], _state["checked"] = info, time.time()
            except urllib.error.HTTPError as e:
                err = "No releases found yet." if e.code == 404 else f"GitHub answered {e.code}."
            except (OSError, ValueError) as e:
                err = f"Couldn't reach GitHub ({e.__class__.__name__})."
            if err:
                _state["checked"] = time.time() - CHECK_EVERY_SECS + 600  # retry in 10 minutes
    out["error"] = err
    if info:
        out.update(latest=info["version"], notes=info["notes"], page=info["page"],
                   available=is_newer(info["version"], version.__version__) and bool(info["sha256"]))
        if is_newer(info["version"], version.__version__) and not info["sha256"]:
            out["error"] = "The newest release has no checksum, so it can't be installed automatically."
    return out


def _download(url: str, dest: str, size_hint: int | None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "AgentDashboard-updater"})
    h = hashlib.sha256()
    total = 0
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BYTES:
                raise ValueError("The download is larger than expected.")
            h.update(chunk)
            f.write(chunk)
            _state["message"] = f"Downloading… {total // (1 << 20)} MB"
    return h.hexdigest()


def install() -> tuple[bool, str]:
    """Download, verify and swap in the newest release. Returns (ok, message)."""
    if not can_install():
        return False, "This copy can't update itself (it isn't the packaged app, or its folder isn't writable)."
    with _lock:
        if _state["installing"]:
            return False, "An update is already in progress."
        _state["installing"] = True
    try:
        info = _state["info"] or (check(force=True) and _state["info"])
        if not info or not is_newer(info["version"], version.__version__):
            return False, "You already have the newest version."
        if not info["sha256"]:
            return False, "The release has no checksum, so I won't install it."
        exe = sys.executable
        folder = agents.STATE_DIR / "updates"
        folder.mkdir(parents=True, exist_ok=True)
        tmp = str(folder / f"AgentDashboard-{info['version']}.download")
        got = _download(info["url"], tmp, info["size"])
        if got != info["sha256"]:
            os.remove(tmp)
            return False, "The download didn't match its checksum, so it was discarded."
        with open(tmp, "rb") as f:
            if f.read(2) != b"MZ":
                os.remove(tmp)
                return False, "The download isn't a Windows program, so it was discarded."
        new, old = exe + ".new", exe + ".old"
        shutil.copy2(tmp, new)  # same folder as the exe, so the swap below is a rename
        if os.path.exists(old):
            os.remove(old)
        os.replace(exe, old)  # a running exe can be renamed, not overwritten
        try:
            os.replace(new, exe)
        except OSError:
            os.replace(old, exe)  # put the old one back
            raise
        os.remove(tmp)
        _state["info"] = None
        _state["message"] = f"Updated to {info['version']}."
        hook = restart_hook
        if hook:
            threading.Timer(1.5, hook).start()  # let this response reach the window first
            return True, f"Updated to {info['version']}. Restarting…"
        return True, f"Updated to {info['version']}. Close and reopen Agent Dashboard to use it."
    except (OSError, ValueError) as e:
        return False, f"The update failed: {e}"
    finally:
        _state["installing"] = False


def cleanup_old() -> None:
    """Remove the previous exe left behind by an update. Call at startup."""
    if FROZEN:
        try:
            os.remove(sys.executable + ".old")
        except OSError:
            pass
        try:
            os.remove(sys.executable + ".new")
        except OSError:
            pass

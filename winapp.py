"""Agent Dashboard for Windows: one native window around the dashboard page.

The Windows counterpart of launcher/main.swift. It is also the entry point of
AgentDashboard.exe.

    AgentDashboard.exe               open the window (starts the server on a background thread if needed)
    AgentDashboard.exe --background  run only the server, history sampler and tray icon, with no window
    AgentDashboard.exe --open <id>   open the window on one agent (the tray menu uses this)

The window is a pywebview window on the Edge WebView2 runtime, not a browser tab.
"""
from __future__ import annotations

import ctypes
import http.client
import io
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path
from urllib.parse import quote

APP_TITLE = "Agent Dashboard"
WEBVIEW2_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"
FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).parent)
STATE_DIR = Path(os.environ.get("AGENT_DASHBOARD_STATE") or Path.home() / ".agent-dashboard")
PORT = int(os.environ.get("AGENT_DASHBOARD_PORT", "8780"))

MB_OK, MB_YESNO, MB_ICONERROR, MB_ICONQUESTION, MB_TOPMOST = 0x0, 0x4, 0x10, 0x20, 0x40000
IDYES = 6


def _redirect_output() -> None:
    """A windowed exe has no console, so sys.stdout and sys.stderr are None. Send both to server.log."""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        log = open(STATE_DIR / "server.log", "a", buffering=1, encoding="utf-8", errors="replace")
        if sys.stdout is None or FROZEN:
            sys.stdout = log
        if sys.stderr is None or FROZEN:
            sys.stderr = log
    except OSError:
        sys.stdout = sys.stdout or io.StringIO()
        sys.stderr = sys.stderr or io.StringIO()


_redirect_output()  # must run before anything can print


def message_box(text: str, title: str = APP_TITLE, flags: int = MB_OK) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, title, flags | MB_TOPMOST)


# ------------------------------------------------------------ single instance

def _mutex(name: str) -> bool:
    """Take a named mutex. False if another process holds it."""
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = ctypes.c_void_p
    handle = k.CreateMutexW(None, False, name)
    _mutex.keep = getattr(_mutex, "keep", []) + [handle]  # held until the process exits
    return k.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def _raise_existing_window() -> None:
    u = ctypes.windll.user32
    hwnd = u.FindWindowW(None, APP_TITLE)
    if hwnd:
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
        u.SetForegroundWindow(hwnd)


def _background_running() -> bool:
    """True if a background process (the one with the tray icon) already holds its mutex."""
    handle = ctypes.windll.kernel32.OpenMutexW(0x100000, False, "Local\\AgentDashboardBackground")  # SYNCHRONIZE
    if handle:
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    return False


def self_command(args: list[str]) -> list[str]:
    """The command that starts this app again: the exe, or pythonw running this file."""
    if FROZEN:
        return [sys.executable, *args]
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return [str(pyw if pyw.exists() else sys.executable), str(Path(__file__).resolve()), *args]


def spawn(args: list[str]) -> None:
    """Start another copy of the app, detached, with no console window."""
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}  # a onefile child must unpack for itself
    subprocess.Popen(self_command(args), env=env, close_fds=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=0x08000000 | 0x00000008 | 0x00000200)  # no window, detached, new group


OPEN_FILE = STATE_DIR / "open-agent.txt"


def raise_window() -> bool:
    u = ctypes.windll.user32
    hwnd = u.FindWindowW(None, APP_TITLE)
    if not hwnd:
        return False
    u.ShowWindow(hwnd, 9)  # SW_RESTORE
    u.SetForegroundWindow(hwnd)
    return True


def open_window(agent_id: str | None = None) -> None:
    """Show the window, on one agent if given. A window that's already open is told through a small file."""
    if agent_id:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        OPEN_FILE.write_text(agent_id, encoding="utf-8")
    if raise_window():
        return
    spawn(["--open", agent_id] if agent_id else [])


def restart_after_update() -> None:
    """Called after an update is swapped in: start the new exe a few seconds from now, then exit."""
    import winsched
    window_open = bool(ctypes.windll.user32.FindWindowW(None, APP_TITLE))
    cmd = self_command([] if window_open else ["--background"])
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1", "AD_EXE": cmd[0],
           "AD_ARGS": " ".join(f'"{a}"' for a in cmd[1:])}
    ps = ("Start-Sleep -Seconds 4; if ($env:AD_ARGS) { Start-Process -FilePath $env:AD_EXE -ArgumentList $env:AD_ARGS } "
          "else { Start-Process -FilePath $env:AD_EXE }")
    subprocess.Popen([winsched.POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                      "-EncodedCommand", winsched._encode(ps)], env=env, close_fds=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=0x08000000)  # no window. Not DETACHED_PROCESS: PowerShell then does nothing
    close_window()
    time.sleep(0.5)
    os._exit(0)


def close_window() -> None:
    hwnd = ctypes.windll.user32.FindWindowW(None, APP_TITLE)
    if hwnd:
        ctypes.windll.user32.PostMessageW(hwnd, 0x10, 0, 0)  # WM_CLOSE


def served_by_us() -> bool:
    """True when something on our port answers like the dashboard (a 403 without the token)."""
    try:
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=1.5)
        c.request("GET", "/", headers={"Host": f"127.0.0.1:{PORT}"})
        r = c.getresponse()
        r.read()
        return (r.getheader("Server") or "").startswith("AgentDashboard")
    except OSError:
        return False


def port_in_use() -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


# ------------------------------------------------------------------ WebView2

def webview2_version() -> str | None:
    """Installed WebView2 runtime version, or None."""
    import winreg
    guid = r"{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    keys = [
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{guid}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"),
        (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{guid}"),
    ]
    for root, path in keys:
        try:
            with winreg.OpenKey(root, path) as k:
                pv = winreg.QueryValueEx(k, "pv")[0]
                if pv and pv != "0.0.0.0":
                    return pv
        except OSError:
            continue
    return None


def require_webview2() -> bool:
    if os.environ.get("AGENT_DASHBOARD_FAKE_NO_WEBVIEW2") != "1" and webview2_version():
        return True
    ans = message_box(
        "Agent Dashboard needs the Microsoft Edge WebView2 runtime, and it isn't installed on this PC.\n\n"
        f"Download it from:\n{WEBVIEW2_URL}\n\n"
        "Open that page now? Install the \"Evergreen Standalone Installer\" (no administrator rights needed "
        "for a per-user install), then start Agent Dashboard again.",
        flags=MB_YESNO | MB_ICONERROR)
    if ans == IDYES:
        webbrowser.open(WEBVIEW2_URL)
    return False


# ----------------------------------------------------------------- shortcuts

def _desktop_dir() -> Path:
    """The real Desktop folder (it may be redirected into OneDrive)."""
    if os.environ.get("AGENT_DASHBOARD_DESKTOP_DIR"):
        return Path(os.environ["AGENT_DASHBOARD_DESKTOP_DIR"])
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:  # CSIDL_DESKTOPDIRECTORY
        return Path(buf.value)
    return Path.home() / "Desktop"


def _dirs() -> tuple[Path, Path]:
    appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    programs = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    startup = Path(os.environ.get("AGENT_DASHBOARD_STARTUP_DIR") or programs / "Startup")
    menu = Path(os.environ.get("AGENT_DASHBOARD_STARTMENU_DIR") or programs)
    return startup, menu


def _target() -> tuple[str, str, str]:
    """(program, arguments, icon) that a shortcut should run."""
    if FROZEN:
        return sys.executable, "", sys.executable
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return (str(pyw if pyw.exists() else sys.executable), f'"{Path(__file__).resolve()}"',
            str(BUNDLE / "windows" / "AgentDashboard.ico"))


MAKE_LNK_PS = r"""
$ErrorActionPreference = 'Stop'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:AD_LNK)
$s.TargetPath = $env:AD_TARGET
$s.Arguments = $env:AD_ARGS
$s.WorkingDirectory = $env:AD_CWD
$s.IconLocation = $env:AD_ICON
$s.Description = 'Agent Dashboard'
$s.Save()
"""


def make_shortcut(lnk: Path, extra_args: str = "") -> bool:
    import winsched
    prog, args, icon = _target()
    lnk.parent.mkdir(parents=True, exist_ok=True)
    code, out = winsched.run_ps(MAKE_LNK_PS, env={
        "AD_LNK": str(lnk), "AD_TARGET": prog, "AD_ARGS": (args + " " + extra_args).strip(),
        "AD_CWD": str(Path(prog).parent), "AD_ICON": icon})
    if code != 0:
        print("shortcut failed:", lnk, out, flush=True)
    return code == 0


def first_run() -> None:
    """Ask once about Desktop and Start menu shortcuts, then about starting in the background at sign-in."""
    flag = STATE_DIR / "startup.json"
    if flag.exists():
        return
    startup, menu = _dirs()
    shortcuts = message_box(
        "Add Agent Dashboard shortcuts to your Desktop and Start menu?",
        flags=MB_YESNO | MB_ICONQUESTION) == IDYES
    if shortcuts:
        make_shortcut(menu / "Agent Dashboard.lnk")
        make_shortcut(_desktop_dir() / "Agent Dashboard.lnk")
    ans = message_box(
        "Start Agent Dashboard in the background when you sign in?\n\n"
        "It records agent history while you work.",
        flags=MB_YESNO | MB_ICONQUESTION)
    yes = ans == IDYES
    if yes:
        yes = make_shortcut(startup / "Agent Dashboard (background).lnk", "--background")
    flag.write_text(json.dumps({"asked": True, "shortcuts": shortcuts, "background_at_signin": yes,
                                "asked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")


# ---------------------------------------------------------------- window state

WINDOW_FILE = STATE_DIR / "window.json"


def _screen() -> tuple[int, int, int, int]:
    g = ctypes.windll.user32.GetSystemMetrics
    return g(76), g(77), g(78), g(79)  # virtual screen left, top, width, height


def load_geometry() -> dict:
    """Saved size and position, kept only if the window would still be on screen."""
    g = {"width": 1280, "height": 820, "x": None, "y": None}
    try:
        saved = json.loads(WINDOW_FILE.read_text(encoding="utf-8"))
        left, top, w, h = _screen()
        g["width"] = max(640, min(int(saved["width"]), w))
        g["height"] = max(480, min(int(saved["height"]), h))
        x, y = int(saved["x"]), int(saved["y"])
        if left - 20 <= x <= left + w - 120 and top - 20 <= y <= top + h - 80:
            g["x"], g["y"] = x, y
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return g


def save_geometry(win) -> None:
    try:
        if win.x < -10000 or win.y < -10000:  # minimized
            return
        WINDOW_FILE.write_text(json.dumps({"width": win.width, "height": win.height, "x": win.x, "y": win.y}),
                               encoding="utf-8")
    except Exception as e:  # never block closing
        print("couldn't save window position:", e, flush=True)


# ------------------------------------------------------------------------ main

def ensure_server() -> bool:
    """Make sure a dashboard server answers on PORT. Returns False if something else holds the port."""
    if served_by_us():
        return True
    if port_in_use():
        return False
    import server
    server.start_in_thread()
    for _ in range(40):
        if served_by_us():
            return True
        time.sleep(0.25)
    return False


def page_url(agent_id: str | None = None) -> str:
    import server
    return f"http://127.0.0.1:{PORT}/?t={server.TOKEN}" + (f"#agent={quote(agent_id, safe='')}" if agent_id else "")


def token() -> str:
    import server
    return server.TOKEN


def run_background() -> int:
    """The long-lived process: server, history sampler, notifications and the tray icon."""
    if not _mutex("Local\\AgentDashboardBackground"):
        return 0  # one tray icon only
    if not ensure_server():
        print("background: port is busy", flush=True)
        return 1
    print("background: running", flush=True)
    try:
        import notify
        import wintray
    except ImportError as e:  # pystray or Pillow missing: keep recording history without an icon
        print("background: no tray icon:", e, flush=True)
        threading.Event().wait()
        return 0

    def quit_app():
        close_window()
        time.sleep(0.5)
        os._exit(0)

    os.environ.setdefault("AGENT_DASHBOARD_ICON", str(BUNDLE / "windows" / "AgentDashboard.ico"))  # for the balloon fallback
    import updater
    updater.restart_hook = restart_after_update
    tray = wintray.Tray(PORT, token, open_window, quit_app, ensure_server=ensure_server)
    notify.backend = tray.notify  # alerts come from the tray icon; notify.send falls back to a balloon if this fails
    tray.run()
    return 0


def ensure_background() -> None:
    """Make sure the background process (and its tray icon) is running, so they outlive the window."""
    if os.environ.get("AGENT_DASHBOARD_NO_BACKGROUND") or _background_running():
        return
    spawn(["--background"])
    for _ in range(60):
        if served_by_us():
            return
        time.sleep(0.25)


def watch_open_requests(win) -> None:
    """Poll for open-agent.txt, written by the tray when this window is already open."""
    def loop():
        while True:
            time.sleep(1)
            try:
                if OPEN_FILE.exists():
                    agent_id = OPEN_FILE.read_text(encoding="utf-8").strip()
                    OPEN_FILE.unlink()
                    if agent_id:
                        win.evaluate_js(f"window.openAgent({json.dumps(agent_id)})")
                    raise_window()
            except Exception as e:
                print("open request failed:", e, flush=True)
    threading.Thread(target=loop, daemon=True, name="open-requests").start()


def run_window(agent_id: str | None = None) -> int:
    if not _mutex("Local\\AgentDashboardWindow"):
        if agent_id:  # a window is open already: tell it which agent to show
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            OPEN_FILE.write_text(agent_id, encoding="utf-8")
        _raise_existing_window()
        return 0
    if not require_webview2():
        return 1
    ensure_background()  # the tray icon and server live in the background process
    if not ensure_server():
        message_box(f"Port {PORT} is in use by another program, so Agent Dashboard can't start.\n"
                    "Close that program, or set AGENT_DASHBOARD_PORT to a free port.", flags=MB_ICONERROR)
        return 1
    if FROZEN or os.environ.get("AGENT_DASHBOARD_FORCE_ASK"):
        first_run()
    import webview
    geo = load_geometry()
    icon = BUNDLE / "windows" / "AgentDashboard.ico"
    if not icon.exists():
        icon = BUNDLE / "AgentDashboard.ico"
    win = webview.create_window(APP_TITLE, page_url(agent_id), width=geo["width"], height=geo["height"],
                                x=geo["x"], y=geo["y"], min_size=(720, 480), text_select=True)
    win.events.closing += lambda: save_geometry(win)
    watch_open_requests(win)
    storage = STATE_DIR / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    webview.start(gui="edgechromium", icon=str(icon) if icon.exists() else None,
                  storage_path=str(storage), private_mode=False)
    return 0


def main(argv: list[str]) -> int:
    try:
        import updater
        updater.cleanup_old()  # remove the exe left behind by the last update
        if "--background" in argv:
            return run_background()
        agent_id = argv[argv.index("--open") + 1] if "--open" in argv and argv.index("--open") + 1 < len(argv) else None
        return run_window(agent_id)
    except Exception:
        traceback.print_exc()
        try:
            message_box("Agent Dashboard hit an error and has to close.\n\nDetails are in\n"
                        f"{STATE_DIR / 'server.log'}", flags=MB_ICONERROR)
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

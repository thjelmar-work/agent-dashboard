"""Discover agents and work out their health.

Two kinds of agent are found automatically, so a new one shows up without any
setup:

* Scheduled jobs: on macOS, every launchd plist in ~/Library/LaunchAgents
  (except vendor ones and the dashboard itself). On Windows, the Task Scheduler
  tasks that run scripts (see winsched.py). Both keep the internal kind name
  "launchd".
* Claude scheduled tasks: read from the Claude desktop app's
  scheduled-tasks.json (read-only) and each task's SKILL.md.

Optional per-agent settings live in ~/.agent-dashboard/config.json. See README.md.
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import os
import plistlib
import re
import subprocess
import sys
import time
from pathlib import Path

IS_WIN = sys.platform == "win32"
HOME = Path.home()
UID = os.getuid() if hasattr(os, "getuid") else 0
# AGENT_DASHBOARD_STATE moves the data folder (used by the tests).
STATE_DIR = Path(os.environ.get("AGENT_DASHBOARD_STATE") or HOME / ".agent-dashboard")
CONFIG_PATH = STATE_DIR / "config.json"
LAUNCH_DIR = HOME / "Library" / "LaunchAgents"
TASKS_DIR = HOME / ".claude" / "scheduled-tasks"
SELF_LABEL = "com.example.agent-dashboard"
SKIP_PREFIXES = ("com.apple.", "com.google.", "com.microsoft.", "com.adobe.")

# How far past its expected time an agent can be before it counts as late.
GRACE_SECS = 20 * 60
MIN_STUCK_SECS = 3600


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# Keeps console windows from flashing when the windowed app runs a command.
NO_WINDOW = 0x08000000 if IS_WIN else 0


def run(cmd: list[str], timeout: int = 10) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                           creationflags=NO_WINDOW)
        return p.returncode, (p.stdout + p.stderr)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


# ------------------------------------------------------- versions and skills

_meta_cache: dict[str, tuple[float, object]] = {}


def _cached(key: str, ttl: int, fn):
    hit = _meta_cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        val = fn()
    except Exception:
        val = None
    _meta_cache[key] = (time.time(), val)
    return val


def _json_key(data, key: str):
    for part in key.split("."):
        data = data[part]
    return data


def read_version(spec: dict) -> str | None:
    """Version from one of: version_url (+version_key), version_file (+version_key), version_git."""
    if spec.get("version_url"):
        import urllib.request
        def f():
            with urllib.request.urlopen(spec["version_url"], timeout=1.5) as r:
                return str(_json_key(json.load(r), spec.get("version_key", "version")))
        return _cached("u:" + spec["version_url"], 30, f)
    if spec.get("version_file"):
        def f():
            p = Path(os.path.expanduser(spec["version_file"]))
            data = json.loads(p.read_text(encoding="utf-8"))
            return str(_json_key(data, spec.get("version_key", "version")))
        return _cached("f:" + spec["version_file"], 60, f)
    if spec.get("version_git"):
        def f():
            code, out = run(["git", "-C", os.path.expanduser(spec["version_git"]), "describe", "--tags", "--always"])
            return out.strip() if code == 0 else None
        return _cached("g:" + spec["version_git"], 60, f)
    return None


def resolve_meta(ov: dict) -> dict:
    """Version and skills for one agent, from its config entry."""
    skills = []
    for sk in ov.get("skills", []):
        sk = {"name": sk} if isinstance(sk, str) else sk
        skills.append({"name": sk.get("name", "?"), "version": read_version(sk)})
    return {"version": read_version(ov), "skills": skills}


# ---------------------------------------------------------------- schedules

def _parse_field(spec: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = int(s)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
            if step != 1:
                b = hi
        out.update(range(a, b + 1, step))
    return out


def cron_matcher(expr: str):
    """Return f(datetime) -> bool for a 5-field cron expression, or None."""
    try:
        m, h, dom, mon, dow = expr.split()
        sets = (_parse_field(m, 0, 59), _parse_field(h, 0, 23),
                _parse_field(dom, 1, 31), _parse_field(mon, 1, 12),
                {d % 7 for d in _parse_field(dow, 0, 7)})
    except (ValueError, TypeError):
        return None
    dom_star, dow_star = dom.startswith("*"), dow.startswith("*")

    def match(t: dt.datetime) -> bool:
        if t.minute not in sets[0] or t.hour not in sets[1] or t.month not in sets[3]:
            return False
        d_ok = t.day in sets[2]
        w_ok = (t.weekday() + 1) % 7 in sets[4]
        if dom_star or dow_star:
            return d_ok and w_ok
        return d_ok or w_ok  # cron rule: either field matches when both are set
    return match


def calendar_matcher(entries):
    """launchd StartCalendarInterval (dict or list of dicts) -> matcher."""
    if isinstance(entries, dict):
        entries = [entries]

    def match(t: dt.datetime) -> bool:
        for e in entries:
            if ("Minute" in e and e["Minute"] != t.minute) or \
               ("Hour" in e and e["Hour"] != t.hour) or \
               ("Day" in e and e["Day"] != t.day) or \
               ("Month" in e and e["Month"] != t.month) or \
               ("Weekday" in e and e["Weekday"] % 7 != (t.weekday() + 1) % 7):
                continue
            return True
        return False
    return match


def prev_fire(match, now: dt.datetime, days: int = 8) -> dt.datetime | None:
    t = now.replace(second=0, microsecond=0)
    for _ in range(days * 1440):
        if match(t):
            return t
        t -= dt.timedelta(minutes=1)
    return None


def next_fire(match, now: dt.datetime, days: int = 8) -> dt.datetime | None:
    t = now.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    for _ in range(days * 1440):
        if match(t):
            return t
        t += dt.timedelta(minutes=1)
    return None


def human_interval(secs: int) -> str:
    if secs % 3600 == 0:
        n = secs // 3600
        return f"every {n} hour{'s' if n != 1 else ''}"
    if secs % 60 == 0:
        return f"every {secs // 60} minutes"
    return f"every {secs} seconds"


# ------------------------------------------------------------------ helpers

def parse_etime(s: str) -> int:
    s = s.strip()
    days = 0
    if "-" in s:
        d, s = s.split("-", 1)
        days = int(d)
    parts = [int(x) for x in s.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, sec = parts
    return ((days * 24 + h) * 60 + m) * 60 + sec


def proc_elapsed(pid: int) -> int | None:
    if IS_WIN:
        import winsched
        return winsched.proc_elapsed(pid)
    code, out = run(["ps", "-o", "etime=", "-p", str(pid)])
    if code != 0 or not out.strip():
        return None
    try:
        return parse_etime(out)
    except ValueError:
        return None


def file_activity(path: str) -> float | None:
    """Last-modified time of a file, or newest file in a folder. None if absent or empty."""
    try:
        p = Path(os.path.expanduser(path))
        if p.is_dir():
            times = [c.stat().st_mtime for c in p.iterdir()] + [p.stat().st_mtime]
            return max(times)
        st = p.stat()
        return st.st_mtime if st.st_size > 0 else None
    except OSError:
        return None


def wake_time() -> float:
    """When the Mac last woke from sleep (0 if unknown). launchd skips runs while asleep, so a late
    check must not count time the Mac spent sleeping. On Windows, the newest wake or boot."""
    if IS_WIN:
        import winsched
        return winsched.wake_time()
    def f():
        code, out = run(["sysctl", "-n", "kern.waketime"])
        m = re.search(r"sec = (\d+)", out)
        return float(m.group(1)) if code == 0 and m else 0.0
    return _cached("wake", 30, f) or 0.0


# ------------------------------------------------------------- quiet days
# Days nobody is at the computer (weekends, holidays). Runs due on those days don't count as missed,
# and the time spent in them isn't counted toward an agent being late. Config, global or per agent:
#   "quiet": {"days": ["sat", "sun"], "dates": ["2026-12-24", "2026-12-28..2026-12-31"]}

_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def quiet_checker(*specs):
    """Build f(date) -> bool from quiet specs, first one that is set wins (agent overrides global).
    Returns None when nothing is configured."""
    spec = next((s for s in specs if isinstance(s, dict) and s), None)
    if not spec:
        return None
    days = {_DAYS.index(str(d).strip().lower()[:3]) for d in spec.get("days") or []
            if str(d).strip().lower()[:3] in _DAYS}
    exact, spans = set(), []
    for item in spec.get("dates") or []:
        try:
            a, _, b = str(item).partition("..")
            lo = dt.date.fromisoformat(a.strip())
            hi = dt.date.fromisoformat(b.strip()) if b else lo
            spans.append((lo, hi))
        except ValueError:
            continue
    if not days and not spans:
        return None

    def is_quiet(d: dt.date) -> bool:
        return d.weekday() in days or any(lo <= d <= hi for lo, hi in spans)
    return is_quiet


def get_quiet() -> dict:
    """The global quiet days setting, cleaned up for the settings screen."""
    q = load_config().get("quiet")
    q = q if isinstance(q, dict) else {}
    days = {str(d).strip().lower()[:3] for d in q.get("days") or []}
    return {"days": [d for d in _DAYS if d in days], "dates": [str(x).strip() for x in q.get("dates") or [] if str(x).strip()]}


def set_quiet(days, dates) -> dict:
    """Validate and save the global quiet days. Raises ValueError with a message the user can read."""
    if not isinstance(days, list) or not isinstance(dates, list) or len(dates) > 200:
        raise ValueError("Quiet days must be a list of weekdays and a list of dates (up to 200).")
    want = {str(d).strip().lower()[:3] for d in days}
    if want - set(_DAYS):
        raise ValueError("Weekdays must be mon, tue, wed, thu, fri, sat, or sun.")
    clean = []
    for item in dates:
        a, _, b = str(item).strip().partition("..")
        try:
            lo = dt.date.fromisoformat(a.strip())
            hi = dt.date.fromisoformat(b.strip()) if b.strip() else lo
        except ValueError:
            raise ValueError(f"'{item}' isn't a date. Use YYYY-MM-DD, or a range like 2026-12-28..2026-12-31.") from None
        if hi < lo:
            raise ValueError(f"The range {item} ends before it starts.")
        clean.append(lo.isoformat() if lo == hi else f"{lo.isoformat()}..{hi.isoformat()}")
    cfg = load_config()
    quiet = {"days": [d for d in _DAYS if d in want], "dates": sorted(set(clean))}
    if quiet["days"] or quiet["dates"]:
        cfg["quiet"] = quiet
    else:
        cfg.pop("quiet", None)
    _write_config(cfg)
    return quiet


def quiet_secs(start_ts: float, end_ts: float, is_quiet) -> float:
    """Seconds between two times that fall on quiet days."""
    if not is_quiet or end_ts <= start_ts:
        return 0.0
    total = 0.0
    t = dt.datetime.fromtimestamp(start_ts)
    end = dt.datetime.fromtimestamp(end_ts)
    while t < end:
        midnight = dt.datetime.combine(t.date() + dt.timedelta(days=1), dt.time())
        nxt = min(midnight, end)
        if is_quiet(t.date()):
            total += (nxt - t).total_seconds()
        t = nxt
    return total


def prev_active_fire(match, now: dt.datetime, is_quiet) -> dt.datetime | None:
    """The latest scheduled run before now that didn't fall on a quiet day."""
    t = prev_fire(match, now)
    while t is not None and is_quiet and is_quiet(t.date()):
        t = prev_fire(match, t - dt.timedelta(minutes=1))
    return t


def disabled_labels() -> set[str]:
    _, out = run(["launchctl", "print-disabled", f"gui/{UID}"])
    return set(re.findall(r'"([^"]+)"\s*=>\s*(?:true|disabled)', out))


def fmt_ts(ts: float | None) -> str | None:
    return dt.datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else None


# ----------------------------------------------------------------- launchd

def discover_launchd(cfg: dict) -> list[dict]:
    if IS_WIN:
        import winsched
        return winsched.discover(cfg, file_activity)
    overrides = cfg.get("agents", {})
    disabled = disabled_labels()
    now = dt.datetime.now()
    agents = []
    for path in sorted(glob.glob(str(LAUNCH_DIR / "*.plist"))):
        try:
            plist = plistlib.loads(Path(path).read_bytes())
        except (OSError, plistlib.InvalidFileException, ValueError):
            continue
        label = plist.get("Label")
        if not label or label.startswith("com.example.agent-dashboard") or label.startswith(SKIP_PREFIXES):
            continue
        ov = overrides.get(label, {})
        agents.append(_launchd_agent(label, path, plist, ov, label in disabled, now,
                                     quiet_checker(ov.get("quiet"), cfg.get("quiet"))))
    return agents


def _launchd_agent(label, path, plist, ov, is_disabled, now, is_quiet=None) -> dict:
    code, out = run(["launchctl", "print", f"gui/{UID}/{label}"])
    loaded = code == 0
    state = pid = None
    last_exit = None
    runs = None
    if loaded:
        m = re.search(r"^\s*state = (\S+)", out, re.M)
        state = m.group(1) if m else None
        m = re.search(r"^\s*pid = (\d+)", out, re.M)
        pid = int(m.group(1)) if m else None
        m = re.search(r"^\s*last exit code = (-?\d+)", out, re.M)
        last_exit = int(m.group(1)) if m else None
        m = re.search(r"^\s*runs = (\d+)", out, re.M)
        runs = int(m.group(1)) if m else None

    keep_alive = bool(plist.get("KeepAlive"))
    interval = plist.get("StartInterval")
    calendar = plist.get("StartCalendarInterval")
    logs = [p for p in {plist.get("StandardOutPath"), plist.get("StandardErrorPath")} if p]
    extra = ov.get("logs") or []
    logs += [p for p in (extra if isinstance(extra, list) else [extra]) if p and p not in logs]
    heartbeat = ov.get("heartbeat", [])
    heartbeat = heartbeat if isinstance(heartbeat, list) else [heartbeat]

    if keep_alive:
        schedule = "Always on"
    elif interval:
        schedule = human_interval(int(interval))
    elif calendar:
        schedule = "On a calendar schedule"
    else:
        schedule = "On demand"

    # Lateness is judged only from explicit heartbeat files. Logs often stay
    # quiet on a healthy run, so a log's age would raise false alarms.
    hb_times = [t for t in (file_activity(p) for p in heartbeat) if t]
    log_times = [t for t in (file_activity(p) for p in logs) if t]
    last_hb = max(hb_times) if hb_times else None
    last_activity = max(hb_times + log_times) if (hb_times + log_times) else None
    elapsed = proc_elapsed(pid) if pid else None

    expected_prev = expected_next = None
    if interval and not keep_alive:
        pass
    elif calendar and not keep_alive:
        match = calendar_matcher(calendar)
        expected_prev = prev_active_fire(match, now, is_quiet)
        expected_next = next_fire(match, now)

    status, reason = "ok", "Healthy."
    max_run = ov.get("max_run_secs") or (None if keep_alive else max(MIN_STUCK_SECS, 2 * int(interval or 0)))
    stuck = elapsed is not None and max_run is not None and elapsed > max_run
    if is_disabled or not loaded:
        status, reason = "off", "Turned off." if is_disabled else "Not loaded in launchd."
    elif stuck:
        status = "stuck"
        reason = f"Running for {human_duration(elapsed)}; expected to finish within {human_duration(max_run)}."
    elif pid:
        status, reason = "running", f"Running for {human_duration(elapsed or 0)}."
    elif last_exit not in (None, 0, *(ov.get("ok_exit_codes") or [])):
        status, reason = "failed", f"Last run exited with code {last_exit}."
    elif interval and not keep_alive and last_hb:
        since = max(last_hb, wake_time())  # sleep time doesn't count
        age = now.timestamp() - since - quiet_secs(since, now.timestamp(), is_quiet)  # nor do quiet days
        limit = ov.get("late_after_secs") or (2 * int(interval) + GRACE_SECS)
        if age > limit:
            status = "late"
            reason = f"No activity for {human_duration(age)}; it should run {human_interval(int(interval))}."
    elif calendar and not keep_alive and expected_prev and last_hb:
        due = max(expected_prev.timestamp(), wake_time())  # a run missed while asleep is due after wake
        if last_hb < expected_prev.timestamp() - 60 and now.timestamp() - due > GRACE_SECS:
            status = "late"
            reason = f"Was due {expected_prev:%a %H:%M} with no heartbeat since {dt.datetime.fromtimestamp(last_hb):%a %H:%M}."
    elif keep_alive and not pid:
        status, reason = "failed", "Always-on agent isn't running."
    if status == "ok" and not last_hb and not keep_alive:
        reason = "Healthy by launchd. Timing isn't checked: add a heartbeat file in config to catch late runs."

    return {
        "id": f"launchd:{label}", "kind": "launchd", "label": label,
        "name": ov.get("name") or label.split(".", 2)[-1].replace(".", " ").replace("-", " ").title(),
        "status": status, "reason": reason, "schedule": schedule,
        "pid": pid, "running_secs": elapsed, "last_exit": last_exit, "runs": runs,
        "ok_exit_codes": ov.get("ok_exit_codes") or [],
        "last_activity": fmt_ts(last_activity),
        "next_run": fmt_ts(expected_next.timestamp()) if expected_next else (
            fmt_ts(last_hb + int(interval)) if interval and last_hb and not keep_alive else None),
        "plist": path, "logs": logs, "heartbeat": heartbeat,
        "cwd": plist.get("WorkingDirectory"),
        "program": plist.get("ProgramArguments", []),
        "sends_email": bool(ov.get("sends_email")),
        "description": ov.get("description", ""),
        **resolve_meta(ov),
        "interval_secs": int(interval) if interval and not keep_alive else None,
        "can_control": True,
    }


def human_duration(secs: float) -> str:
    secs = int(secs)
    d, r = divmod(secs, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m"
    return f"{secs}s"


# --------------------------------------------------------- Claude tasks

def _tasks_json_paths() -> list[str]:
    """Where the Claude app keeps scheduled-tasks.json. Set `tasks_json` in config.json to override."""
    override = load_config().get("tasks_json")
    if override:
        return [os.path.expanduser(p) for p in (override if isinstance(override, list) else [override])]
    if not IS_WIN:
        base = HOME / "Library/Application Support/Claude/claude-code-sessions"
        return glob.glob(str(base / "*" / "*" / "scheduled-tasks.json"))
    out: list[str] = []
    local = Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData/Local")
    roaming = Path(os.environ.get("APPDATA") or HOME / "AppData/Roaming")
    for pat in (
        roaming / "Claude" / "claude-code-sessions" / "*" / "*",
        local / "Claude" / "claude-code-sessions" / "*" / "*",
        local / "Claude-Data" / "*" / "claude-code-sessions" / "*" / "*",  # where this was found on Windows 11
        local / "Packages" / "*Claude*" / "LocalCache" / "Roaming" / "Claude" / "claude-code-sessions" / "*" / "*",
    ):
        out += glob.glob(str(pat / "scheduled-tasks.json"))
    return out


def _frontmatter(path: str) -> dict:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return {}
    m = re.match(r"---\n(.*?)\n---", text, re.S)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]  # drop quotes around a value
                out[k.strip()] = v
    return out


def _utc_to_local(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except ValueError:
        return None


def discover_tasks(cfg: dict) -> list[dict]:
    records: dict[str, dict] = {}
    for p in _tasks_json_paths():
        try:
            for t in json.loads(Path(p).read_text(encoding="utf-8")).get("scheduledTasks", []):
                records[t["id"]] = t
        except (OSError, ValueError, KeyError):
            continue
    now = dt.datetime.now()
    out = []
    for tid, t in sorted(records.items()):
        skill = t.get("filePath") or str(TASKS_DIR / tid / "SKILL.md")
        fm = _frontmatter(skill)
        cron = t.get("cronExpression") or t.get("cron")
        last = _utc_to_local(t.get("lastRunAt"))
        enabled = bool(t.get("enabled"))
        status, reason, schedule = "ok", "Healthy.", "Manual"
        nxt = None
        if cron:
            schedule = f"Cron {cron}"
            match = cron_matcher(cron)
            if match:
                is_quiet = quiet_checker(cfg.get("agents", {}).get(tid, {}).get("quiet"), cfg.get("quiet"))
                prev, nxt = prev_active_fire(match, now, is_quiet), next_fire(match, now)
                due = max(prev.timestamp(), wake_time()) if prev else 0  # a run missed while asleep is due after wake
                if enabled and prev and now.timestamp() - due > GRACE_SECS and \
                        (last is None or last < prev - dt.timedelta(seconds=60)):
                    status = "late"
                    reason = f"Was due {prev:%a %H:%M}; last run {last:%a %H:%M}." if last else f"Was due {prev:%a %H:%M}; never ran."
        elif t.get("fireAt"):
            fire = dt.datetime.fromtimestamp(t["fireAt"] / 1000)
            schedule = f"Once, {fire:%b %d %H:%M}"
            if enabled and fire < now - dt.timedelta(seconds=GRACE_SECS) and (last is None or last < fire):
                status, reason = "late", f"One-time run was due {fire:%b %d %H:%M} and hasn't happened."
            elif enabled and fire > now:
                nxt = fire
        if not enabled:
            status, reason = "off", "Paused or finished."
        out.append({
            "id": f"task:{tid}", "kind": "task", "label": tid,
            "name": cfg.get("agents", {}).get(tid, {}).get("name") or t.get("displayName") or tid.replace("-", " ").capitalize(),
            "description": cfg.get("agents", {}).get(tid, {}).get("description") or fm.get("description", ""),
            "status": status, "reason": reason, "schedule": schedule,
            "last_activity": fmt_ts(last.timestamp()) if last else None,
            "next_run": fmt_ts(nxt.timestamp()) if nxt else None,
            "skill": skill, "cwd": t.get("cwd"), "logs": [], "can_control": False,
            **_task_meta(tid, skill, cfg),
            "pid": None, "running_secs": None, "sends_email": False,
        })
    return out


REGISTRY_PATH = STATE_DIR / "registry.json"


def discover_registry() -> list[dict]:
    """Skills and agents added through register.py (or the Add dialog)."""
    try:
        items = json.loads(REGISTRY_PATH.read_text(encoding="utf-8")).get("items", [])
    except (OSError, ValueError):
        return []
    by_name = {i["name"]: i for i in items}
    now = time.time()
    out = []
    for it in items:
        path = Path(it["path"])
        version = read_version(it)
        status, reason, schedule = "ok", "", "Installed"
        pid = None
        if not path.exists():
            status, reason = "failed", f"Not found at {it['path']}. It may have moved or been deleted."
        elif it["kind"] == "skill":
            reason = "Installed." + (f" Version {version}." if version else "")
        else:
            schedule = "On demand"
            reason = "Registered."
            if it.get("process_match"):
                if IS_WIN:
                    import winsched
                    pids = [p for p in winsched.find_processes(it["process_match"]) if p != os.getpid()]
                else:
                    code, o = run(["pgrep", "-f", it["process_match"]])
                    pids = [int(x) for x in o.split() if x.isdigit() and int(x) != os.getpid()]
                if pids:
                    status, pid, reason, schedule = "running", pids[0], f"Running (pid {pids[0]}).", "Always on"
                else:
                    status, reason = "failed", f"No process matches \"{it['process_match']}\"."
            if it.get("heartbeat") and status != "failed":
                hb = file_activity(it["heartbeat"])
                limit = it.get("max_age_secs")
                age = now - hb - quiet_secs(hb, now, quiet_checker(it.get("quiet"), load_config().get("quiet"))) if hb else 0
                if hb and limit and age > limit:
                    status, reason = "late", f"No heartbeat for {human_duration(age)}; expected within {human_duration(limit)}."
                elif status == "ok":
                    reason = "Heartbeat is fresh." if hb else "Registered. Heartbeat file has no activity yet."
        desc = it.get("description", "")
        if not desc and path.is_dir():
            for md in (path / "SKILL.md", *sorted(path.glob("skills/*/SKILL.md"))[:1]):
                if md.exists():
                    desc = _frontmatter(str(md)).get("description", "")[:300]
                    break
        out.append({
            "id": it["id"], "kind": it["kind"], "label": it["name"], "name": it["name"],
            "description": desc, "status": status, "reason": reason,
            "schedule": schedule, "pid": pid, "running_secs": None, "version": version,
            "skills": [{"name": n, "version": read_version(by_name[n]) if n in by_name else None} for n in it.get("skills", [])],
            "last_activity": fmt_ts(file_activity(it["heartbeat"])) if it.get("heartbeat") else None,
            "next_run": None, "skill": it["path"], "cwd": it["path"] if path.is_dir() else str(path.parent),
            "logs": [], "heartbeat": [it["heartbeat"]] if it.get("heartbeat") else [],
            "can_control": False, "sends_email": False, "interval_secs": None,
            "registered_by": it.get("added_by"), "registered": it.get("added"),
        })
    return out


def _task_meta(tid: str, skill_path: str, cfg: dict) -> dict:
    ov = cfg.get("agents", {}).get(tid, {})
    meta = resolve_meta(ov)
    try:
        edited = dt.datetime.fromtimestamp(Path(skill_path).stat().st_mtime)
        meta["prompt_edited"] = edited.strftime("%b %d, %Y")
    except OSError:
        meta["prompt_edited"] = None
    # The task's own prompt is a skill too; list it first.
    meta["skills"].insert(0, {"name": f"{tid} (task prompt)", "version": f"edited {meta['prompt_edited']}" if meta["prompt_edited"] else None})
    return meta


def discover_all() -> list[dict]:
    cfg = load_config()
    items = discover_launchd(cfg) + discover_tasks(cfg) + discover_registry()
    for sk in (i for i in items if i["kind"] == "skill"):
        sk["used_by"] = [a["name"] for a in items if a["kind"] != "skill" and any(
            k["name"] == sk["name"] or k["name"].startswith(sk["name"] + " ") for k in a.get("skills", []))]
        if sk["used_by"]:
            sk["reason"] += " Used by " + ", ".join(sk["used_by"]) + "."
    order = {"stuck": 0, "failed": 1, "late": 2, "running": 3, "ok": 4, "off": 5}
    items.sort(key=lambda a: (order.get(a["status"], 9), a["name"].lower()))
    return items


def find(agent_id: str) -> dict | None:
    return next((a for a in discover_all() if a["id"] == agent_id), None)


# ----------------------------------------------------------------- actions

def act(agent: dict, action: str) -> tuple[bool, str]:
    if agent["kind"] != "launchd":
        return False, "Scheduled Claude tasks are managed in the Claude app."
    if IS_WIN:
        import winsched
        return winsched.act(agent, action)
    label, plist = agent["label"], agent["plist"]
    dom = f"gui/{UID}"
    svc = f"{dom}/{label}"
    if action == "run":
        code, out = run(["launchctl", "kickstart", svc])
    elif action == "restart":
        code, out = run(["launchctl", "kickstart", "-k", svc])
    elif action == "stop_run":
        if not agent.get("pid"):
            return False, "Nothing is running."
        code, out = run(["launchctl", "kill", "TERM", svc])
    elif action == "turn_off":
        run(["launchctl", "disable", svc])
        code, out = run(["launchctl", "bootout", svc])
        code = 0 if code in (0, 3, 113) else code  # already unloaded is fine
    elif action == "turn_on":
        run(["launchctl", "enable", svc])
        code, out = run(["launchctl", "bootstrap", dom, plist])
        if code != 0 and "already" in out.lower():
            code = 0  # already loaded is fine
    else:
        return False, f"Unknown action: {action}"
    return code == 0, (out.strip() or "Done.")


def tail(path: str, max_bytes: int = 48_000) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read().decode("utf-8", "replace")
        return data if size <= max_bytes else "…(earlier output cut)\n" + data
    except OSError as e:
        return f"(can't read {path}: {e})"


# ------------------------------------------------------------------- notes

NOTES_PATH = STATE_DIR / "notes.json"


def load_notes() -> dict:
    try:
        return json.loads(NOTES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_note(agent_id: str, text: str) -> None:
    notes = load_notes()
    if text.strip():
        notes[agent_id] = text.strip()[:2000]
    else:
        notes.pop(agent_id, None)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = NOTES_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(notes, indent=2), encoding="utf-8")
    tmp.replace(NOTES_PATH)


# ------------------------------------------------------------------ config

def save_config_for(label: str, **fields) -> None:
    """Merge fields into one launchd agent's entry in config.json."""
    cfg = load_config()
    entry = cfg.setdefault("agents", {}).setdefault(label, {})
    for k, v in fields.items():
        if v in (None, "", []):
            entry.pop(k, None)
        else:
            entry[k] = v
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_PATH)


# ------------------------------------------------------------------ search

CODE_ROOTS = [HOME / "Code"] + ([HOME / "Claude", HOME / "source" / "repos", HOME / "Projects"] if IS_WIN else [])
CODE_ROOTS += [Path(os.path.expanduser(p)) for p in (load_config().get("code_roots") or [])]
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", "worktrees", ".stitch", "dist", "build", "Library", "AppData"}


def _walk(root: Path, depth: int):
    if depth < 0 or not root.is_dir():
        return
    try:
        children = sorted(root.iterdir())
    except OSError:
        return
    for c in children:
        if c.name in SKIP_DIRS or (c.name.startswith(".") and c.name not in (".claude-plugin",)):
            continue
        if c.is_dir():
            yield c
            yield from _walk(c, depth - 1)


def _plugin_version_file(p: Path) -> str | None:
    for parent in [p, *p.parents][:5]:
        cand = parent / ".claude-plugin" / "plugin.json"
        if cand.exists():
            return str(cand)
    return None


def _desc_from_skill(md: Path) -> str:
    return _frontmatter(str(md)).get("description", "")[:160]


# ------------------------------------------------------- skills found on this computer

SKILL_SKIP_DIRS = {".trash", "node_modules", ".git", "__pycache__", "cache"}


def _skill_dirs_under(root: Path, max_depth: int = 4):
    """Folders under root that hold a SKILL.md, skipping trash, caches and temp copies."""
    if not root.is_dir():
        return
    stack = [(root, 0)]
    while stack:
        d, depth = stack.pop()
        if (d / "SKILL.md").exists():
            yield d
            continue
        if depth >= max_depth:
            continue
        try:
            kids = sorted(c for c in d.iterdir() if c.is_dir())
        except OSError:
            continue
        for c in kids:
            if c.name in SKILL_SKIP_DIRS or c.name.startswith("temp_"):
                continue
            stack.append((c, depth + 1))


def _is_helper(md: Path) -> bool:
    """Claude marks a skill that only other skills use with user-invocable: false."""
    return _frontmatter(str(md)).get("user-invocable", "").strip().lower() == "false"


def _skill_item(d: Path, source: str) -> dict:
    md = d / "SKILL.md"
    fm = _frontmatter(str(md))
    real = str(d.resolve())
    vf = _plugin_version_file(d.resolve())
    ver = None
    if vf:
        try:
            ver = str(json.loads(Path(vf).read_text(encoding="utf-8")).get("version"))
        except (OSError, ValueError):
            pass
    name = fm.get("name") or d.name
    return {"key": "skill:" + name.lower(), "name": name, "kind": "skill", "path": real,
            "description": fm.get("description", "")[:160], "version": ver, "version_file": vf,
            "source": source, "plugin": False, "members": [], "helper": _is_helper(md)}


def _installed_plugins() -> list[dict]:
    """Plugins Claude Code reports as installed and enabled, each as one item that lists its skills."""
    claude = HOME / ".claude"
    try:
        data = json.loads((claude / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    try:
        enabled = json.loads((claude / "settings.json").read_text(encoding="utf-8")).get("enabledPlugins", {})
    except (OSError, ValueError):
        enabled = {}
    out = []
    plugins = data.get("plugins", data) if isinstance(data, dict) else {}
    for pid, entries in plugins.items():
        if enabled.get(pid) is False:
            continue
        for e in (entries if isinstance(entries, list) else [entries]):
            path = Path((e or {}).get("installPath", "")) if isinstance(e, dict) else Path("")
            if not path.is_dir():
                continue
            skills = list(_skill_dirs_under(path / "skills", 2)) + ([path] if (path / "SKILL.md").exists() else [])
            if not skills:
                continue  # a plugin with no skills (tools only) isn't a skill
            meta = {}
            vf = path / ".claude-plugin" / "plugin.json"
            try:
                meta = json.loads(vf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            name = meta.get("name") or pid.split("@")[0]
            members = [(_frontmatter(str(s / "SKILL.md")).get("name") or s.name, _is_helper(s / "SKILL.md")) for s in skills]
            shown = [n for n, h in members if not h]
            out.append({"key": "plugin:" + name.lower(), "name": name, "kind": "skill", "path": str(path.resolve()),
                        "description": (meta.get("description") or _desc_from_skill(skills[0] / "SKILL.md"))[:160],
                        "version": str(meta["version"]) if meta.get("version") else None,
                        "version_file": str(vf) if vf.exists() else None, "source": "plugin", "plugin": True,
                        "members": sorted(shown or [n for n, _ in members]), "helper": not shown,
                        "all_members": sorted(n for n, _ in members)})
    return out


def _claude_app_skill_roots() -> list[Path]:
    """Where the Claude desktop app keeps the skills it manages for your account."""
    roots: list[Path] = []
    if IS_WIN:
        local = Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData/Local")
        roam = Path(os.environ.get("APPDATA") or HOME / "AppData/Roaming")
        for base in (local / "Claude-Data", roam / "Claude", local / "Claude"):
            roots += [Path(p) for p in glob.glob(str(base / "**" / "skills-plugin"), recursive=True)]
        pkg = local / "Packages" / "*Claude*" / "LocalCache" / "Roaming" / "Claude" / "**" / "skills-plugin"
        roots += [Path(p) for p in glob.glob(str(pkg), recursive=True)]
    else:
        base = HOME / "Library" / "Application Support" / "Claude"
        roots += [Path(p) for p in glob.glob(str(base / "**" / "skills-plugin"), recursive=True)]
    return roots


def skill_candidates() -> list[dict]:
    """Every skill or skill plugin that looks installed here, one entry each. Hidden and already-added
    ones are removed by the caller. Skills that ship inside an installed plugin are listed under that
    plugin, never on their own, so a plugin's helper skills don't show up as separate choices."""
    plugins = _installed_plugins()
    in_plugin = {n.lower() for p in plugins for n in p.get("all_members", [])} | {p["name"].lower() for p in plugins}
    plugin_paths = [Path(p["path"]) for p in plugins]
    raw: list[dict] = []

    def add(item: dict, root: Path) -> None:
        if item["name"].lower() in in_plugin:
            return
        item["root"] = str(root)  # folders above this don't count when judging whether a copy is scratch
        p = Path(item["path"])
        if any(pp == p or pp in p.parents for pp in plugin_paths):
            return
        raw.append(item)

    for d in _skill_dirs_under(HOME / ".claude" / "skills", 4):
        add(_skill_item(d, "your skills"), HOME / ".claude" / "skills")
    for root in CODE_ROOTS:
        for d in _walk(root, 5):
            if (d / "SKILL.md").exists():
                add(_skill_item(d, "a project"), root)
            for sub in _skill_dirs_under(d / ".claude" / "skills", 2):
                add(_skill_item(sub, "a project"), root)
    for root in _claude_app_skill_roots():
        for d in _skill_dirs_under(root, 7):
            add(_skill_item(d, "the Claude app"), root)
    return plugins + _newest_copies(raw)


SOURCE_RANK = {"your skills": 0, "a project": 1, "the Claude app": 2}
# Folder names that hold throwaway copies: worker clones, release snapshots, scratch areas.
SCRATCH_NAMES = {"workers", "scratch", "scratchpad", "release", "release-watch", "stage", "staging", "snap", "snapshot",
                 "snapshots", "drill", "ref", "base", "rig", "tmp", "temp", "backup", "backups", "old", "archive",
                 "worktree", "worktrees"}


def version_key(v) -> tuple[int, ...]:
    """'1.0.34' -> (1, 0, 34), so 1.0.34 sorts above 1.0.9. A missing or odd version sorts lowest."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", str(v or "").strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def _looks_like_scratch(path: str, root: str = "") -> bool:
    """True if a folder below the scanned root looks like a worker clone, snapshot or scratch area."""
    try:
        parts = Path(path).relative_to(root).parts if root else Path(path).parts
    except ValueError:
        parts = Path(path).parts
    return any(p in SCRATCH_NAMES or "clone" in p or p.endswith(("-wt", "-worktree")) for p in (x.lower() for x in parts))


def _newest_copies(items: list[dict]) -> list[dict]:
    """One entry per skill name: the newest copy. Newest means the highest version; if versions tie, prefer a
    copy that isn't in a scratch or snapshot folder, then the most recently edited, then the more
    personal source. `older` counts the other copies that were left out."""
    groups: dict[str, dict[str, dict]] = {}
    for it in items:
        groups.setdefault(it["name"].lower(), {})[it["path"]] = it  # the same folder reached twice counts once

    def edited(it: dict) -> float:
        try:
            return os.path.getmtime(Path(it["path"]) / "SKILL.md")
        except OSError:
            return 0.0

    out = []
    for copies in groups.values():
        best = max(copies.values(), key=lambda i: (version_key(i["version"]), not _looks_like_scratch(i["path"], i.get("root", "")),
                                                   edited(i), -SOURCE_RANK.get(i["source"], 9)))
        out.append({**{k: v for k, v in best.items() if k != "root"}, "older": len(copies) - 1})
    return out


def _write_config(cfg: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_PATH)


def hidden_skills() -> set[str]:
    return set(load_config().get("hidden_skills") or [])


def set_skill_hidden(key: str, hide: bool = True) -> None:
    cfg = load_config()
    keys = set(cfg.get("hidden_skills") or [])
    (keys.add if hide else keys.discard)(key)
    cfg["hidden_skills"] = sorted(keys)
    _write_config(cfg)


def restore_hidden_skills() -> None:
    cfg = load_config()
    cfg.pop("hidden_skills", None)
    _write_config(cfg)


def search_skills(q: str, helpers: bool = False, limit: int = 40) -> dict:
    """Skills to offer in the Add dialog: what's installed here, minus what's already added, hidden,
    or (unless asked for) a helper that only other skills use."""
    try:
        reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8")).get("items", [])
    except (OSError, ValueError):
        reg = []
    taken_paths = {i["path"] for i in reg}
    taken_names = {i["name"].lower() for i in reg}
    hidden = hidden_skills()
    cands = [c for c in skill_candidates() if c["path"] not in taken_paths and c["name"].lower() not in taken_names]
    n_hidden = sum(1 for c in cands if c["key"] in hidden)
    cands = [c for c in cands if c["key"] not in hidden]
    n_helpers = sum(1 for c in cands if c["helper"])
    if not helpers:
        cands = [c for c in cands if not c["helper"]]
    ql = [w for w in re.split(r"\W+", q.lower()) if w]

    def score(it):
        hay = (it["name"] + " " + it["description"] + " " + " ".join(it["members"]) + " " + it["path"]).lower()
        name = it["name"].lower()
        if not ql:
            return 1
        if not all(w in hay for w in ql):
            return 0
        return 3 + sum(2 for w in ql if w in name)

    ranked = sorted(((score(i), i) for i in cands), key=lambda t: (-t[0], not t[1]["plugin"], t[1]["name"].lower()))
    return {"results": [i for sc, i in ranked if sc][:limit], "hidden": n_hidden, "helpers": n_helpers}


def search(kind: str, q: str, limit: int = 12) -> list[dict]:
    """Find skills or agent projects by name or description. Never needs a path from the user."""
    try:
        reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8")).get("items", [])
    except (OSError, ValueError):
        reg = []
    taken = {i["path"] for i in reg}
    found: dict[str, dict] = {}
    if kind == "skill":
        dirs = list((HOME / ".claude" / "skills").glob("*")) if (HOME / ".claude" / "skills").is_dir() else []
        for root in CODE_ROOTS:
            dirs += [d for d in _walk(root, 5) if (d / "SKILL.md").exists()]
        for d in dirs:
            md = d / "SKILL.md"
            if not md.exists():
                continue
            real = str(d.resolve())
            if real in taken or real in found:
                continue
            vf = _plugin_version_file(d.resolve())
            ver = None
            if vf:
                try:
                    ver = str(json.loads(Path(vf).read_text(encoding="utf-8")).get("version"))
                except (OSError, ValueError):
                    pass
            found[real] = {"name": _frontmatter(str(md)).get("name") or d.name, "kind": "skill",
                           "path": real, "description": _desc_from_skill(md), "version": ver, "version_file": vf}
    else:
        for root in CODE_ROOTS:
            for d in (sorted(root.iterdir()) if root.is_dir() else []):
                if not d.is_dir() or d.name.startswith(".") or d.name in SKIP_DIRS or d.name.endswith((".old", "-b")) or d.name == "agent-dashboard":
                    continue
                real = str(d.resolve())
                if real in taken or real in found:
                    continue
                marks = [m for m in ("server.py", "agent.py", "main.py", "main.swift", "package.json", "CLAUDE.md") if (d / m).exists()]
                if not marks:
                    continue
                desc = ""
                for readme in ("README.md", "CLAUDE.md"):
                    try:
                        for line in (d / readme).read_text(encoding="utf-8").splitlines():
                            line = line.strip()
                            if line and not line.startswith(("#", "!", "[", "<", ">", "```", "-", "|")):
                                desc = line[:160]
                                break
                    except OSError:
                        continue
                    if desc:
                        break
                found[real] = {"name": d.name, "kind": "agent", "path": real, "description": desc, "version": None, "version_file": None}
    ql = [w for w in re.split(r"\W+", q.lower()) if w]
    def score(it):
        hay = (it["name"] + " " + it["description"] + " " + it["path"]).lower()
        name = it["name"].lower()
        if not ql:
            return 1
        if not all(w in hay for w in ql):
            return 0
        return 3 + sum(2 for w in ql if w in name)
    ranked = sorted(((score(i), i) for i in found.values()), key=lambda t: (-t[0], t[1]["name"].lower()))
    return [i for sc, i in ranked if sc][:limit]

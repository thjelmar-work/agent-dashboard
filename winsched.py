"""Windows Task Scheduler support.

Everything that talks to PowerShell lives here, so macOS never imports it for real
work. The parsing and status functions take plain dicts, which lets the unit
tests feed them fixture JSON on any OS.

One PowerShell call (cached for a few seconds) returns every task, the
interpreter processes that might belong to them, and their CPU and memory.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

IS_WIN = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000
CACHE_SECS = 8
GRACE_SECS = 20 * 60
MIN_STUCK_SECS = 3600

INTERPRETERS = {"python", "pythonw", "py", "pyw", "node", "claude", "pwsh", "powershell",
                "cmd", "wscript", "cscript"}
VENDOR_WORDS = [
    "onedrive", "google", "edge", "msedge", "adobe", "dropbox", "zoom", "teams", "slack", "steam",
    "nvidia", "intel", "dell", "hp", "lenovo", "java", "g2mupdatetask", "g2muploadtask", "gotomeeting",
    "mozilla", "firefox", "chrome", "brave", "opera", "spotify", "discord", "citrix", "webex",
    "logitech", "razer", "teamviewer", "jetbrains", "skype", "softlanding", "ccleaner", "autodesk",
    "icloud", "itunes", "apple", "epic games", "overwolf", "microsoft",
]
VENDOR_SET = {w.replace(" ", "") for w in VENDOR_WORDS} | {"epic", "games"}


def is_vendor(text: str) -> bool:
    """True if a task name or folder names a known vendor. Matches whole words, including camelCase
    parts (GoogleUpdateTaskMachine), so "Chipset" doesn't match "hp"."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text or "")
    tokens = set(re.split(r"[^a-z0-9]+", spaced.lower()))
    if tokens & VENDOR_SET:
        return True
    squashed = re.sub(r"[^a-z0-9]", "", (text or "").lower())
    return any(len(v) >= 6 and v in squashed for v in VENDOR_SET)  # OneDrive, G2MUpdateTask

# Task results that are not failures.
RESULT_OK = {0}
RESULT_NOT_FAILED = {0, 267009, 267011, 267014}
RESULT_MEANING = {
    0x1: "script exited with code 1",
    0x80070002: "file not found",
    0x8004131F: "an instance is already running",
    0x800710E0: "the operator or administrator refused the request",
    0x80070005: "access denied",
    0x8007010B: "the working folder is invalid",
    0x41301: "task is running",
    0x41303: "task has not run yet",
    0x41306: "task was stopped by the user",
    0xC000013A: "stopped with Ctrl+C",
    0x80070001: "incorrect function",
}

def _powershell_path() -> str:
    """Full path to Windows PowerShell, so it works even when PATH is empty or has no System32."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    p = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return p if os.path.exists(p) else "powershell.exe"


POWERSHELL = _powershell_path()
_lock = threading.Lock()
_cache: dict[str, tuple[float, object]] = {}


# ------------------------------------------------------------ PowerShell I/O

def _encode(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def run_ps(script: str, env: dict | None = None, timeout: int = 40) -> tuple[int, str]:
    """Run a script with Windows PowerShell. Values go in `env`, never into the script text."""
    cmd = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
           "-EncodedCommand", _encode("[Console]::OutputEncoding=[Text.Encoding]::UTF8\n" + script)]
    full_env = {**os.environ, **(env or {})}
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, env=full_env, stdin=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW if IS_WIN else 0)
        out = p.stdout.decode("utf-8", "replace")
        if p.returncode != 0 or not out.strip():
            err = re.sub(r"#< CLIXML.*", "", p.stderr.decode("utf-8", "replace"), flags=re.S)  # drop progress XML
            out = (out + err).strip()
        return p.returncode, out.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def _cached(key: str, ttl: float, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (time.time(), val)
    return val


def invalidate():
    with _lock:
        _cache.clear()


SNAPSHOT_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$names = @('python','pythonw','py','pyw','node','claude','pwsh','powershell','cmd','wscript','cscript')
$tasks = @()
foreach ($t in Get-ScheduledTask) {
  if ($t.TaskPath -like '\Microsoft\*') { continue }
  $i = $null
  try { $i = $t | Get-ScheduledTaskInfo } catch {}
  $acts = @(); foreach ($a in $t.Actions) { $acts += [pscustomobject]@{ exe = [string]$a.Execute; args = [string]$a.Arguments; wd = [string]$a.WorkingDirectory } }
  $trs = @(); foreach ($g in $t.Triggers) {
    $rep = $null; if ($g.Repetition -and $g.Repetition.Interval) { $rep = [string]$g.Repetition.Interval }
    $trs += [pscustomobject]@{ type = [string]$g.CimClass.CimClassName; enabled = [bool]$g.Enabled; rep = $rep
      days = $g.DaysInterval; weeks = $g.WeeksInterval; dow = [int]$g.DaysOfWeek; start = [string]$g.StartBoundary }
  }
  $last = $null; $next = $null; $res = $null
  if ($i) { if ($i.LastRunTime) { $last = $i.LastRunTime.ToString('o') }; if ($i.NextRunTime) { $next = $i.NextRunTime.ToString('o') }; $res = $i.LastTaskResult }
  $tasks += [pscustomobject]@{ path = [string]$t.TaskPath; name = [string]$t.TaskName; state = [string]$t.State
    last = $last; next = $next; result = $res; actions = $acts; triggers = $trs
    limit = [string]$t.Settings.ExecutionTimeLimit }
}
$want = @{}
foreach ($n in $names) { $want[$n] = 1 }
foreach ($t in $tasks) { foreach ($a in $t.actions) { if ($a.exe) { $want[[IO.Path]::GetFileNameWithoutExtension($a.exe).ToLower()] = 1 } } }
$gp = @{}; foreach ($p in Get-Process) { $gp[[int]$p.Id] = $p }
$procs = @()
foreach ($w in Get-CimInstance Win32_Process) {
  $n = [IO.Path]::GetFileNameWithoutExtension([string]$w.Name).ToLower()
  if (-not $want.ContainsKey($n)) { continue }
  $p = $gp[[int]$w.ProcessId]
  $cpu = $null; $ws = $null; $st = $null
  if ($p) { $cpu = $p.CPU; $ws = $p.WorkingSet64 }
  if ($w.CreationDate) { $st = $w.CreationDate.ToString('o') }
  $procs += [pscustomobject]@{ pid = [int]$w.ProcessId; name = [string]$w.Name; cmd = [string]$w.CommandLine; start = $st; cpu = $cpu; ws = $ws }
}
ConvertTo-Json -InputObject ([pscustomobject]@{ tasks = @($tasks); procs = @($procs); cores = [Environment]::ProcessorCount }) -Depth 6 -Compress
"""

WAKE_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$wake = $null; $boot = $null
$e = Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-Power-Troubleshooter'; Id=1} -MaxEvents 1 -ErrorAction SilentlyContinue
if ($e) { $wake = $e.TimeCreated.ToString('o') }
$o = Get-CimInstance Win32_OperatingSystem
if ($o) { $boot = $o.LastBootUpTime.ToString('o') }
ConvertTo-Json -InputObject ([pscustomobject]@{ wake = $wake; boot = $boot }) -Compress
"""

ACTION_PS = r"""
$ErrorActionPreference = 'Stop'
$p = $env:AD_TASK_PATH; $n = $env:AD_TASK_NAME; $a = $env:AD_ACTION
try {
  switch ($a) {
    'run'     { Start-ScheduledTask -TaskPath $p -TaskName $n }
    'stop'    { Stop-ScheduledTask -TaskPath $p -TaskName $n }
    'restart' { try { Stop-ScheduledTask -TaskPath $p -TaskName $n } catch {}; Start-Sleep -Milliseconds 700; Start-ScheduledTask -TaskPath $p -TaskName $n }
    'disable' { try { Stop-ScheduledTask -TaskPath $p -TaskName $n } catch {}; Disable-ScheduledTask -TaskPath $p -TaskName $n | Out-Null }
    'enable'  { Enable-ScheduledTask -TaskPath $p -TaskName $n | Out-Null }
    default   { throw "Unknown action: $a" }
  }
  Write-Output 'Done.'
} catch {
  Write-Output $_.Exception.Message
  exit 1
}
"""

MATCH_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$m = $env:AD_MATCH.ToLower()
$out = @()
foreach ($w in Get-CimInstance Win32_Process) {
  if ($w.ProcessId -eq $PID) { continue }
  $c = [string]$w.CommandLine
  if ($c -and $c.ToLower().Contains($m)) { $out += [int]$w.ProcessId }
}
ConvertTo-Json -InputObject @($out) -Compress
"""


# ---------------------------------------------------------------- parsing

def parse_ts(s) -> dt.datetime | None:
    """Parse a PowerShell 'o' timestamp into a naive local datetime. Years before 2000 mean 'never'."""
    if not s:
        return None
    s = str(s)
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$", s)
    if not m:
        return None
    frac = (m.group(2) or "")[:7]
    frac = (frac + "000000")[:7] if frac else ""
    try:
        t = dt.datetime.fromisoformat(m.group(1) + (frac[:7] if frac else "") + (m.group(3) or ""))
    except ValueError:
        return None
    if t.tzinfo is not None:
        t = t.astimezone().replace(tzinfo=None)
    return None if t.year < 2000 else t


def parse_duration(s) -> int | None:
    """ISO 8601 duration (PT15M, PT1H, P1D, P1DT12H) to seconds."""
    if not s:
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?", str(s).strip())
    if not m or not any(m.groups()):
        return None
    d, h, mi, sec = (float(x) if x else 0 for x in m.groups())
    return int(d * 86400 + h * 3600 + mi * 60 + sec)


def weekly_gap_days(dow_bits: int, weeks: int = 1) -> int:
    """Largest circular gap, in days, between the chosen weekdays (Sunday = 1 ... Saturday = 64)."""
    days = [i for i in range(7) if dow_bits & (1 << i)]
    weeks = max(1, int(weeks or 1))
    if not days:
        return 7 * weeks
    if len(days) == 1:
        gap = 7
    else:
        gap = max((days[(i + 1) % len(days)] - d) % 7 or 7 for i, d in enumerate(days))
    return gap + 7 * (weeks - 1)


def human_interval(secs: int) -> str:
    if secs % 86400 == 0:
        n = secs // 86400
        return "every day" if n == 1 else f"every {n} days"
    if secs % 3600 == 0:
        n = secs // 3600
        return f"every {n} hour{'s' if n != 1 else ''}"
    if secs % 60 == 0:
        n = secs // 60
        return f"every {n} minute{'s' if n != 1 else ''}"
    return f"every {secs} seconds"


_DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]


def _days_text(bits: int) -> str:
    days = [i for i in range(7) if bits & (1 << i)]
    if len(days) == 7:
        return "daily"
    if days == [1, 2, 3, 4, 5]:
        return "weekdays"
    return ", ".join(_DAY_NAMES[i] for i in days)


def describe_triggers(triggers: list[dict]) -> dict:
    """Work out a schedule label and the longest allowed gap between runs.

    Returns {schedule, gap_secs, repeat_secs, never_late}. gap_secs is None when
    the dashboard can't say how often the task should run, so it is never late.
    """
    labels: list[str] = []
    gaps: list[int] = []
    repeat = None
    for t in triggers or []:
        if t.get("enabled") is False:
            continue
        kind = str(t.get("type") or "").replace("MSFT_Task", "").replace("Trigger", "")
        rep = parse_duration(t.get("rep"))
        start = parse_ts(t.get("start"))
        at = f" at {start:%H:%M}" if start else ""
        if kind == "Logon":
            labels.append("At sign-in")
        elif kind == "Boot":
            labels.append("At startup")
        elif kind == "Daily":
            n = int(t.get("days") or 1)
            if rep:
                labels.append(human_interval(rep).capitalize())
                gaps.append(2 * rep)
                repeat = min(repeat or rep, rep)
            else:
                labels.append(("Daily" if n == 1 else f"Every {n} days") + at)
                gaps.append(n * 86400)
        elif kind == "Weekly":
            bits, weeks = int(t.get("dow") or 0), int(t.get("weeks") or 1)
            if rep:
                labels.append(human_interval(rep).capitalize() + f" ({_days_text(bits)})")
                gaps.append(2 * rep)
                repeat = min(repeat or rep, rep)
            else:
                lab = _days_text(bits).capitalize() if bits else "Weekly"
                labels.append(lab + (f" every {weeks} weeks" if weeks > 1 else "") + at)
                gaps.append(weekly_gap_days(bits, weeks) * 86400)
        elif kind == "Time":
            if rep:
                labels.append(human_interval(rep).capitalize())
                gaps.append(2 * rep)
                repeat = min(repeat or rep, rep)
            else:
                labels.append("Once" + (f", {start:%b %d %H:%M}" if start else ""))
        elif kind == "Monthly" or kind == "MonthlyDOW":
            labels.append("Monthly")
        elif kind:
            labels.append(kind)
    schedule = " + ".join(dict.fromkeys(labels)) or "On demand"
    # With several triggers, the shortest gap decides when a run is overdue.
    return {"schedule": schedule, "gap_secs": min(gaps) if gaps else None, "repeat_secs": repeat}


def result_text(code) -> str:
    """'0x1 (script exited with code 1)' for a LastTaskResult value."""
    if code is None:
        return ""
    n = int(code) & 0xFFFFFFFF
    base = f"0x{n:X}"
    meaning = RESULT_MEANING.get(n)
    return f"{base} ({meaning})" if meaning else base


def is_failure(code) -> bool:
    return code is not None and (int(code) & 0xFFFFFFFF) not in RESULT_NOT_FAILED


def _leaf(path: str) -> str:
    return re.split(r"[\\/]", path.strip().strip('"'))[-1].lower()


def _exe_name(exe: str) -> str:
    n = _leaf(exe)
    return n[:-4] if n.endswith(".exe") else n


def script_path(action: dict) -> str | None:
    """Best guess at the file a task runs: the first path-like argument, else a non-interpreter exe."""
    args = action.get("args") or ""
    for m in re.finditer(r'"([^"]+)"|(\S+)', args):
        tok = m.group(1) or m.group(2)
        if tok.startswith("-") or tok.startswith("/"):
            continue
        if re.search(r"[\\/]", tok) or re.search(r"\.(py|pyw|ps1|js|cmd|bat|vbs|exe|ts)$", tok, re.I):
            return os.path.expandvars(tok)
    exe = action.get("exe") or ""
    if exe and _exe_name(exe) not in INTERPRETERS:
        return os.path.expandvars(exe.strip('"'))
    return None


def _matches(pattern: str, full: str) -> bool:
    return pattern.lower() in full.lower()


def want_task(task: dict, cfg: dict, profile: str | None = None, self_markers=("agentdashboard",)) -> bool:
    """Whether the dashboard should list this task. Config `include`/`exclude` lists win over the defaults."""
    full = (task.get("path") or "\\") + (task.get("name") or "")
    low = full.lower()
    if (task.get("path") or "").startswith("\\Microsoft\\"):
        return False
    acts = task.get("actions") or []
    blob = " ".join(f"{a.get('exe', '')} {a.get('args', '')}" for a in acts).lower()
    if any(m in low or m in blob for m in self_markers):
        return False
    wcfg = cfg.get("windows", {}) if isinstance(cfg.get("windows"), dict) else {}
    inc = list(cfg.get("include") or wcfg.get("include") or [])
    exc = list(cfg.get("exclude") or wcfg.get("exclude") or [])
    if any(_matches(p, full) for p in exc):
        return False
    if any(_matches(p, full) for p in inc):
        return True
    if is_vendor(task.get("name") or "") or is_vendor(task.get("path") or ""):
        return False
    prof = (profile or os.path.expanduser("~")).lower()
    for a in acts:
        if _exe_name(a.get("exe") or "") in INTERPRETERS:
            return True
        if prof and (prof in (a.get("exe") or "").lower() or prof in (a.get("args") or "").lower()):
            return True
    return False


def find_pid(task: dict, procs: list[dict]) -> dict | None:
    """The process a running task started, matched by its action's script path (oldest wins)."""
    hits = []
    for a in task.get("actions") or []:
        sp = script_path(a)
        if not sp:
            continue
        key = sp.lower().replace("/", "\\")
        for p in procs:
            cmd = (p.get("cmd") or "").lower().replace("/", "\\")
            if key and key in cmd:
                hits.append(p)
        if hits:
            break
    if not hits:
        return None
    return sorted(hits, key=lambda p: p.get("start") or "")[0]


def is_keep_alive(task: dict, ov: dict) -> bool:
    """A daemon meant to run forever: a sign-in trigger and no execution time limit (PT0S or empty).

    `"keep_alive": true/false` in the task's config override wins. A task record without a `limit`
    field (limit unknown) is not assumed to be keep-alive.
    """
    if "keep_alive" in ov:
        return bool(ov["keep_alive"])
    if "limit" not in task:
        return False
    limit = task.get("limit")
    if limit and not parse_duration(limit) == 0:
        return False  # a real limit, or one we can't read
    return any(t.get("enabled") is not False and "Logon" in str(t.get("type") or "")
               for t in task.get("triggers") or [])


def status_for(task: dict, now: dt.datetime, wake: float, hb: float | None, ov: dict,
               proc: dict | None, sched: dict) -> tuple[str, str, int | None]:
    """Decide status and reason. Returns (status, reason, running_secs)."""
    state = task.get("state") or ""
    last = parse_ts(task.get("last"))
    code = task.get("result")
    started = parse_ts(proc.get("start")) if proc else None
    running_secs = None
    if state == "Running":
        origin = started or last
        running_secs = int((now - origin).total_seconds()) if origin else None
    gap = sched.get("gap_secs")
    max_run = ov.get("max_run_secs") or max(MIN_STUCK_SECS, 2 * (sched.get("repeat_secs") or 0))

    if state == "Disabled":
        return "off", "Turned off.", None
    keep_alive = is_keep_alive(task, ov)
    if state == "Running" and keep_alive:
        # Never stuck from running time alone. A heartbeat that goes quiet still makes it late.
        limit = ov.get("late_after_secs") or ((gap + GRACE_SECS) if gap else None)
        if hb and limit:
            age = now.timestamp() - max(hb, wake or 0)
            if age > limit:
                return "late", f"Running, but its heartbeat has been quiet for {human_duration(age)}.", running_secs
        return "running", f"Running for {human_duration(running_secs or 0)}.", running_secs
    if state == "Running":
        if running_secs is not None and running_secs > max_run:
            return "stuck", f"Running for {human_duration(running_secs)}; expected to finish within {human_duration(max_run)}.", running_secs
        return "running", f"Running for {human_duration(running_secs or 0)}.", running_secs
    ok_codes = {int(x) & 0xFFFFFFFF for x in (ov.get("ok_exit_codes") or []) if str(x).lstrip("-").isdigit()}
    if is_failure(code) and (int(code) & 0xFFFFFFFF) not in ok_codes:
        return "failed", f"Last run ended with {result_text(code)}.", None
    if is_failure(code):  # a code the user marked as fine, such as a report that exits 1 when it has findings
        return "ok", f"Last run ended with {result_text(code)}, which is marked as OK for this agent.", None
    # A configured heartbeat overrides the task's own last run time.
    ref = hb if hb else (last.timestamp() if last else None)
    if gap and ref:
        limit = ov.get("late_after_secs") or (gap + GRACE_SECS)
        age = now.timestamp() - max(ref, wake or 0)  # time asleep doesn't count
        if age > limit:
            return "late", f"No run for {human_duration(age)}; it should run {sched['schedule'].lower()}.", None
    if last is None:
        return "ok", "Hasn't run yet.", None
    return "ok", "Healthy.", None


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


def build_agent(task: dict, ov: dict, now: dt.datetime, wake: float, procs: list[dict],
                hb_times: list[float] | None = None) -> dict:
    """Turn one task record (from the PowerShell JSON) into a dashboard agent dict."""
    sched = describe_triggers(task.get("triggers") or [])
    proc = find_pid(task, procs) if task.get("state") == "Running" else None
    hb = max(hb_times) if hb_times else None
    status, reason, running_secs = status_for(task, now, wake, hb, ov, proc, sched)
    last, nxt = parse_ts(task.get("last")), parse_ts(task.get("next"))
    label = (task.get("path") or "\\") + (task.get("name") or "")
    code = task.get("result")
    act = (task.get("actions") or [{}])[0]
    program = [x for x in [act.get("exe"), act.get("args")] if x]
    logs = ov.get("logs") or []
    logs = logs if isinstance(logs, list) else [logs]
    heartbeat = ov.get("heartbeat", [])
    heartbeat = heartbeat if isinstance(heartbeat, list) else ([heartbeat] if heartbeat else [])
    if status == "ok" and reason == "Healthy." and not sched.get("gap_secs") and sched["schedule"] != "On demand":
        reason = "Healthy. This trigger has no fixed interval, so lateness isn't checked."
    return {
        "id": f"launchd:{label}", "kind": "launchd", "label": label, "taskpath": task.get("path"),
        "taskname": task.get("name"),
        "name": ov.get("name") or task.get("name"),
        "status": status, "reason": reason, "schedule": sched["schedule"],
        "pid": proc["pid"] if proc else None, "running_secs": running_secs,
        "last_exit": int(code) & 0xFFFFFFFF if code is not None else None,
        "last_exit_text": result_text(code), "ok_exit_codes": ov.get("ok_exit_codes") or [],
        "runs": None,
        "last_activity": last.isoformat(timespec="seconds") if last else None,
        "next_run": nxt.isoformat(timespec="seconds") if nxt and task.get("state") != "Disabled" else None,
        "plist": f"Task Scheduler: {label}", "logs": logs, "heartbeat": heartbeat,
        "cwd": act.get("wd") or None, "program": program,
        "sends_email": bool(ov.get("sends_email")), "description": ov.get("description", ""),
        "interval_secs": sched.get("repeat_secs"), "can_control": True,
        "keep_alive": is_keep_alive(task, ov),
    }


# ------------------------------------------------------------- live queries

def snapshot() -> dict:
    """Tasks, candidate processes and core count, cached for CACHE_SECS."""
    def f():
        code, out = run_ps(SNAPSHOT_PS)
        try:
            data = json.loads(out[out.index("{"):])
        except (ValueError, json.JSONDecodeError):
            raise RuntimeError(f"PowerShell returned no task data: {out[:300]}")
        data["tasks"] = _as_list(data.get("tasks"))
        data["procs"] = _as_list(data.get("procs"))
        for t in data["tasks"]:
            t["actions"] = _as_list(t.get("actions"))
            t["triggers"] = _as_list(t.get("triggers"))
        return data
    return _cached("snapshot", CACHE_SECS, f)


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def wake_time() -> float:
    """Newest of the last wake from sleep and the last boot (0 if unknown)."""
    def f():
        code, out = run_ps(WAKE_PS, timeout=60)
        try:
            d = json.loads(out[out.index("{"):])
        except ValueError:
            return 0.0
        ts = [t.timestamp() for t in (parse_ts(d.get("wake")), parse_ts(d.get("boot"))) if t]
        return max(ts) if ts else 0.0
    return _cached("wake", 300, f)


def discover(cfg: dict, file_activity) -> list[dict]:
    """Scheduler tasks as agent dicts. `file_activity` reads a heartbeat file's age."""
    try:
        snap = snapshot()
    except RuntimeError as e:
        print("task scheduler query failed:", e, flush=True)
        return []
    now = dt.datetime.now()
    wake = wake_time()
    overrides = cfg.get("agents", {})
    out = []
    for t in snap["tasks"]:
        if not want_task(t, cfg):
            continue
        label = (t.get("path") or "\\") + (t.get("name") or "")
        ov = overrides.get(label, {})
        hbs = ov.get("heartbeat", [])
        hbs = hbs if isinstance(hbs, list) else [hbs]
        hb_times = [x for x in (file_activity(p) for p in hbs if p) if x]
        out.append(build_agent(t, ov, now, wake, snap["procs"], hb_times))
    return out


def proc_info(pid: int | None) -> dict | None:
    if not pid:
        return None
    try:
        return next((p for p in snapshot()["procs"] if p["pid"] == pid), None)
    except RuntimeError:
        return None


def proc_stats(pid: int | None) -> tuple[float | None, float | None]:
    """(cumulative CPU seconds, resident MB) for a pid, from the cached snapshot."""
    p = proc_info(pid)
    if not p:
        return None, None
    ws = p.get("ws")
    return p.get("cpu"), (float(ws) / 1048576 if ws else None)


def core_count() -> int:
    return os.cpu_count() or 1


def proc_elapsed(pid: int | None) -> int | None:
    p = proc_info(pid)
    st = parse_ts(p.get("start")) if p else None
    return int((dt.datetime.now() - st).total_seconds()) if st else None


def find_processes(match: str) -> list[int]:
    """Pids whose command line contains `match` (case-insensitive)."""
    code, out = run_ps(MATCH_PS, env={"AD_MATCH": match})
    try:
        return [int(x) for x in _as_list(json.loads(out[out.index("["):]))]
    except ValueError:
        return []


_UTF8_PREFIX = "[Console]::OutputEncoding=[Text.Encoding]::UTF8" + chr(10)
BALLOON_PS = r"""
$ErrorActionPreference = 'Stop'
try {
  Add-Type -AssemblyName System.Windows.Forms, System.Drawing
  $n = New-Object System.Windows.Forms.NotifyIcon
  $ico = $env:AD_ICON
  if ($ico -and (Test-Path $ico)) { $n.Icon = New-Object System.Drawing.Icon($ico) } else { $n.Icon = [System.Drawing.SystemIcons]::Information }
  $n.BalloonTipTitle = $env:AD_TITLE
  $n.BalloonTipText = $env:AD_BODY
  $n.BalloonTipIcon = [System.Windows.Forms.ToolTipIcon]::Warning
  $n.Visible = $true
  $n.ShowBalloonTip(10000)
  Write-Output 'shown'
  [Console]::Out.Flush()
  Start-Sleep -Seconds 8
  $n.Visible = $false
  $n.Dispose()
} catch {
  Write-Output ('error: ' + $_.Exception.Message)
}
"""


def balloon(title: str, body: str, icon: str | None = None) -> bool:
    """Show a Windows notification through a PowerShell NotifyIcon balloon tip (no admin, no console window).

    Returns True once PowerShell reports the balloon is up. The process then lingers a few seconds in
    the background so Windows can display it, and exits on its own.
    """
    env = {**os.environ, "AD_TITLE": title, "AD_BODY": body, "AD_ICON": icon or os.environ.get("AGENT_DASHBOARD_ICON", "")}
    cmd = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
           "-EncodedCommand", _encode(_UTF8_PREFIX + BALLOON_PS)]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env,
                             creationflags=CREATE_NO_WINDOW if IS_WIN else 0)
    except OSError:
        return False
    result = []
    t = threading.Thread(target=lambda: result.append(p.stdout.readline().decode("utf-8", "replace").strip()), daemon=True)
    t.start()
    t.join(15)
    if not result or result[0] != "shown":
        p.kill()
        return False
    threading.Thread(target=p.wait, daemon=True).start()  # reap it when it exits
    return True


def act(agent: dict, action: str) -> tuple[bool, str]:
    """Run, restart, stop, turn off or turn on a task."""
    verb = {"run": "run", "restart": "restart", "stop_run": "stop", "turn_off": "disable", "turn_on": "enable"}.get(action)
    if not verb:
        return False, f"Unknown action: {action}"
    if action == "stop_run" and agent.get("status") not in ("running", "stuck"):
        return False, "Nothing is running."
    code, out = run_ps(ACTION_PS, env={"AD_TASK_PATH": agent.get("taskpath") or "\\",
                                       "AD_TASK_NAME": agent.get("taskname") or "", "AD_ACTION": verb})
    invalidate()
    if code != 0:
        msg = out or "PowerShell failed."
        if re.search(r"access is denied|0x80070005|requested operation requires elevation|permission", msg, re.I):
            msg += " (This task belongs to another user or needs administrator rights. Change it in Task Scheduler.)"
        return False, msg
    return True, out or "Done."

"""Claude diagnosis sessions, one per agent.

Each session runs `claude -p` with read-only tools and streams its output to the
dashboard. Follow-up messages resume the same Claude session.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import sys
import uuid
from pathlib import Path

import agents

IS_WIN = sys.platform == "win32"
CLAUDE = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude" + (".exe" if IS_WIN else ""))
MODEL = os.environ.get("AGENT_DASHBOARD_MODEL", "")  # empty = Claude's default

# Read-only. Anything else is denied because `-p` can't prompt.
if IS_WIN:
    # PowerShell(Cmdlet:*) rules were confirmed with a real `claude -p` run: allowed cmdlets run,
    # anything else (for example New-Item) is denied.
    ALLOWED = [
        "Read", "Grep", "Glob",
        "PowerShell(Get-ScheduledTask:*)", "PowerShell(Get-ScheduledTaskInfo:*)",
        "PowerShell(Get-Process:*)", "PowerShell(Get-Content:*)", "PowerShell(Get-ChildItem:*)",
    ]
    FIND_ALLOWED = ["Read", "Grep", "Glob", "PowerShell(Get-ChildItem:*)"]
else:
    ALLOWED = [
        "Read", "Grep", "Glob",
        "Bash(launchctl print:*)", "Bash(launchctl print-disabled:*)", "Bash(launchctl list:*)",
        "Bash(ps:*)", "Bash(pgrep:*)", "Bash(lsof:*)", "Bash(tail:*)", "Bash(head:*)",
        "Bash(ls:*)", "Bash(stat:*)", "Bash(df:*)", "Bash(date:*)", "Bash(cat:*)",
        "Bash(plutil -p:*)", "Bash(sample:*)",
    ]
    FIND_ALLOWED = ["Read", "Grep", "Glob", "Bash(ls:*)"]
PLATFORM_NAME = "Windows PC" if IS_WIN else "Mac"
SCHEDULER = "Task Scheduler" if IS_WIN else "launchd"

SYSTEM = (
    f"You are diagnosing one background agent on the user's {PLATFORM_NAME} from a monitoring dashboard. "
    "You are read-only: do not edit files, restart, kill, or change anything. Find the most "
    "likely cause, cite the evidence (log lines, process state, timestamps), and finish with a "
    "short fix the user can apply. If a restart would help, say so; the dashboard has Restart "
    "and Stop buttons. Write plainly and briefly."
)


class Job:
    def __init__(self, agent: dict):
        self.id = uuid.uuid4().hex[:12]
        self.agent_id = agent["id"]
        self.events: list[dict] = []
        self.cond = threading.Condition()
        self.proc: subprocess.Popen | None = None
        self.session: str | None = None
        self.busy = False
        self.created = time.time()

    def emit(self, ev: dict):
        with self.cond:
            self.events.append(ev)
            self.cond.notify_all()


JOBS: dict[str, Job] = {}
BY_AGENT: dict[str, str] = {}
LOCK = threading.Lock()


def snapshot_prompt(a: dict) -> str:
    keep = {k: a.get(k) for k in (
        "name", "kind", "label", "status", "reason", "schedule", "pid", "running_secs",
        "last_exit", "last_exit_text", "runs", "last_activity", "next_run", "plist", "skill", "logs",
        "heartbeat", "cwd", "program", "description", "ok_exit_codes")}
    return (
        f"Diagnose this agent. The dashboard flagged it as {a['status'].upper()}: {a['reason']}\n\n"
        f"Current snapshot:\n{json.dumps(keep, indent=2, default=str)}\n\n"
        f"Start by inspecting its process (if any), its {SCHEDULER} state, and the tail of its logs and "
        "script. Some scripts exit non-zero on purpose, for example to report findings, so read the script's own "
        "documentation before you call a non-zero exit a failure. If it ran as designed, say so plainly and "
        "tell the user they can mark that exit code as OK in the agent's Details tab. Explain what is wrong "
        "(if anything) and why, and what to do about it."
    )


def start(agent: dict) -> Job:
    with LOCK:
        job = Job(agent)
        JOBS[job.id] = job
        BY_AGENT[agent["id"]] = job.id
    _spawn(job, snapshot_prompt(agent), agent.get("cwd"))
    return job


def reply(job: Job, text: str, cwd: str | None):
    if job.busy:
        raise RuntimeError("Claude is still answering.")
    _spawn(job, text, cwd)


def _system_file(name: str, text: str) -> str:
    """Write a system prompt to a file. A .cmd shim can't safely take multi-line text on its command line."""
    agents.STATE_DIR.mkdir(parents=True, exist_ok=True)
    p = agents.STATE_DIR / f"{name}-system.txt"
    p.write_text(text, encoding="utf-8")
    return str(p)


def _command(system: str, sysname: str, allowed: list[str]) -> tuple[list[str], bool]:
    """Build the claude command. Returns (args, prompt_on_stdin).

    On Windows the prompt goes in on stdin and the system prompt in a file, so quoting never
    matters. A .cmd or .bat shim (an npm-style install) is run through `cmd /c`.
    """
    if not IS_WIN:
        return [CLAUDE, "-p", "--output-format", "stream-json", "--verbose",
                "--append-system-prompt", system, "--allowedTools", *allowed], False
    base = [CLAUDE]
    if CLAUDE.lower().endswith((".cmd", ".bat")):
        base = [os.environ.get("COMSPEC", "cmd.exe"), "/c", CLAUDE]
    return base + ["-p", "--output-format", "stream-json", "--verbose",
                   "--append-system-prompt-file", _system_file(sysname, system),
                   "--allowedTools", *allowed], True


def _popen(cmd: list[str], cwd: str, stdin_prompt: str | None) -> subprocess.Popen:
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         stdin=subprocess.PIPE if stdin_prompt is not None else subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace", bufsize=1,
                         creationflags=agents.NO_WINDOW)
    if stdin_prompt is not None:
        try:
            p.stdin.write(stdin_prompt)
            p.stdin.close()
        except OSError:
            pass
    return p


def _spawn(job: Job, prompt: str, cwd: str | None):
    cmd, on_stdin = _command(SYSTEM, "diagnose", ALLOWED)
    if not on_stdin:
        cmd.insert(2, prompt)  # macOS passes the prompt right after -p
    if MODEL:
        cmd += ["--model", MODEL]
    if job.session:
        cmd += ["--resume", job.session]
    cwd = cwd if cwd and os.path.isdir(cwd) else str(agents.HOME)
    job.busy = True
    job.emit({"type": "user", "text": prompt if job.session else "Diagnose this agent."})

    def work():
        try:
            job.proc = _popen(cmd, cwd, prompt if on_stdin else None)
            for line in job.proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                job.session = ev.get("session_id") or job.session
                for out in _translate(ev):
                    job.emit(out)
            err = job.proc.stderr.read().strip()
            rc = job.proc.wait()
            if rc != 0 and err:
                job.emit({"type": "error", "text": err[-1500:]})
        except OSError as e:
            job.emit({"type": "error", "text": f"Can't start claude: {e}"})
        finally:
            job.busy = False
            job.emit({"type": "done"})

    threading.Thread(target=work, daemon=True).start()


def _translate(ev: dict):
    t = ev.get("type")
    if t == "assistant":
        for block in ev.get("message", {}).get("content", []):
            if block.get("type") == "text" and block.get("text", "").strip():
                yield {"type": "text", "text": block["text"]}
            elif block.get("type") == "tool_use":
                inp = block.get("input", {})
                summary = inp.get("command") or inp.get("file_path") or inp.get("pattern") or json.dumps(inp)[:120]
                yield {"type": "tool", "name": block.get("name"), "text": str(summary)[:300]}
    elif t == "result" and ev.get("is_error"):
        yield {"type": "error", "text": str(ev.get("result", "Claude reported an error."))[:1500]}


def stop(job: Job):
    if job.proc and job.proc.poll() is None:
        job.proc.terminate()


FIND_SYSTEM = (
    "You help the user register a skill or agent with a monitoring dashboard when they don't know where it lives. "
    "Search read-only (Glob, Grep, directory listings) under ~/.claude/skills, ~/.claude/plugins, and the user's code folders (~/Code, or ~/Claude on Windows). Be quick: at most a few searches. "
    "When you have the best match, end your answer with ONE line in exactly this form and nothing after it: "
    'FOUND: {"name": "...", "path": "<absolute folder or file>", "description": "<one line>", "version_file": "<absolute plugin.json or null>"} '
    'If nothing matches, end with: FOUND: null'
)


def start_find(kind: str, query: str) -> Job:
    agent = {"id": f"find:{uuid.uuid4().hex[:6]}", "status": "ok", "reason": "", "cwd": str(agents.HOME)}
    with LOCK:
        job = Job(agent)
        JOBS[job.id] = job
    prompt = f"Find the {kind} the user describes: {query!r}. Report the best match."
    cmd, on_stdin = _command(FIND_SYSTEM, "find", FIND_ALLOWED)
    if not on_stdin:
        cmd.insert(2, prompt)
    if MODEL:
        cmd += ["--model", MODEL]
    job.busy = True
    job.emit({"type": "user", "text": f"Find the {kind}: {query}"})

    def work():
        try:
            job.proc = _popen(cmd, str(agents.HOME), prompt if on_stdin else None)
            for line in job.proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                for out in _translate(ev):
                    job.emit(out)
            job.proc.wait()
        except OSError as e:
            job.emit({"type": "error", "text": f"Can't start claude: {e}"})
        finally:
            job.busy = False
            job.emit({"type": "done"})

    threading.Thread(target=work, daemon=True).start()
    return job

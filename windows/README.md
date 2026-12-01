# Agent Dashboard for Windows

A native window that shows your Task Scheduler jobs and Claude scheduled tasks, flags the ones that are failed, late, or stuck, and lets you run, stop, turn off, and diagnose them. It needs no administrator rights.

## Run it

1. Double-click `AgentDashboard.exe`. One window opens, titled "Agent Dashboard". Opening it again brings the same window forward.
2. The first time, the app asks whether to start in the background when you sign in. If you choose **Yes**, it adds a shortcut to your Startup folder that runs `AgentDashboard.exe --background`. That mode records history with no window. Before that, it asks whether to add Agent Dashboard shortcuts to your Desktop and Start menu.

The window uses the Microsoft Edge WebView2 runtime, which is already on current Windows 10 and 11. If it's missing, the app tells you and offers the download page.

Move `AgentDashboard.exe` somewhere permanent before you answer the first-run question, because the shortcuts point to where it is.

## Tray icon

While the app runs, a tray icon shows a pulse line with a status dot: green when everything is healthy, amber when something is late, red when something failed or is stuck, and gray when the server can't be reached. Hover for the count ("Agent Dashboard: 2 need attention"). Windows may put new icons in the overflow flyout; drag the icon to the taskbar to keep it visible.

Right-click the icon for a menu: a summary line, each problem agent (click one to open it in the window), **Open Agent Dashboard**, and **Quit**. A left-click opens the window.

The icon belongs to the background process, so it stays when you close the window. Opening the app starts that process if it isn't running, even if you chose not to start it at sign-in. **Quit** stops the icon, the history recording, and any open window.

## Notifications

The app sends a Windows notification when an agent fails, gets stuck, or (if you turn it on) runs late. It sends one per incident, after the problem shows up in two checks in a row (about a minute), and not again for the same incident. Alerts come from the tray icon. If it isn't up, they come from a PowerShell balloon tip. Both appear as ordinary Windows toasts.

To turn them off, open **Settings** and clear **Send notifications**, or clear one event type. To silence a single agent, clear **Notify me when this agent has a problem** in its **Details** tab. **Send a test notification** checks that Windows shows them. If you see nothing, check that Focus assist (Do not disturb) is off and that notifications are on in **Settings** > **System** > **Notifications**. Windows ignores the sound switch for these toasts.

## Updates

The app checks the project's GitHub Releases about every six hours. When there's a newer version, **Settings** shows **Update and restart** and the tray menu shows "Update available". Nothing installs until you click it. The app downloads only from the project's own releases over HTTPS and refuses a file whose SHA-256 checksum doesn't match. The version number is in the bottom bar. To stop checking, add `"updates": {"check": false}` to `config.json`.

## What leaves your PC

Almost nothing. The dashboard, history, notes, and settings stay on your PC, and the server answers only on `127.0.0.1`. Three things connect outside:

1. **Update checks.** About every six hours the app asks GitHub for the newest release (`https://api.github.com/repos/<repo>/releases/latest`). If you click **Update and restart**, it also downloads the new version from `github.com`. GitHub sees your PC's IP address and the user agent `AgentDashboard-updater`. The app sends no personal or agent data. To turn this off, add `"updates": {"check": false}` to `%USERPROFILE%\.agent-dashboard\config.json`.
2. **Diagnose with Claude.** When you click it, the app runs `claude -p` with read-only tools. That agent's details go to Claude through your own Claude Code sign-in: its name, status, schedule, command line, file paths, and whatever log lines or script files Claude reads while investigating. Your Claude Code account and organization settings cover it.
3. **Ask Claude to find it** (in the **Add** dialog). It sends your search words to Claude, and Claude reads file names and short descriptions under your skills and project folders.

Nothing else leaves your PC.

## What it lists

Task Scheduler tasks (outside `\Microsoft\`) whose action runs `python`, `pythonw`, `py`, `node`, `claude`, `pwsh`, `powershell`, `cmd`, `wscript`, `cscript`, or a program under your profile folder. Vendor tasks (OneDrive, Google, Edge, Adobe, and similar) are skipped. To change that, add lists to `%USERPROFILE%\.agent-dashboard\config.json`:

```json
{
  "include": ["Some Vendor Task"],
  "exclude": ["MailAgent-test"],
  "tasks_json": "C:\path\to\scheduled-tasks.json",
  "agents": {
    "\MailAgent-me": {"logs": ["C:\Users\me\mail\agent.log"]}
  }
}
```

`include` and `exclude` match any part of the task's full path and name. An agent's key is its full task path, such as `\MailAgent-me`. The other per-agent settings in the main README (`heartbeat`, `max_run_secs`, `late_after_secs`, `sends_email`) work too.

Task Scheduler doesn't keep a task's output, so the **Logs** tab is empty until you add a `logs` list.

Claude scheduled tasks are read from `scheduled-tasks.json`. On the Windows Claude app this was found under `%LOCALAPPDATA%\Claude-Data\<id>\claude-code-sessions\`. Set `tasks_json` if yours is elsewhere.

## Adding skills

Select **+ Add**, then **A skill**. The dialog lists **Found on this computer**: installed and enabled Claude plugins, the skills in `%USERPROFILE%\.claude\skills`, the Claude app's own skills, and skills in your project folders. Nothing is added until you select it, so a skill that was only installed to support another one doesn't land on your dashboard by accident.

- A plugin shows as one entry with an **Includes** line. Adding it adds one entry, not each skill inside it.
- Helper skills (the ones Claude marks as used only by other skills) are hidden unless you select **Show helper skills**.
- If the same skill exists in several folders (release snapshots, worker clones, older builds), only the newest copy is listed: the highest version, then a copy outside scratch and snapshot folders, then the most recently edited. The row says "newest of N copies".
- **Hide** removes a suggestion for good. **Restore** brings hidden ones back.
- If your skill isn't listed, search by name, select **Ask Claude to find it**, or add `"code_roots": ["C:\\path\\to\\projects"]` to `config.json` so project folders outside the usual ones are searched.

## Statuses

| Status | Meaning on Windows |
| --- | --- |
| off | The task is disabled. |
| running | The task is running. |
| failed | The last result isn't success. `0x1` means the script exited with code 1. A task that hasn't run yet, or that you stopped, isn't a failure. |
| late | No run for longer than the schedule allows plus 20 minutes. Repeating tasks get twice their interval. Time your PC spent asleep doesn't count. Sign-in and startup tasks are never late. |
| stuck | Running longer than twice its repeat interval (at least 1 hour). A keep-alive task is never stuck for running long. |

A task counts as keep-alive when it has a sign-in trigger and no execution time limit (Task Scheduler's "Stop the task if it runs longer than" is off), or when its entry under `agents` in `config.json` sets `"keep_alive": true` (`false` turns this off). A keep-alive task shows as running however long it has been up. To catch a hung daemon, give it a `heartbeat` file list and a `late_after_secs`: the task shows as late when none of those files has changed for that long, even while it is running.

## Where your data lives

Everything is in `%USERPROFILE%\.agent-dashboard\`: `token`, `config.json`, `registry.json`, `notes.json`, `history.db` (30 days), `alerts.json`, `notify-state.json`, `window.json`, `startup.json`, and `server.log`. The exe carries none of this. Each user gets a new token on first run.

## Reload

The page removes its token from the address bar after it loads. The server accepts a session cookie for the page itself, so F5 and Ctrl+R still work.

## Build it

Run `windows\build.cmd` with Python 3.12 on the PATH. It installs PyInstaller, pywebview, pystray, and Pillow into your user profile and writes `windows\dist\AgentDashboard.exe`. The exe isn't code-signed, so SmartScreen may warn the first time a downloaded copy runs.

## Uninstall

1. Choose **Quit** from the tray icon's menu (or end `AgentDashboard.exe` in Task Manager).
2. Delete `Agent Dashboard (background).lnk` from `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`.
3. Delete `Agent Dashboard.lnk` from `%APPDATA%\Microsoft\Windows\Start Menu\Programs`.
4. Delete the `%USERPROFILE%\.agent-dashboard` folder and `AgentDashboard.exe`.

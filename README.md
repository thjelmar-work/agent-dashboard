# Agent Dashboard

A small Windows app that shows your scheduled jobs and Claude scheduled tasks in one window. It flags the ones that failed, are late, or are stuck, sends a notification when one breaks, and lets you run, stop, turn off, and diagnose them.

It runs on your PC and needs no administrator rights. It only looks at things unless you click a button. Apart from checking GitHub for updates (and, only if you turn on the optional Pokémon sprites in Settings, downloading each sprite once from GitHub), it sends nothing anywhere unless you click **Diagnose with Claude**, which sends that agent's details to Claude through your own Claude Code account.

## Install

1. Open the **Releases** page of this repository and download `AgentDashboard.exe` from the newest release.
2. Move it to a folder you own, such as `C:\Users\<you>\Programs`. Don't leave it in Downloads: the shortcuts the app makes point to wherever it is.
3. Double-click it. The first time, it asks whether to add Desktop and Start menu shortcuts, and whether to start in the background when you sign in.

You need Windows 10 or 11 with the Microsoft Edge WebView2 runtime (already on current Windows). For **Diagnose with Claude**, install Claude Code.

Windows may show a SmartScreen warning the first time, because the program isn't code-signed. Choose **More info**, then **Run anyway**, if you downloaded it from this repository's Releases page.

## Updates

The app checks this repository's Releases about every six hours. When a new version is out, Settings shows **Update and restart**, and the tray menu shows "Update available". Nothing installs until you click. The app downloads only from this repository over HTTPS and refuses a file whose SHA-256 checksum doesn't match the one GitHub published. To stop checking, add `"updates": {"check": false}` to `%USERPROFILE%\.agent-dashboard\config.json`.

## Guide

See [windows/README.md](windows/README.md) for what the app lists, the tray icon, notifications, settings, where your data lives, and how to uninstall.

## Security notes

- The server binds to `127.0.0.1` only. Every request needs a random token that is created on each PC, and a localhost `Host` header.
- **Diagnose with Claude** runs `claude -p` with read-only tools only (read, search, and a short list of read-only PowerShell commands).
- The program carries no personal configuration, history, or token. Each user's data lives in `%USERPROFILE%\.agent-dashboard\`.
- Only people with write access to this repository can publish a release.

## Build it yourself

Run `windows\build.cmd` with Python 3.12 on the PATH. It installs PyInstaller, pywebview, pystray, and Pillow for the current user and writes `windows\dist\AgentDashboard.exe`. Run the tests with `python -m unittest discover -s tests -t .`.

Releases are built and published by the maintainer.

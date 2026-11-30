#!/usr/bin/env python3
"""Register a skill or agent with the Agent Dashboard.

Anything the system scheduler (launchd or Task Scheduler) runs or the Claude app schedules shows up by itself. Use this
for what doesn't: skills, and agents that run some other way.

    register.py add --kind skill --name my-skill --path ~/Code/my-skill/plugins/my-skill \\
        --version-file ~/Code/my-skill/plugins/my-skill/.claude-plugin/plugin.json \\
        --description "Does one useful thing"
    register.py add --kind agent --name "Sync worker" --path ~/Code/sync --process-match "sync_worker.py"
    register.py list
    register.py remove --name my-skill

Adding the same name again updates the entry, so it's safe to run twice.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

STATE_DIR = Path(os.environ.get("AGENT_DASHBOARD_STATE") or Path.home() / ".agent-dashboard")
REGISTRY = STATE_DIR / "registry.json"
KINDS = ("skill", "agent")


def load() -> dict:
    try:
        data = json.loads(REGISTRY.read_text(encoding="utf-8"))
        data.setdefault("items", [])
        return data
    except (OSError, ValueError):
        return {"items": []}


def save(data: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(REGISTRY)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def expand(p: str | None) -> str | None:
    return str(Path(os.path.expanduser(p)).resolve()) if p else None


def add_item(kind, name, path, description="", version_file=None, version_key="version",
             version_git=None, version_url=None, heartbeat=None, max_age_secs=None,
             process_match=None, uses=None, added_by="claude") -> tuple[bool, str, str | None]:
    """Add or update an entry. Returns (ok, message, id)."""
    if kind not in KINDS:
        return False, f"kind must be one of {KINDS}", None
    if not (name or "").strip():
        return False, "name is required", None
    p = expand(path)
    if not p or not Path(p).exists():
        return False, f"path not found: {path}", None
    item = {
        "id": "reg:" + slug(name), "kind": kind, "name": name.strip(),
        "description": description or "", "path": p,
        "version_file": expand(version_file), "version_key": version_key,
        "version_git": expand(version_git), "version_url": version_url,
        "heartbeat": expand(heartbeat), "max_age_secs": max_age_secs,
        "process_match": process_match, "skills": uses or [],
        "added_by": added_by, "added": dt.datetime.now().isoformat(timespec="seconds"),
    }
    item = {k: v for k, v in item.items() if v not in (None, "", [])}
    data = load()
    for i, old in enumerate(data["items"]):
        if old["id"] == item["id"]:
            item["added"] = old.get("added", item["added"])
            data["items"][i] = item
            save(data)
            return True, f"updated: {item['name']} ({kind})", item["id"]
    data["items"].append(item)
    save(data)
    return True, f"added: {item['name']} ({kind})", item["id"]


def remove_by_id(item_id: str) -> bool:
    data = load()
    keep = [i for i in data["items"] if i["id"] != item_id]
    if len(keep) == len(data["items"]):
        return False
    data["items"] = keep
    save(data)
    return True


def set_description(item_id: str, text: str) -> bool:
    data = load()
    for it in data["items"]:
        if it["id"] == item_id:
            it["description"] = text.strip()[:500]
            save(data)
            return True
    return False


def cmd_add(a) -> int:
    ok, msg, _ = add_item(a.kind, a.name, a.path, a.description or "", a.version_file, a.version_key,
                          a.version_git, a.version_url, a.heartbeat, a.max_age_secs,
                          a.process_match, a.uses, a.added_by)
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def cmd_list(_a) -> int:
    items = load()["items"]
    if not items:
        print("Nothing registered yet.")
    for it in items:
        print(f"{it['kind']:6} {it['name']:30} {it['path']}")
    return 0


def cmd_remove(a) -> int:
    if not remove_by_id("reg:" + slug(a.name)):
        print(f"error: not registered: {a.name}", file=sys.stderr)
        return 1
    print(f"removed: {a.name}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="Add or update an entry")
    add.add_argument("--kind", choices=KINDS, required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--path", required=True, help="Folder or file where it lives")
    add.add_argument("--description")
    add.add_argument("--version-file", help="JSON file holding a version, such as plugin.json")
    add.add_argument("--version-key", default="version")
    add.add_argument("--version-git", help="Git repo to read the version from (git describe)")
    add.add_argument("--version-url", help="URL that returns JSON with a version")
    add.add_argument("--heartbeat", help="File the agent updates on each run")
    add.add_argument("--max-age-secs", type=int, help="With --heartbeat: how stale before it counts as late")
    add.add_argument("--process-match", help="Text to match in the process list to tell it's running")
    add.add_argument("--uses", action="append", help="Skill this agent uses (repeat for several)")
    add.add_argument("--added-by", default="claude", choices=("claude", "user"))
    add.set_defaults(fn=cmd_add)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    rm = sub.add_parser("remove")
    rm.add_argument("--name", required=True)
    rm.set_defaults(fn=cmd_remove)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())

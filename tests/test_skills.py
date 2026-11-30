"""Skill discovery for the Add dialog: finds what's installed, groups plugin skills under their plugin, hides
helper and trashed skills, and never lists what's already added or hidden. Uses a fake home folder."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agents


def skill(folder: Path, name: str, desc: str = "does a thing", extra: str = "", quote: bool = False):
    folder.mkdir(parents=True, exist_ok=True)
    n = f'"{name}"' if quote else name
    (folder / "SKILL.md").write_text(f"---\nname: {n}\ndescription: {desc}\n{extra}---\nBody\n", encoding="utf-8")


class Skills(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        h = self.home = self.tmp / "home"
        c = h / ".claude"
        # An installed, enabled plugin with a main skill, a helper (user-invocable: false) and a second skill.
        p1 = c / "plugins" / "cache" / "mkt" / "wanted" / "1.0"
        (p1 / ".claude-plugin").mkdir(parents=True)
        (p1 / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "wanted", "version": "2.0", "description": "The one I chose"}), encoding="utf-8")
        skill(p1 / "skills" / "wanted", "wanted")
        skill(p1 / "skills" / "prereq-a", "prereq-a", extra="user-invocable: false\n")
        skill(p1 / "skills" / "prereq-b", "prereq-b")
        # A plugin made only of helpers, one with no skills, and one that is switched off.
        p2 = c / "plugins" / "cache" / "mkt" / "helpers-only"
        skill(p2 / "skills" / "h1", "h1", extra="user-invocable: false\n")
        p3 = c / "plugins" / "cache" / "mkt" / "tools-only"
        (p3 / "lsp").mkdir(parents=True)
        p4 = c / "plugins" / "cache" / "mkt" / "switched-off"
        skill(p4 / "skills" / "off", "off")
        (c / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
            "wanted@mkt": [{"installPath": str(p1)}], "helpers-only@mkt": [{"installPath": str(p2)}],
            "tools-only@mkt": [{"installPath": str(p3)}], "switched-off@mkt": [{"installPath": str(p4)}]}}), encoding="utf-8")
        (c / "settings.json").write_text(json.dumps({"enabledPlugins": {"switched-off@mkt": False}}), encoding="utf-8")
        # Copies that must never be offered: trash, and marketplace caches that aren't installed.
        skill(c / "plugins" / ".trash" / "x" / "skills" / "trashed", "trashed")
        skill(c / "plugins" / "cache" / "mkt" / "not-installed" / "skills" / "stale", "stale")
        skill(c / "skills" / ".trash" / "old", "old-trash")
        # The user's own skills: one at the top, one three levels down (as the Claude app syncs them), a quoted name.
        skill(c / "skills" / "mine", "mine", quote=True)
        skill(c / "skills" / "synced" / "abc" / "docs", "docs")
        # The same skill in the Claude app's folder (a duplicate), plus one only the app has.
        self.app = self.tmp / "claude-app" / "skills-plugin"
        skill(self.app / "a" / "b" / "skills" / "docs", "docs")
        skill(self.app / "a" / "b" / "skills" / "only-in-app", "only-in-app")
        # A project's own skill, and a loose skill whose name matches a plugin's bundled one.
        self.code = self.tmp / "code"
        skill(self.code / "proj" / ".claude" / "skills" / "projskill", "projskill")
        skill(self.code / "other" / "prereq-b", "prereq-b")
        self.state = self.tmp / "state"
        self.patches = [
            mock.patch.object(agents, "HOME", h), mock.patch.object(agents, "CODE_ROOTS", [self.code]),
            mock.patch.object(agents, "STATE_DIR", self.state), mock.patch.object(agents, "CONFIG_PATH", self.state / "config.json"),
            mock.patch.object(agents, "REGISTRY_PATH", self.state / "registry.json"),
            mock.patch.object(agents, "_claude_app_skill_roots", lambda: [self.app]),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def names(self, **kw):
        return [r["name"] for r in agents.search_skills("", **kw)["results"]]

    def test_finds_installed_skills_once_each(self):
        n = self.names()
        for want in ("wanted", "mine", "docs", "only-in-app", "projskill"):
            self.assertIn(want, n)
        self.assertEqual(n.count("docs"), 1)                       # the Claude app's copy is a duplicate
        self.assertEqual(len(n), len(set(n)))

    def test_plugin_is_one_entry_and_prereqs_are_not_listed_alone(self):
        n = self.names()
        self.assertEqual(n.count("wanted"), 1)
        self.assertNotIn("prereq-a", n)                            # a helper inside the plugin
        self.assertNotIn("prereq-b", n)                            # bundled in the plugin, and a loose copy exists elsewhere
        plugin = next(r for r in agents.search_skills("")["results"] if r["name"] == "wanted")
        self.assertTrue(plugin["plugin"])
        self.assertEqual(plugin["members"], ["prereq-b", "wanted"])  # the helper isn't shown as a member
        self.assertEqual(plugin["version"], "2.0")
        self.assertEqual(plugin["description"], "The one I chose")
        self.assertTrue(plugin["version_file"].endswith("plugin.json"))

    def test_never_offers_trash_caches_or_unavailable_plugins(self):
        n = self.names(helpers=True)
        for bad in ("trashed", "stale", "old-trash", "off", "tools-only"):
            self.assertNotIn(bad, n)

    def test_nested_and_quoted_skills(self):
        n = self.names()
        self.assertIn("docs", n)                                   # three folders down
        self.assertIn("mine", n)                                   # quotes around the name are dropped
        self.assertNotIn('"mine"', n)

    def test_helper_only_plugin_hidden_until_asked(self):
        self.assertNotIn("helpers-only", self.names())
        self.assertIn("helpers-only", self.names(helpers=True))
        self.assertEqual(agents.search_skills("")["helpers"], 1)

    def test_hide_and_restore(self):
        r = next(x for x in agents.search_skills("")["results"] if x["name"] == "mine")
        agents.set_skill_hidden(r["key"])
        out = agents.search_skills("")
        self.assertNotIn("mine", [x["name"] for x in out["results"]])
        self.assertEqual(out["hidden"], 1)
        agents.restore_hidden_skills()
        self.assertIn("mine", self.names())
        self.assertEqual(agents.search_skills("")["hidden"], 0)

    def test_already_added_skills_are_not_offered_again(self):
        mine = next(x for x in agents.search_skills("")["results"] if x["name"] == "mine")
        (self.state).mkdir(parents=True, exist_ok=True)
        (self.state / "registry.json").write_text(json.dumps({"items": [{"id": "reg:mine", "kind": "skill", "name": "mine", "path": mine["path"]}]}), encoding="utf-8")
        self.assertNotIn("mine", self.names())
        (self.state / "registry.json").write_text(json.dumps({"items": [{"id": "reg:x", "kind": "skill", "name": "Wanted", "path": "/elsewhere"}]}), encoding="utf-8")
        self.assertNotIn("wanted", self.names())                   # same name, different path

    def test_search_matches_a_skill_inside_a_plugin(self):
        out = agents.search_skills("prereq-b")["results"]
        self.assertEqual([r["name"] for r in out], ["wanted"])
        self.assertEqual(agents.search_skills("nothing like this")["results"], [])

    def copy(self, where: Path, name: str, version):
        """A copy of a skill inside a project folder that carries a plugin.json with the given version."""
        plugin = where
        (plugin / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        if version is not None:
            (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name, "version": version}), encoding="utf-8")
        skill(plugin / "skills" / name, name)

    def pick(self, name):
        hits = [r for r in agents.search_skills("")["results"] if r["name"] == name]
        self.assertEqual(len(hits), 1, "one entry per skill name")
        return hits[0]

    def test_newest_version_wins_and_older_copies_are_counted(self):
        for v, folder in (("1.0.9", "a"), ("1.0.34", "b"), ("1.0.10", "c")):
            self.copy(self.code / "tool" / folder, "multi", v)
        best = self.pick("multi")
        self.assertEqual(best["version"], "1.0.34")                # numbers, not text: 1.0.34 beats 1.0.9
        self.assertEqual(best["older"], 2)

    def test_version_ties_prefer_a_real_folder_over_scratch(self):
        import os
        real = self.code / "real" / "plugins" / "p"
        scratch = self.code / "workers" / "job1" / "clone" / "p"
        self.copy(real, "tied", "3.1.0")
        self.copy(scratch, "tied", "3.1.0")
        os.utime(scratch / "skills" / "tied" / "SKILL.md", (4_000_000_000, 4_000_000_000))   # scratch copy is newer on disk
        self.assertIn("real", self.pick("tied")["path"])
        self.assertNotIn("workers", self.pick("tied")["path"])

    def test_a_higher_version_in_scratch_still_wins(self):
        self.copy(self.code / "real" / "p", "grows", "1.0.0")
        self.copy(self.code / "workers" / "x" / "p", "grows", "1.1.0")
        self.assertEqual(self.pick("grows")["version"], "1.1.0")

    def test_copy_without_a_version_loses_to_one_with_a_version(self):
        self.copy(self.code / "a" / "p", "maybe", None)
        self.copy(self.code / "b" / "p", "maybe", "0.0.1")
        self.assertEqual(self.pick("maybe")["version"], "0.0.1")

    def test_result_does_not_depend_on_scan_order(self):
        for folder, v in (("zzz", "2.0.0"), ("aaa", "1.0.0"), ("mmm", "1.5.0")):
            self.copy(self.code / folder / "p", "ordered", v)
        a = self.pick("ordered")["path"]
        with mock.patch.object(agents, "CODE_ROOTS", [self.code, self.code]):   # scanned twice, same folders
            b = self.pick("ordered")["path"]
        self.assertEqual(a, b)
        self.assertEqual(self.pick("ordered")["older"], 2)          # the same folder seen twice isn't counted twice

    def test_version_key(self):
        self.assertGreater(agents.version_key("1.0.34"), agents.version_key("1.0.9"))
        self.assertGreater(agents.version_key("v2"), agents.version_key("1.99.99"))
        self.assertEqual(agents.version_key(None), ())
        self.assertEqual(agents.version_key("weird"), ())

    def test_missing_plugin_files_are_harmless(self):
        (self.home / ".claude" / "plugins" / "installed_plugins.json").unlink()
        n = self.names()
        self.assertIn("mine", n)
        self.assertNotIn("wanted", n)


if __name__ == "__main__":
    unittest.main()

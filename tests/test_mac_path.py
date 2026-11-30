"""The macOS code path still imports and works. These tests pretend to be on macOS (sys.platform is patched
and the launchctl calls are faked), so they run on any OS."""
import datetime as dt
import importlib
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class MacPath(unittest.TestCase):
    def setUp(self):
        self.patch = mock.patch.object(sys, "platform", "darwin")
        self.patch.start()
        import agents
        self.agents = importlib.reload(agents)

    def tearDown(self):
        self.patch.stop()
        import agents
        importlib.reload(agents)
        import diagnose
        importlib.reload(diagnose)

    def test_imports_as_mac(self):
        self.assertFalse(self.agents.IS_WIN)
        self.assertIsInstance(self.agents.UID, int)
        self.assertEqual(self.agents.NO_WINDOW, 0)
        import diagnose
        d = importlib.reload(diagnose)
        self.assertIn("Bash(launchctl print:*)", d.ALLOWED)
        self.assertNotIn("PowerShell(Get-Process:*)", d.ALLOWED)
        cmd, on_stdin = d._command("sys prompt", "t", ["Read"])
        self.assertFalse(on_stdin)
        self.assertIn("--append-system-prompt", cmd)

    def test_launchd_agent_status(self):
        a = self.agents
        with tempfile.TemporaryDirectory() as tmp:
            plist = Path(tmp) / "com.example.job.plist"
            plist.write_bytes(plistlib.dumps({"Label": "com.example.job", "StartInterval": 900,
                                              "ProgramArguments": ["/bin/echo"]}))
            printed = "state = not running\n\tlast exit code = 3\n\truns = 7\n"

            def fake_run(cmd, timeout=10):
                return (0, printed) if cmd[:2] == ["launchctl", "print"] else (0, "")

            with mock.patch.object(a, "LAUNCH_DIR", Path(tmp)), mock.patch.object(a, "run", fake_run):
                found = a.discover_launchd({})
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["status"], "failed")
        self.assertEqual(found[0]["last_exit"], 3)
        self.assertEqual(found[0]["runs"], 7)
        self.assertEqual(found[0]["schedule"], "every 15 minutes")

    def test_launchd_ok_exit_codes(self):
        a = self.agents
        with tempfile.TemporaryDirectory() as tmp:
            plist = Path(tmp) / "com.example.report.plist"
            plist.write_bytes(plistlib.dumps({"Label": "com.example.report", "StartInterval": 900, "ProgramArguments": ["/bin/echo"]}))
            printed = "state = not running\n\tlast exit code = 1\n\truns = 2\n"
            fake = lambda cmd, timeout=10: (0, printed) if cmd[:2] == ["launchctl", "print"] else (0, "")
            with mock.patch.object(a, "LAUNCH_DIR", Path(tmp)), mock.patch.object(a, "run", fake):
                self.assertEqual(a.discover_launchd({})[0]["status"], "failed")
                found = a.discover_launchd({"agents": {"com.example.report": {"ok_exit_codes": [1]}}})
        self.assertEqual(found[0]["status"], "ok")

    def test_mac_actions_use_launchctl(self):
        a = self.agents
        calls = []
        with mock.patch.object(a, "run", lambda cmd, timeout=10: (calls.append(cmd) or (0, ""))):
            ok, _ = a.act({"kind": "launchd", "label": "com.x", "plist": "/p.plist", "pid": 5}, "restart")
        self.assertTrue(ok)
        self.assertEqual(calls[0][:3], ["launchctl", "kickstart", "-k"])

    def test_cron_unchanged(self):
        m = self.agents.cron_matcher("30 7 * * 1-5")
        self.assertTrue(m(dt.datetime(2026, 12, 2, 7, 30)))
        self.assertFalse(m(dt.datetime(2026, 12, 5, 7, 30)))  # Saturday


class Shared(unittest.TestCase):
    def test_all_modules_import(self):
        for name in ("agents", "history", "diagnose", "register", "winsched", "server"):
            importlib.import_module(name)


if __name__ == "__main__":
    unittest.main()

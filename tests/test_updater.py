"""The self-updater: version comparison, release parsing, checksum checks, and the exe swap.
Network and the exe are faked, so these run on any OS."""
import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import updater
import version

REPO = "acme/agent-dashboard"
BASE = f"https://github.com/{REPO}/releases/download/v1.2.0/"
GOOD = b"MZ" + b"\x00" * 100


def release(tag="v1.2.0", digest=True, sha_file=False, url_base=BASE, **kw):
    sha = hashlib.sha256(GOOD).hexdigest()
    assets = [{"name": "AgentDashboard.exe", "browser_download_url": url_base + "AgentDashboard.exe", "size": len(GOOD),
               **({"digest": "sha256:" + sha} if digest else {})}]
    if sha_file:
        assets.append({"name": "AgentDashboard.exe.sha256", "browser_download_url": url_base + "AgentDashboard.exe.sha256"})
    return {"tag_name": tag, "body": "Fixes things", "published_at": "2026-12-01T00:00:00Z", "html_url": "x", "assets": assets, **kw}


class Versions(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(updater.parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(updater.parse_version("1.10"), (1, 10))
        for bad in ("", "latest", "v1.2.3-beta", "1..2", None):
            self.assertIsNone(updater.parse_version(bad), bad)

    def test_newer(self):
        self.assertTrue(updater.is_newer("v1.0.1", "1.0.0"))
        self.assertTrue(updater.is_newer("1.10.0", "1.9.9"))      # numbers, not text
        self.assertTrue(updater.is_newer("2.0", "1.9.9"))
        self.assertFalse(updater.is_newer("1.0.0", "1.0.0"))
        self.assertFalse(updater.is_newer("1.0", "1.0.0"))
        self.assertFalse(updater.is_newer("0.9.0", "1.0.0"))
        self.assertFalse(updater.is_newer("garbage", "1.0.0"))


class PickRelease(unittest.TestCase):
    def test_uses_github_digest(self):
        r = updater.pick_release(release(), REPO)
        self.assertEqual(r["version"], "1.2.0")
        self.assertEqual(r["sha256"], hashlib.sha256(GOOD).hexdigest())
        self.assertTrue(r["url"].endswith("AgentDashboard.exe"))

    def test_falls_back_to_sha256_file(self):
        sha = hashlib.sha256(GOOD).hexdigest()
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = f"{sha}  AgentDashboard.exe\n".encode()
        with mock.patch("updater.urllib.request.urlopen", return_value=fake):
            r = updater.pick_release(release(digest=False, sha_file=True), REPO)
        self.assertEqual(r["sha256"], sha)

    def test_no_checksum_means_no_sha(self):
        self.assertIsNone(updater.pick_release(release(digest=False), REPO)["sha256"])

    def test_rejects_other_repos_and_hosts(self):
        self.assertIsNone(updater.pick_release(release(url_base="https://evil.example/releases/"), REPO))
        self.assertIsNone(updater.pick_release(release(url_base="https://github.com/other/repo/releases/download/v1/"), REPO))
        self.assertIsNone(updater.pick_release(release(url_base=BASE.replace("https", "http")), REPO))

    def test_ignores_drafts_prereleases_and_odd_tags(self):
        self.assertIsNone(updater.pick_release(release(draft=True), REPO))
        self.assertIsNone(updater.pick_release(release(prerelease=True), REPO))
        self.assertIsNone(updater.pick_release(release(tag="nightly"), REPO))

    def test_no_exe_asset(self):
        r = release()
        r["assets"] = []
        self.assertIsNone(updater.pick_release(r, REPO))


class Check(unittest.TestCase):
    def setUp(self):
        self.saved = (version.UPDATE_REPO, version.__version__, dict(updater._state))
        version.UPDATE_REPO, version.__version__ = REPO, "1.0.0"
        updater._state.update(checked=0.0, info=None, installing=False, message="")
        self.cfg = mock.patch("agents.load_config", return_value={})
        self.cfg.start()

    def tearDown(self):
        self.cfg.stop()
        version.UPDATE_REPO, version.__version__ = self.saved[:2]
        updater._state.clear()
        updater._state.update(self.saved[2])

    def test_available(self):
        with mock.patch("updater._get_json", return_value=release()):
            c = updater.check(force=True)
        self.assertTrue(c["available"])
        self.assertEqual((c["current"], c["latest"]), ("1.0.0", "1.2.0"))

    def test_up_to_date(self):
        version.__version__ = "1.2.0"
        with mock.patch("updater._get_json", return_value=release()):
            self.assertFalse(updater.check(force=True)["available"])

    def test_disabled_when_no_repo_or_config_off(self):
        version.UPDATE_REPO = ""
        self.assertFalse(updater.check()["enabled"])
        version.UPDATE_REPO = REPO
        with mock.patch("agents.load_config", return_value={"updates": {"check": False}}):
            self.assertFalse(updater.check()["enabled"])

    def test_result_is_cached(self):
        with mock.patch("updater._get_json", return_value=release()) as g:
            updater.check(force=True)
            updater.check()
            updater.check()
        self.assertEqual(g.call_count, 1)

    def test_network_error_is_reported_not_raised(self):
        with mock.patch("updater._get_json", side_effect=OSError("down")):
            c = updater.check(force=True)
        self.assertFalse(c["available"])
        self.assertIn("Couldn't reach GitHub", c["error"])

    def test_release_without_checksum_is_not_offered(self):
        with mock.patch("updater._get_json", return_value=release(digest=False)):
            c = updater.check(force=True)
        self.assertFalse(c["available"])
        self.assertIn("no checksum", c["error"])

    def test_bad_repo_name(self):
        version.UPDATE_REPO = "not a repo"
        self.assertIn("invalid", updater.check(force=True)["error"])


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.exe = self.tmp / "AgentDashboard.exe"
        self.exe.write_bytes(b"MZ-old")
        self.saved = (version.UPDATE_REPO, version.__version__, dict(updater._state), updater.restart_hook)
        version.UPDATE_REPO, version.__version__ = REPO, "1.0.0"
        info = updater.pick_release(release(), REPO)
        updater._state.update(checked=0.0, info=info, installing=False, message="")
        self.patches = [mock.patch("updater.FROZEN", True), mock.patch("sys.platform", "win32"),
                        mock.patch("sys.executable", str(self.exe)), mock.patch("agents.STATE_DIR", self.tmp / "state"),
                        mock.patch("agents.load_config", return_value={})]
        for p in self.patches:
            p.start()
        self.body = GOOD
        def fake_download(url, dest, size):
            Path(dest).write_bytes(self.body)
            return hashlib.sha256(self.body).hexdigest()
        self.dl = mock.patch("updater._download", fake_download)
        self.dl.start()

    def tearDown(self):
        self.dl.stop()
        for p in self.patches:
            p.stop()
        version.UPDATE_REPO, version.__version__ = self.saved[:2]
        updater._state.clear()
        updater._state.update(self.saved[2])
        updater.restart_hook = self.saved[3]

    def test_swaps_the_exe_and_restarts(self):
        restarted = []
        updater.restart_hook = lambda: restarted.append(1)
        with mock.patch("updater.threading.Timer") as timer:
            ok, msg = updater.install()
        self.assertTrue(ok, msg)
        self.assertEqual(self.exe.read_bytes(), GOOD)                      # new exe in place
        self.assertEqual((self.tmp / "AgentDashboard.exe.old").read_bytes(), b"MZ-old")
        timer.assert_called_once()                                        # restart is scheduled, not run inline
        self.assertFalse(list((self.tmp / "state" / "updates").glob("*.download")))

    def test_without_restart_hook_says_to_reopen(self):
        updater.restart_hook = None
        ok, msg = updater.install()
        self.assertTrue(ok)
        self.assertIn("reopen", msg)

    def test_checksum_mismatch_is_discarded(self):
        self.body = b"MZ" + b"evil"
        ok, msg = updater.install()
        # the fake download reports the hash of what it wrote, so force a mismatch
        updater._state["info"]["sha256"] = "0" * 64
        ok, msg = updater.install()
        self.assertFalse(ok)
        self.assertIn("checksum", msg)
        self.assertEqual(self.exe.read_bytes(), b"MZ-old")

    def test_not_an_exe_is_discarded(self):
        self.body = b"PK-not-an-exe"
        updater._state["info"]["sha256"] = hashlib.sha256(self.body).hexdigest()
        ok, msg = updater.install()
        self.assertFalse(ok)
        self.assertEqual(self.exe.read_bytes(), b"MZ-old")

    def test_same_version_does_nothing(self):
        version.__version__ = "1.2.0"
        ok, msg = updater.install()
        self.assertFalse(ok)
        self.assertEqual(self.exe.read_bytes(), b"MZ-old")

    def test_refuses_without_checksum(self):
        updater._state["info"]["sha256"] = None
        self.assertFalse(updater.install()[0])

    def test_refuses_when_not_packaged(self):
        with mock.patch("updater.FROZEN", False):
            ok, msg = updater.install()
        self.assertFalse(ok)
        self.assertIn("can't update itself", msg)

    def test_failed_swap_puts_the_old_exe_back(self):
        real = os.replace
        calls = []
        def flaky(a, b):
            calls.append((a, b))
            if str(a).endswith(".new"):
                raise OSError("locked")
            return real(a, b)
        with mock.patch("updater.os.replace", flaky):
            ok, msg = updater.install()
        self.assertFalse(ok)
        self.assertEqual(self.exe.read_bytes(), b"MZ-old")

    def test_cleanup_removes_leftovers(self):
        (self.tmp / "AgentDashboard.exe.old").write_bytes(b"x")
        (self.tmp / "AgentDashboard.exe.new").write_bytes(b"x")
        updater.cleanup_old()
        self.assertFalse((self.tmp / "AgentDashboard.exe.old").exists())
        self.assertFalse((self.tmp / "AgentDashboard.exe.new").exists())


if __name__ == "__main__":
    unittest.main()

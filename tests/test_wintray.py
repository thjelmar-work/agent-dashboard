"""Tray icon logic and the Windows notification sender. Platform calls are faked, so these run on any OS."""
import sys
import unittest
from unittest import mock

import notify
import wintray


def ag(i, status, name=None, kind="launchd"):
    return {"id": i, "name": name or i, "status": status, "kind": kind}


class Summary(unittest.TestCase):
    def test_all_healthy(self):
        s = wintray.summarize([ag("a", "ok"), ag("b", "running"), ag("c", "off"), ag("sk", "ok", kind="skill")])
        self.assertEqual((s["state"], s["count"], s["total"]), ("ok", 0, 2))   # off agents and skills don't count
        self.assertEqual(wintray.headline(s), "All 2 agents healthy")
        self.assertEqual(wintray.tooltip(s), "Agent Dashboard: All 2 agents healthy")

    def test_one_agent_wording(self):
        self.assertEqual(wintray.headline(wintray.summarize([ag("a", "ok")])), "All 1 agent healthy")

    def test_failed_is_red_with_count(self):
        s = wintray.summarize([ag("a", "ok"), ag("b", "failed"), ag("c", "late"), ag("d", "stuck")])
        self.assertEqual((s["state"], s["count"]), ("bad", 3))
        self.assertEqual(wintray.tooltip(s), "Agent Dashboard: 3 need attention")
        self.assertEqual(wintray.headline(wintray.summarize([ag("b", "failed")])), "1 needs attention")

    def test_late_only_is_amber(self):
        self.assertEqual(wintray.summarize([ag("a", "late")])["state"], "late")

    def test_stuck_is_red(self):
        self.assertEqual(wintray.summarize([ag("a", "stuck")])["state"], "bad")

    def test_unreachable_is_gray(self):
        s = wintray.summarize(None)
        self.assertEqual(s["state"], "down")
        self.assertEqual(wintray.tooltip(s), "Agent Dashboard: Can't reach the dashboard server")

    def test_skill_and_off_problems_ignored(self):
        s = wintray.summarize([ag("sk", "failed", kind="skill"), ag("x", "off")])
        self.assertEqual(s["state"], "ok")

    def test_problems_sorted_failed_first(self):
        s = wintray.summarize([ag("l", "late", "Zed"), ag("f", "failed", "Alpha")])
        self.assertEqual([p["id"] for p in s["problems"]], ["f", "l"])


class Menu(unittest.TestCase):
    def test_shape(self):
        m = wintray.menu_spec(wintray.summarize([ag("a", "failed", "Digest"), ag("b", "ok")]))
        self.assertEqual(m[0], {"text": "1 needs attention", "enabled": False})              # disabled summary
        self.assertEqual(m[1], {"text": "Digest (failed)", "enabled": True, "action": "open_agent", "arg": "a"})
        self.assertTrue(m[2].get("separator"))
        self.assertEqual([i.get("action") for i in m[3:]], ["open", "quit"])
        self.assertEqual(m[3]["text"], "Open Agent Dashboard")
        self.assertEqual(m[4]["text"], "Quit")

    def test_update_entry(self):
        m = wintray.menu_spec(wintray.summarize([ag("a", "ok")]), update="1.3.0")
        self.assertIn({"text": "Update available: v1.3.0", "enabled": True, "action": "open"}, m)
        self.assertNotIn("Update available", " ".join(i.get("text", "") for i in wintray.menu_spec(wintray.summarize([ag("a", "ok")]))))

    def test_healthy_menu_has_no_agent_entries(self):
        m = wintray.menu_spec(wintray.summarize([ag("a", "ok")]))
        self.assertEqual([i.get("action") for i in m if not i.get("separator")], [None, "open", "quit"])

    def test_long_list_is_capped(self):
        m = wintray.menu_spec(wintray.summarize([ag(str(i), "failed", f"n{i:02}") for i in range(12)]), max_problems=8)
        self.assertEqual(sum(1 for i in m if i.get("action") == "open_agent"), 8)
        self.assertTrue(any("4 more" in i.get("text", "") for i in m))

    def test_unreachable_menu(self):
        m = wintray.menu_spec(wintray.summarize(None))
        self.assertEqual(m[0]["text"], "Can't reach the dashboard server")
        self.assertFalse(m[0]["enabled"])


class Icon(unittest.TestCase):
    def test_colors_per_state(self):
        for state, key in (("ok", "ok"), ("late", "late"), ("bad", "bad"), ("down", "down")):
            im = wintray.draw_icon(state, 64)
            self.assertEqual(im.size, (64, 64))
            px = im.getpixel((int(64 * 0.75), int(64 * 0.75)))  # the dot's centre
            want = tuple(int(wintray.COLORS[key][i:i + 2], 16) for i in (1, 3, 5))
            self.assertEqual(px[:3], want, state)

    def test_unknown_state_is_gray(self):
        a, b = wintray.draw_icon("nonsense", 32), wintray.draw_icon("down", 32)
        self.assertEqual(a.tobytes(), b.tobytes())


class FakeIcon:
    def __init__(self):
        self.icon = self.title = None
        self.menu_updates = 0
        self.visible = True
        self.notes = []
        self.stopped = False

    def update_menu(self):
        self.menu_updates += 1

    def notify(self, message, title):
        self.notes.append((title, message))

    def stop(self):
        self.stopped = True


class TrayBehaviour(unittest.TestCase):
    def make(self, fetch_results, ensure=None):
        opened, quit_calls = [], []
        t = wintray.Tray(1, lambda: "tok", opened.append, lambda: quit_calls.append(1), ensure_server=ensure)
        t.icon = FakeIcon()
        results = iter(fetch_results)
        t.fetch = lambda: next(results)
        t.fetch_update = lambda: None
        return t, opened, quit_calls

    def test_refresh_updates_icon_tooltip_and_menu(self):
        t, _, _ = self.make([[ag("a", "failed", "Digest")]])
        t.refresh()
        self.assertEqual(t.icon.title, "Agent Dashboard: 1 needs attention")
        self.assertEqual(t.icon.menu_updates, 1)
        self.assertIsNotNone(t.icon.icon)

    def test_unreachable_starts_server_then_rechecks(self):
        started = []
        t, _, _ = self.make([None, [ag("a", "ok")]], ensure=lambda: started.append(1) or True)
        t.refresh()
        self.assertEqual(started, [1])
        self.assertEqual(t.summary["state"], "ok")

    def test_unreachable_stays_gray_if_server_wont_start(self):
        t, _, _ = self.make([None], ensure=lambda: False)
        t.refresh()
        self.assertEqual(t.summary["state"], "down")

    def test_menu_actions(self):
        t, opened, quit_calls = self.make([])
        t._handler({"action": "open_agent", "arg": "launchd:\\Job"})()
        t._handler({"action": "open"})()
        self.assertEqual(opened, ["launchd:\\Job", None])
        t._handler({"action": "quit"})()
        self.assertEqual(quit_calls, [1])
        self.assertTrue(t.icon.stopped)

    def test_notify_uses_tray_icon(self):
        t, _, _ = self.make([])
        self.assertTrue(t.notify("Digest failed", "boom"))
        self.assertEqual(t.icon.notes, [("Digest failed", "boom")])
        t.icon.visible = False
        self.assertFalse(t.notify("x", "y"))      # not shown yet: caller falls back to a balloon

    def test_build_menu_with_pystray(self):
        try:
            import pystray  # noqa: F401
        except Exception:
            self.skipTest("pystray can't load here")
        t, _, _ = self.make([])
        t.summary = wintray.summarize([ag("a", "failed", "Digest")])
        items = list(t.build_menu().items)
        self.assertEqual([getattr(i, "text", "-") for i in items][:2], ["1 needs attention", "Digest (failed)"])
        self.assertEqual(items[-1].text, "Quit")


class Sender(unittest.TestCase):
    def setUp(self):
        self.saved = notify.backend

    def tearDown(self):
        notify.backend = self.saved

    def test_backend_hook_wins(self):
        calls = []
        notify.backend = lambda t, b, s: calls.append((t, b, s)) or True
        with mock.patch.object(sys, "platform", "win32"), mock.patch("winsched.balloon") as balloon:
            self.assertTrue(notify.send("Title", "Body", sound=False))
        self.assertEqual(calls, [("Title", "Body", False)])
        balloon.assert_not_called()

    def test_failed_backend_falls_back_to_balloon(self):
        notify.backend = lambda t, b, s: False
        with mock.patch.object(sys, "platform", "win32"), mock.patch("winsched.balloon", return_value=True) as balloon:
            self.assertTrue(notify.send("Title", "Body"))
        balloon.assert_called_once_with("Title", "Body")

    def test_raising_backend_falls_back(self):
        def boom(t, b, s):
            raise RuntimeError("no icon")
        notify.backend = boom
        with mock.patch.object(sys, "platform", "win32"), mock.patch("winsched.balloon", return_value=True) as balloon:
            self.assertTrue(notify.send("Title", "Body"))
        balloon.assert_called_once()

    def test_text_is_sanitized_before_it_reaches_the_backend(self):
        seen = []
        notify.backend = lambda t, b, s: seen.append((t, b)) or True
        notify.send("Bad\x00\ntitle" + "x" * 200, "line1\r\nline2\x07" + "y" * 400)
        title, body = seen[0]
        self.assertNotRegex(title + body, r"[\x00-\x1f]")
        self.assertEqual((len(title), len(body)), (80, 220))

    def test_windows_without_backend_uses_balloon(self):
        notify.backend = None
        with mock.patch.object(sys, "platform", "win32"), mock.patch("winsched.balloon", return_value=False) as balloon:
            self.assertFalse(notify.send("T", "B"))   # False tells the UI to show its own toast
        balloon.assert_called_once_with("T", "B")

    def test_mac_path_unchanged(self):
        notify.backend = None
        with mock.patch.object(sys, "platform", "darwin"), mock.patch("agents.run", return_value=(0, "")) as run:
            self.assertTrue(notify.send("T", "B"))
        self.assertEqual(run.call_args[0][0][:2], ["osascript", "-e"])

    def test_other_platform_returns_false(self):
        notify.backend = None
        with mock.patch.object(sys, "platform", "linux"):
            self.assertFalse(notify.send("T", "B"))


class Balloon(unittest.TestCase):
    def test_passes_text_in_environment_not_in_script(self):
        import winsched
        captured = {}

        class P:
            stdout = mock.Mock(readline=lambda: b"shown\n")
            def wait(self): return 0
            def kill(self): pass

        def fake_popen(cmd, **kw):
            captured.update(cmd=cmd, env=kw["env"])
            return P()

        with mock.patch("winsched.subprocess.Popen", fake_popen):
            self.assertTrue(winsched.balloon('He said "hi" & left', "body $(evil)"))
        self.assertEqual(captured["env"]["AD_TITLE"], 'He said "hi" & left')
        self.assertEqual(captured["env"]["AD_BODY"], "body $(evil)")
        import base64
        script = base64.b64decode(captured["cmd"][-1]).decode("utf-16-le")
        self.assertNotIn("evil", script)
        self.assertIn("ShowBalloonTip", script)

    def test_error_from_powershell_means_not_delivered(self):
        import winsched

        class P:
            stdout = mock.Mock(readline=lambda: b"error: nope\n")
            def kill(self): pass
            def wait(self): return 1

        with mock.patch("winsched.subprocess.Popen", lambda cmd, **kw: P()):
            self.assertFalse(winsched.balloon("t", "b"))


if __name__ == "__main__":
    unittest.main()

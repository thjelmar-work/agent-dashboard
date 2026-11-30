"""Alert rules: once per incident, after two samples, no repeats, retries don't clear, restarts don't repeat."""
import pathlib
import tempfile
import unittest

import agents
import notify


class NotifyTests(unittest.TestCase):
    def setUp(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self._saved = (notify.STATE_PATH, notify.ALERTS_PATH, notify.settings, notify.send)
        notify.STATE_PATH, notify.ALERTS_PATH = tmp / "s.json", tmp / "a.json"
        notify.settings = lambda: dict(notify.DEFAULTS)
        self.sent = []
        notify.send = lambda title, body, sound=True: (self.sent.append(title) or True)
        self.n = notify.Notifier()

    def tearDown(self):
        notify.STATE_PATH, notify.ALERTS_PATH, notify.settings, notify.send = self._saved

    @staticmethod
    def agent(status, sched="Every 15 min"):
        return [dict(id="x", name="Digest", status=status, reason="boom", schedule=sched)]

    def test_waits_for_two_samples(self):
        self.n.process(self.agent("ok"))
        self.n.process(self.agent("failed"))
        self.assertEqual(self.sent, [])
        self.n.process(self.agent("failed"))
        self.assertEqual(self.sent, ["Digest failed"])

    def test_no_repeat_while_still_failed(self):
        for _ in range(5):
            self.n.process(self.agent("failed"))
        self.assertEqual(len(self.sent), 1)

    def test_retry_in_progress_does_not_clear_the_incident(self):
        self.n.process(self.agent("failed")); self.n.process(self.agent("failed"))
        self.n.process(self.agent("running"))
        self.n.process(self.agent("failed")); self.n.process(self.agent("failed"))
        self.assertEqual(len(self.sent), 1)

    def test_new_incident_after_a_healthy_result(self):
        self.n.process(self.agent("failed")); self.n.process(self.agent("failed"))
        self.n.process(self.agent("ok"))
        self.n.process(self.agent("failed")); self.n.process(self.agent("failed"))
        self.assertEqual(len(self.sent), 2)

    def test_restart_does_not_repeat_an_alert(self):
        self.n.process(self.agent("failed")); self.n.process(self.agent("failed"))
        again = notify.Notifier()
        again.process(self.agent("failed")); again.process(self.agent("failed"))
        self.assertEqual(len(self.sent), 1)

    def test_late_is_off_by_default_and_mute_is_respected(self):
        self.n.process(self.agent("late")); self.n.process(self.agent("late"))
        self.assertEqual(self.sent, [])
        notify.settings = lambda: {**notify.DEFAULTS, "failed": True, "muted": ["x"]}
        self.n.process(self.agent("ok")); self.n.process(self.agent("failed")); self.n.process(self.agent("failed"))
        self.assertEqual(self.sent, [])

    def test_always_on_agent_coming_back_counts_as_recovered(self):
        notify.settings = lambda: {**notify.DEFAULTS, "recovered": True}
        self.n.process(self.agent("failed", "Always on")); self.n.process(self.agent("failed", "Always on"))
        self.n.process(self.agent("running", "Always on"))
        self.assertEqual(self.sent, ["Digest failed", "Digest recovered"])

    def test_send_cleans_control_characters(self):
        self.assertNotIn("\n", notify._clean("a\nb\x00c", 50))


if __name__ == "__main__":
    unittest.main()

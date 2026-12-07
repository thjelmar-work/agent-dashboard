"""The Quiet days setting: validation, saving to config.json, and reading it back."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agents


class QuietSettings(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = self.dir / "config.json"
        for p in (mock.patch.object(agents, "STATE_DIR", self.dir), mock.patch.object(agents, "CONFIG_PATH", self.cfg)):
            p.start()
            self.addCleanup(p.stop)

    def test_saves_cleaned_values_and_keeps_other_settings(self):
        self.cfg.write_text(json.dumps({"names": {"a": "b"}}))
        got = agents.set_quiet(["Sun", "sat", "SAT"], ["2026-12-28..2026-12-31", "2026-12-24", "2026-12-24", "2026-12-30..2026-12-30"])
        self.assertEqual(got, {"days": ["sat", "sun"], "dates": ["2026-12-24", "2026-12-28..2026-12-31", "2026-12-30"]})
        saved = json.loads(self.cfg.read_text())
        self.assertEqual(saved["names"], {"a": "b"})
        self.assertEqual(saved["quiet"], got)
        self.assertEqual(agents.get_quiet(), got)

    def test_saved_setting_drives_the_checker(self):
        agents.set_quiet(["sat"], ["2026-12-24"])
        import datetime as dt
        q = agents.quiet_checker(agents.load_config().get("quiet"))
        self.assertTrue(q(dt.date(2026, 12, 5)))
        self.assertTrue(q(dt.date(2026, 12, 24)))
        self.assertFalse(q(dt.date(2026, 12, 7)))

    def test_clearing_everything_removes_the_setting(self):
        agents.set_quiet(["sat"], [])
        agents.set_quiet([], [])
        self.assertNotIn("quiet", json.loads(self.cfg.read_text()))
        self.assertEqual(agents.get_quiet(), {"days": [], "dates": []})

    def test_bad_input_is_refused_and_nothing_is_written(self):
        for days, dates in ((["funday"], []), ([], ["tomorrow"]), ([], ["2026-12-31..2026-12-28"]), ([], ["2026-02-30"]),
                            ("sat", []), ([], ["2026-01-01"] * 201)):
            with self.assertRaises(ValueError, msg=(days, dates)):
                agents.set_quiet(days, dates)
        self.assertFalse(self.cfg.exists())

    def test_reads_a_hand_written_setting(self):
        self.cfg.write_text(json.dumps({"quiet": {"days": ["Saturday", "sun"], "dates": [" 2026-12-24 "]}}))
        self.assertEqual(agents.get_quiet(), {"days": ["sat", "sun"], "dates": ["2026-12-24"]})


if __name__ == "__main__":
    unittest.main()

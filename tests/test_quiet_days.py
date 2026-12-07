"""Quiet days (weekends, holidays) don't make agents late."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agents

MON_9 = dt.datetime(2026, 12, 7, 9, 0)  # a Monday
WEEKEND = {"days": ["sat", "sun"]}


class Checker(unittest.TestCase):
    def test_none_when_unset_or_empty(self):
        self.assertIsNone(agents.quiet_checker(None, {}))
        self.assertIsNone(agents.quiet_checker({"days": ["funday"]}))

    def test_days_and_date_ranges(self):
        q = agents.quiet_checker({"days": ["Sat", "sunday"], "dates": ["2026-12-24", "2026-12-28..2026-12-31"]})
        self.assertTrue(q(dt.date(2026, 12, 5)))    # Saturday
        self.assertTrue(q(dt.date(2026, 12, 6)))    # Sunday
        self.assertFalse(q(dt.date(2026, 12, 7)))   # Monday
        self.assertTrue(q(dt.date(2026, 12, 24)))
        self.assertTrue(q(dt.date(2026, 12, 30)))
        self.assertFalse(q(dt.date(2026, 12, 25)))

    def test_agent_setting_overrides_global(self):
        q = agents.quiet_checker({"days": ["mon"]}, WEEKEND)
        self.assertTrue(q(dt.date(2026, 12, 7)))
        self.assertFalse(q(dt.date(2026, 12, 5)))

    def test_quiet_secs_counts_only_quiet_days(self):
        q = agents.quiet_checker(WEEKEND)
        fri_17 = dt.datetime(2026, 12, 4, 17).timestamp()
        got = agents.quiet_secs(fri_17, MON_9.timestamp(), q)
        self.assertEqual(got, 48 * 3600)
        self.assertEqual(agents.quiet_secs(fri_17, MON_9.timestamp(), None), 0)

    def test_prev_active_fire_skips_quiet_days(self):
        m = agents.cron_matcher("0 8 * * *")  # every day 08:00
        sun = dt.datetime(2026, 12, 6, 12)
        self.assertEqual(agents.prev_active_fire(m, sun, agents.quiet_checker(WEEKEND)), dt.datetime(2026, 12, 4, 8))
        self.assertEqual(agents.prev_active_fire(m, sun, None), dt.datetime(2026, 12, 6, 8))


class Tasks(unittest.TestCase):
    def run_tasks(self, now, last, cfg):
        rec = {"scheduledTasks": [{"id": "daily", "cronExpression": "0 8 * * *", "enabled": True,
                                   "lastRunAt": last.astimezone(dt.timezone.utc).isoformat()}]}
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "tasks.json"
            p.write_text(json.dumps(rec))

            class FakeNow(dt.datetime):
                @classmethod
                def now(cls, tz=None):
                    return now
            with mock.patch.object(agents, "_tasks_json_paths", lambda: [str(p)]), \
                    mock.patch.object(agents, "wake_time", lambda: 0.0), \
                    mock.patch.object(agents.dt, "datetime", FakeNow):
                return agents.discover_tasks(cfg)[0]

    def test_weekend_makes_task_late_without_quiet_days(self):
        fri = dt.datetime(2026, 12, 4, 8, 1)
        self.assertEqual(self.run_tasks(dt.datetime(2026, 12, 6, 12), fri, {})["status"], "late")

    def test_quiet_weekend_task_is_fine(self):
        fri = dt.datetime(2026, 12, 4, 8, 1)
        self.assertEqual(self.run_tasks(dt.datetime(2026, 12, 6, 12), fri, {"quiet": WEEKEND})["status"], "ok")

    def test_still_late_if_a_weekday_run_was_missed(self):
        thu = dt.datetime(2026, 12, 3, 8, 1)
        self.assertEqual(self.run_tasks(dt.datetime(2026, 12, 6, 12), thu, {"quiet": WEEKEND})["status"], "late")


if __name__ == "__main__":
    unittest.main()

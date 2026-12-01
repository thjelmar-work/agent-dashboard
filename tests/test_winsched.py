"""Tests for the Windows Task Scheduler parsing and status logic. They feed fixture JSON (the shape
PowerShell returns) into pure functions, so they run on any OS."""
import datetime as dt
import unittest

import winsched as w

NOW = dt.datetime(2026, 12, 2, 10, 0, 0)  # a Wednesday


def ago(**kw) -> str:
    return (NOW - dt.timedelta(**kw)).isoformat()


def task(name="T", state="Ready", last=None, result=0, triggers=None, exe="C:\\Python312\\pythonw.exe",
         args="C:\\Users\\me\\job.py", path="\\", nxt=None):
    return {"path": path, "name": name, "state": state, "last": last, "next": nxt, "result": result,
            "actions": [{"exe": exe, "args": args, "wd": ""}], "triggers": triggers or []}


DAILY = {"type": "MSFT_TaskDailyTrigger", "enabled": True, "rep": None, "days": 1, "weeks": None, "dow": 0,
         "start": "2026-01-01T09:00:00"}
WEEKDAYS = {"type": "MSFT_TaskWeeklyTrigger", "enabled": True, "rep": None, "days": None, "weeks": 1,
            "dow": 2 + 4 + 8 + 16 + 32, "start": "2026-01-01T09:00:00"}  # Mon-Fri
EVERY15 = {"type": "MSFT_TaskTimeTrigger", "enabled": True, "rep": "PT15M", "days": None, "weeks": None,
           "dow": 0, "start": "2026-01-01T00:00:00"}
LOGON = {"type": "MSFT_TaskLogonTrigger", "enabled": True, "rep": None, "days": None, "weeks": None, "dow": 0,
         "start": ""}


def agent(t, wake=0.0, procs=None, ov=None, hb=None):
    return w.build_agent(t, ov or {}, NOW, wake, procs or [], hb)


class Parsing(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(w.parse_duration("PT15M"), 900)
        self.assertEqual(w.parse_duration("PT1H"), 3600)
        self.assertEqual(w.parse_duration("P1D"), 86400)
        self.assertEqual(w.parse_duration("P1DT12H"), 129600)
        self.assertEqual(w.parse_duration("PT30S"), 30)
        self.assertIsNone(w.parse_duration(""))
        self.assertIsNone(w.parse_duration("nonsense"))

    def test_timestamp_forms(self):
        self.assertEqual(w.parse_ts("2026-12-02T09:30:00"), dt.datetime(2026, 12, 2, 9, 30))
        self.assertEqual(w.parse_ts("2026-12-02T09:30:00.1234567"), dt.datetime(2026, 12, 2, 9, 30, 0, 123456))
        aware = dt.datetime(2026, 12, 2, 14, 30, tzinfo=dt.timezone.utc)
        self.assertEqual(w.parse_ts("2026-12-02T14:30:00.0000000+00:00"), aware.astimezone().replace(tzinfo=None))
        self.assertEqual(w.parse_ts("2026-12-02T14:30:00Z"), aware.astimezone().replace(tzinfo=None))
        self.assertIsNone(w.parse_ts("1999-11-30T00:00:00"))   # "never ran"
        self.assertIsNone(w.parse_ts(None))
        self.assertIsNone(w.parse_ts("/Date(1700000000000)/"))

    def test_weekly_gap(self):
        self.assertEqual(w.weekly_gap_days(2 + 4 + 8 + 16 + 32), 3)   # Fri to Mon
        self.assertEqual(w.weekly_gap_days(1 + 64), 6)
        self.assertEqual(w.weekly_gap_days(2), 7)
        self.assertEqual(w.weekly_gap_days(2, 2), 14)
        self.assertEqual(w.weekly_gap_days(127), 1)

    def test_results(self):
        self.assertFalse(w.is_failure(0))
        for ok in (267009, 267011, 267014):
            self.assertFalse(w.is_failure(ok), ok)
        self.assertTrue(w.is_failure(1))
        self.assertTrue(w.is_failure(2147942402))
        self.assertEqual(w.result_text(1), "0x1 (script exited with code 1)")
        self.assertEqual(w.result_text(2147942402), "0x80070002 (file not found)")
        self.assertEqual(w.result_text(2147750687), "0x8004131F (an instance is already running)")
        self.assertEqual(w.result_text(-2147024894), "0x80070002 (file not found)")  # signed form


class Schedules(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(w.describe_triggers([DAILY])["schedule"], "Daily at 09:00")
        self.assertEqual(w.describe_triggers([WEEKDAYS])["schedule"], "Weekdays at 09:00")
        self.assertEqual(w.describe_triggers([EVERY15])["schedule"], "Every 15 minutes")
        self.assertEqual(w.describe_triggers([LOGON])["schedule"], "At sign-in")
        self.assertEqual(w.describe_triggers([])["schedule"], "On demand")

    def test_gaps(self):
        self.assertEqual(w.describe_triggers([DAILY])["gap_secs"], 86400)
        self.assertEqual(w.describe_triggers([WEEKDAYS])["gap_secs"], 3 * 86400)
        self.assertEqual(w.describe_triggers([EVERY15])["gap_secs"], 1800)   # twice the interval
        self.assertIsNone(w.describe_triggers([LOGON])["gap_secs"])
        self.assertEqual(w.describe_triggers([dict(WEEKDAYS, dow=2, weeks=2)])["gap_secs"], 14 * 86400)
        self.assertEqual(w.describe_triggers([dict(DAILY, days=3)])["gap_secs"], 3 * 86400)

    def test_daily_with_repetition_uses_interval(self):
        info = w.describe_triggers([dict(DAILY, rep="PT1H")])
        self.assertEqual(info["gap_secs"], 7200)
        self.assertEqual(info["repeat_secs"], 3600)

    def test_disabled_trigger_ignored(self):
        self.assertIsNone(w.describe_triggers([dict(EVERY15, enabled=False)])["gap_secs"])

    def test_logon_plus_repetition(self):
        self.assertEqual(w.describe_triggers([LOGON, EVERY15])["schedule"], "At sign-in + Every 15 minutes")


class Status(unittest.TestCase):
    def test_daily_ok_and_late(self):
        self.assertEqual(agent(task(triggers=[DAILY], last=ago(hours=24, minutes=10)))["status"], "ok")
        late = agent(task(triggers=[DAILY], last=ago(hours=49)))
        self.assertEqual(late["status"], "late")
        self.assertIn("No run for", late["reason"])

    def test_weekdays_only_not_late_over_weekend(self):
        sunday = dt.datetime(2026, 11, 29, 20, 0)  # last ran Friday 09:00: 2 d 11 h < 3 d + 20 min
        t = task(triggers=[WEEKDAYS], last=dt.datetime(2026, 11, 27, 9, 0).isoformat())
        self.assertEqual(w.build_agent(t, {}, sunday, 0.0, [])["status"], "ok")
        self.assertEqual(w.build_agent(t, {}, NOW, 0.0, [])["status"], "late")  # same last run, on Wednesday

    def test_repeating_every_15_minutes(self):
        self.assertEqual(agent(task(triggers=[EVERY15], last=ago(minutes=10)))["status"], "ok")
        self.assertEqual(agent(task(triggers=[EVERY15], last=ago(minutes=49)))["status"], "ok")   # 30 + 20 min grace
        self.assertEqual(agent(task(triggers=[EVERY15], last=ago(minutes=51)))["status"], "late")

    def test_sleep_does_not_count(self):
        t = task(triggers=[EVERY15], last=ago(hours=3))
        wake = (NOW - dt.timedelta(minutes=5)).timestamp()
        self.assertEqual(agent(t, wake=wake)["status"], "ok")
        self.assertEqual(agent(t)["status"], "late")

    def test_logon_never_late(self):
        a = agent(task(triggers=[LOGON], last=ago(days=200)))
        self.assertEqual(a["status"], "ok")
        self.assertIn("lateness isn't checked", a["reason"])

    def test_disabled_is_off(self):
        a = agent(task(state="Disabled", triggers=[EVERY15], last=ago(days=3), result=1))
        self.assertEqual(a["status"], "off")
        self.assertIsNone(a["next_run"])

    def test_queued_and_ready_are_idle(self):
        self.assertEqual(agent(task(state="Queued", triggers=[LOGON]))["status"], "ok")
        self.assertEqual(agent(task(state="Ready", triggers=[LOGON]))["status"], "ok")

    def test_running_with_process(self):
        proc = {"pid": 4242, "name": "pythonw.exe", "cmd": '"C:\\Python312\\pythonw.exe" C:\\Users\\me\\job.py',
                "start": ago(minutes=5), "cpu": 1.5, "ws": 50 * 1048576}
        other = {"pid": 7, "name": "pythonw.exe", "cmd": "pythonw.exe C:\\Users\\me\\other.py", "start": ago(minutes=9)}
        a = agent(task(state="Running", triggers=[EVERY15], last=ago(minutes=5), result=267009), procs=[other, proc])
        self.assertEqual(a["status"], "running")
        self.assertEqual(a["pid"], 4242)
        self.assertEqual(a["running_secs"], 300)

    def test_stuck(self):
        proc = {"pid": 9, "name": "python.exe", "cmd": "python C:\\Users\\me\\job.py", "start": ago(hours=3)}
        t = task(state="Running", triggers=[EVERY15], last=ago(hours=3), result=267009)
        self.assertEqual(agent(t, procs=[proc])["status"], "stuck")
        self.assertEqual(agent(t, procs=[proc], ov={"max_run_secs": 6 * 3600})["status"], "running")

    # --- keep-alive daemons (sign-in trigger, no execution time limit) ---
    EVERY5 = dict(EVERY15, rep="PT5M")

    def _daemon(self, hours=5, limit="PT0S", triggers=None, **kw):
        t = task(state="Running", triggers=triggers or [LOGON, self.EVERY5], last=ago(hours=hours), result=267009, **kw)
        t["limit"] = limit
        proc = {"pid": 9, "name": "python.exe", "cmd": "python C:\\Users\\me\\job.py", "start": ago(hours=hours)}
        return t, [proc]

    def test_keep_alive_running_5h_is_running(self):
        t, procs = self._daemon()
        a = agent(t, procs=procs)
        self.assertEqual(a["status"], "running")
        self.assertTrue(a["keep_alive"])
        t["limit"] = ""   # empty also means no limit
        self.assertEqual(agent(t, procs=procs)["status"], "running")

    def test_ordinary_task_over_limit_still_stuck(self):
        t, procs = self._daemon(limit="PT72H")           # has a real time limit: not keep-alive
        self.assertEqual(agent(t, procs=procs)["status"], "stuck")
        t, procs = self._daemon(triggers=[self.EVERY5])  # no limit but no sign-in trigger
        self.assertEqual(agent(t, procs=procs)["status"], "stuck")
        t, procs = self._daemon()
        del t["limit"]                                   # limit unknown: keep the old behaviour
        self.assertEqual(agent(t, procs=procs)["status"], "stuck")

    def test_keep_alive_override(self):
        t, procs = self._daemon(limit="PT72H")
        self.assertEqual(agent(t, procs=procs, ov={"keep_alive": True})["status"], "running")
        t, procs = self._daemon()
        self.assertEqual(agent(t, procs=procs, ov={"keep_alive": False})["status"], "stuck")

    def test_keep_alive_late_when_heartbeat_quiet(self):
        t, procs = self._daemon()
        fresh = [(NOW - dt.timedelta(minutes=20)).timestamp()]
        quiet = [(NOW - dt.timedelta(hours=4)).timestamp()]
        ov = {"late_after_secs": 3 * 3600}
        self.assertEqual(agent(t, procs=procs, ov=ov, hb=fresh)["status"], "running")
        a = agent(t, procs=procs, ov=ov, hb=quiet)
        self.assertEqual(a["status"], "late")
        self.assertIn("heartbeat", a["reason"])
        self.assertEqual(agent(t, procs=procs, ov=ov)["status"], "running")   # no heartbeat files: nothing to check

    def test_failed_with_code_1(self):
        a = agent(task(triggers=[DAILY], last=ago(hours=2), result=1))
        self.assertEqual(a["status"], "failed")
        self.assertIn("0x1 (script exited with code 1)", a["reason"])
        self.assertEqual(a["last_exit"], 1)

    def test_not_failures(self):
        for code in (0, 267011, 267014):
            self.assertEqual(agent(task(triggers=[DAILY], last=ago(hours=2), result=code))["status"], "ok", code)

    def test_exit_code_marked_ok(self):
        t = task(triggers=[DAILY], last=ago(hours=2), result=1)
        self.assertEqual(agent(t)["status"], "failed")
        a = agent(t, ov={"ok_exit_codes": [1]})
        self.assertEqual(a["status"], "ok")
        self.assertIn("marked as OK", a["reason"])
        self.assertEqual(agent(task(triggers=[DAILY], last=ago(hours=2), result=2), ov={"ok_exit_codes": [1]})["status"], "failed")
        self.assertEqual(agent(t, ov={"ok_exit_codes": ["1"]})["status"], "ok")   # numbers saved as text still work
        self.assertEqual(a["ok_exit_codes"], [1])

    def test_never_run(self):
        a = agent(task(triggers=[DAILY], last="1999-11-30T00:00:00", result=267011))
        self.assertEqual(a["status"], "ok")
        self.assertEqual(a["reason"], "Hasn't run yet.")
        self.assertIsNone(a["last_activity"])

    def test_heartbeat_overrides_last_run(self):
        t = task(triggers=[EVERY15], last=ago(hours=5))
        self.assertEqual(agent(t, hb=[(NOW - dt.timedelta(minutes=3)).timestamp()])["status"], "ok")
        self.assertEqual(agent(t, hb=[(NOW - dt.timedelta(hours=5)).timestamp()])["status"], "late")

    def test_late_after_override(self):
        t = task(triggers=[EVERY15], last=ago(hours=1))
        self.assertEqual(agent(t, ov={"late_after_secs": 4 * 3600})["status"], "ok")

    def test_label_is_full_path(self):
        a = agent(task(name="Job", path="\\Team\\", triggers=[DAILY]))
        self.assertEqual(a["label"], "\\Team\\Job")
        self.assertEqual(a["id"], "launchd:\\Team\\Job")
        self.assertNotEqual(a["id"], agent(task(name="Job", path="\\", triggers=[DAILY]))["id"])


class Filtering(unittest.TestCase):
    PROF = "c:\\users\\me"

    def test_defaults(self):
        self.assertTrue(w.want_task(task(), {}, profile=self.PROF))
        for exe in ("py.exe", "node.exe", "claude.exe", "pwsh.exe", "powershell.exe", "cmd.exe", "wscript.exe", "cscript.exe"):
            self.assertTrue(w.want_task(task(exe="C:\\x\\" + exe, args=""), {}, profile=self.PROF), exe)
        self.assertTrue(w.want_task(task(exe="C:\\Users\\me\\Tool\\tool.exe", args=""), {}, profile=self.PROF))
        self.assertFalse(w.want_task(task(exe="C:\\Program Files\\Thing\\thing.exe", args=""), {}, profile=self.PROF))

    def test_microsoft_and_vendors_skipped(self):
        self.assertFalse(w.want_task(task(path="\\Microsoft\\Windows\\X\\"), {}))
        for n in ("OneDrive Standalone Update", "GoogleUpdateTaskMachine", "MicrosoftEdgeUpdateTask", "Adobe Acrobat Update Task",
                  "Dropbox Update", "Zoom Update", "Teams Machine-Wide", "Slack Auto Update", "Steam Client", "NVIDIA Telemetry",
                  "Intel Driver", "Dell SupportAssist", "HP Support", "Lenovo Vantage", "Java Update Scheduler"):
            self.assertFalse(w.want_task(task(name=n), {}), n)
        self.assertTrue(w.want_task(task(name="MailAgent-me"), {}))
        self.assertTrue(w.want_task(task(name="Chipset job"), {}))  # "hp" inside a word is not HP

    def test_config_lists(self):
        t = task(name="OneDrive Custom", exe="C:\\Program Files\\x.exe", args="")
        self.assertTrue(w.want_task(t, {"include": ["onedrive custom"]}))
        self.assertFalse(w.want_task(task(name="MailAgent"), {"exclude": ["mailagent"]}))
        self.assertFalse(w.want_task(task(name="MailAgent"), {"windows": {"exclude": ["mailagent"]}}))

    def test_self_excluded(self):
        self.assertFalse(w.want_task(task(name="AgentDashboard"), {}))
        self.assertFalse(w.want_task(task(name="X", exe="C:\\Apps\\AgentDashboard.exe", args="--background"), {}))


class Processes(unittest.TestCase):
    def test_script_path(self):
        self.assertEqual(w.script_path({"exe": "pythonw.exe", "args": '"C:\\My Dir\\run.py" --x'}), "C:\\My Dir\\run.py")
        self.assertEqual(w.script_path({"exe": "powershell.exe", "args": "-NoProfile -File C:\\a\\b.ps1"}), "C:\\a\\b.ps1")
        self.assertEqual(w.script_path({"exe": "C:\\Tools\\agent.exe", "args": ""}), "C:\\Tools\\agent.exe")
        self.assertIsNone(w.script_path({"exe": "pythonw.exe", "args": "-m http.server"}))

    def test_find_pid_picks_oldest_match(self):
        t = task(args='"C:\\Users\\me\\My Jobs\\job.py"')
        procs = [{"pid": 2, "cmd": 'pythonw "c:/users/me/my jobs/job.py"', "start": "2026-12-02T09:59:00"},
                 {"pid": 1, "cmd": 'pythonw "C:\\Users\\me\\My Jobs\\job.py"', "start": "2026-12-02T09:55:00"},
                 {"pid": 3, "cmd": "pythonw other.py", "start": "2026-12-02T09:00:00"}]
        self.assertEqual(w.find_pid(t, procs)["pid"], 1)
        self.assertIsNone(w.find_pid(t, [procs[2]]))

    def test_powershell_encoding(self):
        import base64
        self.assertEqual(base64.b64decode(w._encode("Write-Output 'hi'")).decode("utf-16-le"), "Write-Output 'hi'")

    def test_single_task_json_becomes_list(self):
        self.assertEqual(w._as_list({"a": 1}), [{"a": 1}])
        self.assertEqual(w._as_list(None), [])
        self.assertEqual(w._as_list([1, 2]), [1, 2])


if __name__ == "__main__":
    unittest.main()

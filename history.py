"""Record agent history and answer analytics questions about it.

A background thread samples every agent every SAMPLE_SECS and stores the result
in ~/.agent-dashboard/history.db (SQLite). Runs shorter than the sample interval
can't be timed, so they're counted from launchd's own run counter (macOS) or are
missed (Windows), and shown without a duration. History starts when the dashboard first runs.
"""
from __future__ import annotations

import sqlite3
import statistics
import threading
import time

import agents
import notify

SAMPLE_SECS = 30
GAP_SECS = 3 * SAMPLE_SECS      # a longer silence means the dashboard was down
RETAIN_DAYS = 30
DB_PATH = agents.STATE_DIR / "history.db"
_lock = threading.Lock()
_db: sqlite3.Connection | None = None


def db() -> sqlite3.Connection:
    global _db
    if _db is None:
        agents.STATE_DIR.mkdir(parents=True, exist_ok=True)
        _db = sqlite3.connect(DB_PATH, check_same_thread=False)
        _db.execute("PRAGMA journal_mode=WAL")
        _db.executescript("""
        CREATE TABLE IF NOT EXISTS samples(ts INTEGER, agent TEXT, status TEXT, pid INTEGER,
            cpu REAL, rss_mb REAL, runs INTEGER, last_exit INTEGER);
        CREATE INDEX IF NOT EXISTS ix_samples ON samples(agent, ts);
        CREATE TABLE IF NOT EXISTS events(ts INTEGER, agent TEXT, kind TEXT, detail TEXT, duration REAL);
        CREATE INDEX IF NOT EXISTS ix_events ON events(agent, ts);
        """)
    return _db


def log_event(agent: str, kind: str, detail: str = "", duration: float | None = None, ts: float | None = None):
    with _lock:
        db().execute("INSERT INTO events VALUES(?,?,?,?,?)",
                     (int(ts or time.time()), agent, kind, detail, duration))
        db().commit()


_cpu_prev: dict[int, tuple[float, float]] = {}  # pid -> (cumulative cpu seconds, wall time)


def _proc_stats(pid: int | None) -> tuple[float | None, float | None]:
    """CPU percent (of one core, as `ps` reports it) and resident MB for a pid."""
    if not pid:
        return None, None
    if agents.IS_WIN:
        # Windows reports cumulative CPU seconds. Percent is the change since the last
        # sample over wall time, divided by the core count (so 100 means every core busy).
        import winsched
        cpu_secs, rss = winsched.proc_stats(pid)
        if cpu_secs is None:
            return None, rss
        now = time.time()
        before = _cpu_prev.get(pid)
        _cpu_prev[pid] = (cpu_secs, now)
        if not before or now <= before[1]:
            return None, rss
        pct = 100 * (cpu_secs - before[0]) / (now - before[1]) / winsched.core_count()
        return round(max(pct, 0.0), 1), rss
    code, out = agents.run(["ps", "-o", "%cpu=,rss=", "-p", str(pid)])
    try:
        cpu, rss = out.split()
        return float(cpu), float(rss) / 1024
    except ValueError:
        return None, None


class Sampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.prev: dict[str, dict] = {}
        self.latest: list[dict] = []
        self.latest_ts = 0.0
        self._last_prune = 0.0

    def run(self):
        while True:
            try:
                self.sample()
            except Exception as e:  # keep sampling no matter what
                print("sampler error:", e, flush=True)
            time.sleep(SAMPLE_SECS)

    def sample(self):
        now = time.time()
        items = agents.discover_all()
        self.latest, self.latest_ts = items, now
        try:
            NOTIFIER.process(items)
        except Exception as e:  # alerts must never stop sampling
            print("notifier error:", e, flush=True)
        with _lock:
            c = db()
            for a in items:
                aid = a["id"]
                p = self.prev.get(aid, {})
                cpu, rss = _proc_stats(a.get("pid"))
                c.execute("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?)",
                          (int(now), aid, a["status"], a.get("pid"), cpu, rss, a.get("runs"), a.get("last_exit")))
                self._events(c, a, p, now)
                self.prev[aid] = {"status": a["status"], "pid": a.get("pid"), "runs": a.get("runs"),
                                  "start": p.get("start") if a.get("pid") and p.get("pid") == a.get("pid") else
                                  (now - (a.get("running_secs") or 0) if a.get("pid") else None),
                                  "activity": a.get("last_activity") if (a["kind"] == "task" or (agents.IS_WIN and a["kind"] == "launchd")) else None,
                                  "seen": p.get("seen", True) and True}
            if now - self._last_prune > 3600:
                cut = int(now - RETAIN_DAYS * 86400)
                c.execute("DELETE FROM samples WHERE ts<?", (cut,))
                c.execute("DELETE FROM events WHERE ts<?", (cut,))
                self._last_prune = now
            c.commit()

    def _events(self, c, a, p, now):
        aid = a["id"]
        if not p:  # first sighting since the dashboard started
            return
        if p["status"] != a["status"]:
            c.execute("INSERT INTO events VALUES(?,?,?,?,?)",
                      (int(now), aid, "status", f"{p['status']} → {a['status']}: {a['reason']}", None))
        pid, ppid = a.get("pid"), p.get("pid")
        if ppid and ppid != pid:  # a timed run just ended
            dur = now - (p.get("start") or now)
            c.execute("INSERT INTO events VALUES(?,?,?,?,?)",
                      (int(now), aid, "run", f"exit {a.get('last_exit')}", dur))
        elif not ppid and pid:
            c.execute("INSERT INTO events VALUES(?,?,?,?,?)", (int(now), aid, "run_start", f"pid {pid}", None))
        # Runs too short to catch: launchd counted more runs than we saw start.
        if a.get("runs") is not None and p.get("runs") is not None and not pid and not ppid:
            for _ in range(max(0, a["runs"] - p["runs"])):
                c.execute("INSERT INTO events VALUES(?,?,?,?,?)",
                          (int(now), aid, "run", f"exit {a.get('last_exit')} (under {SAMPLE_SECS}s)", None))
        if a["kind"] == "task" and a.get("last_activity") and a["last_activity"] != p.get("activity"):
            c.execute("INSERT INTO events VALUES(?,?,?,?,?)", (int(now), aid, "run", "task ran", None))
        elif agents.IS_WIN and a["kind"] == "launchd" and a.get("last_activity") and not pid and not ppid                 and a["last_activity"] != p.get("activity"):
            # Task Scheduler gives no run counter, so a changed last-run time marks a run too short to catch.
            c.execute("INSERT INTO events VALUES(?,?,?,?,?)",
                      (int(now), aid, "run", f"exit {a.get('last_exit')} (under {SAMPLE_SECS}s)", None))


NOTIFIER = notify.Notifier()
SAMPLER = Sampler()


# ---------------------------------------------------------------- analytics

def _segments(rows: list[tuple], start: float, end: float) -> list[dict]:
    """Collapse samples into status segments; long silences become 'unknown'."""
    segs: list[dict] = []
    for i, (ts, status) in enumerate(rows):
        nxt = rows[i + 1][0] if i + 1 < len(rows) else end
        seg_end = min(nxt, ts + GAP_SECS) if nxt - ts > GAP_SECS else nxt
        if segs and segs[-1]["status"] == status and segs[-1]["end"] >= ts - 1:
            segs[-1]["end"] = seg_end
        else:
            segs.append({"status": status, "start": ts, "end": seg_end})
        if nxt - ts > GAP_SECS:
            segs.append({"status": "unknown", "start": seg_end, "end": nxt})
    if segs and segs[0]["start"] > start + GAP_SECS:
        segs.insert(0, {"status": "unknown", "start": start, "end": segs[0]["start"]})
    return segs


def _downsample(points: list[tuple], n: int = 180) -> list[tuple]:
    if len(points) <= n:
        return points
    step = len(points) / n
    return [points[int(i * step)] for i in range(n)]


def analytics(agent_id: str, range_secs: int) -> dict:
    now = time.time()
    start = now - range_secs
    with _lock:
        c = db()
        rows = c.execute("SELECT ts,status,cpu,rss_mb FROM samples WHERE agent=? AND ts>=? ORDER BY ts",
                         (agent_id, int(start))).fetchall()
        evs = c.execute("SELECT ts,kind,detail,duration FROM events WHERE agent=? AND ts>=? ORDER BY ts",
                        (agent_id, int(start))).fetchall()
        first = c.execute("SELECT MIN(ts) FROM samples WHERE agent=?", (agent_id,)).fetchone()[0]
    segs = _segments([(r[0], r[1]) for r in rows], start, now) if rows else []
    totals: dict[str, float] = {}
    for s in segs:
        totals[s["status"]] = totals.get(s["status"], 0) + (s["end"] - s["start"])
    known = sum(v for k, v in totals.items() if k not in ("unknown", "off"))
    healthy = totals.get("ok", 0) + totals.get("running", 0)
    runs = [e for e in evs if e[1] == "run"]
    timed = [e[3] for e in runs if e[3] is not None]
    starts = [e[0] for e in runs]
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    problems = {k: sum(1 for s in segs if s["status"] == k) for k in ("failed", "stuck", "late")}
    return {
        "range_secs": range_secs, "now": now, "start": start,
        "history_since": first,
        "segments": segs,
        "uptime_pct": round(100 * healthy / known, 1) if known else None,
        "status_secs": {k: round(v) for k, v in totals.items()},
        "problems": problems,
        "runs": {
            "count": len(runs), "timed": len(timed),
            "avg": statistics.fmean(timed) if timed else None,
            "max": max(timed) if timed else None,
            "p95": sorted(timed)[int(0.95 * (len(timed) - 1))] if timed else None,
            "median_gap": statistics.median(gaps) if gaps else None,
        },
        "run_series": [(e[0], e[3]) for e in runs if e[3] is not None][-120:],
        "cpu": _downsample([(r[0], r[2]) for r in rows if r[2] is not None]),
        "rss": _downsample([(r[0], r[3]) for r in rows if r[3] is not None]),
        "events": [{"ts": e[0], "kind": e[1], "detail": e[2], "duration": e[3]} for e in evs[-150:]][::-1],
    }


SEVERITY = {"failed": 5, "stuck": 5, "late": 4, "running": 3, "ok": 2, "off": 1}
CHAR = {"failed": "f", "stuck": "f", "late": "l", "running": "r", "ok": "g", "off": "u"}


def strips(hours: int = 24) -> dict[str, str]:
    """One character per hour per agent (oldest first): the worst status seen that hour. u = no data."""
    now = time.time()
    with _lock:
        rows = db().execute("SELECT agent, ts, status FROM samples WHERE ts>=?", (int(now - hours * 3600),)).fetchall()
    best: dict[str, list] = {}
    for agent, ts, status in rows:
        b = min(hours - 1, int((now - ts) // 3600))
        slot = best.setdefault(agent, [0] * hours)
        slot[hours - 1 - b] = max(slot[hours - 1 - b], SEVERITY.get(status, 0))
    inv = {v: k for k, v in sorted(SEVERITY.items(), key=lambda kv: kv[1])}
    return {a: "".join(CHAR.get(inv.get(v, ""), "u") if v else "u" for v in slots) for a, slots in best.items()}


def timeline(range_secs: int) -> dict:
    now = time.time()
    start = now - range_secs
    out: dict[str, dict] = {}
    with _lock:
        c = db()
        first = c.execute("SELECT MIN(ts) FROM samples").fetchone()[0]
        ids = [r[0] for r in c.execute("SELECT DISTINCT agent FROM samples WHERE ts>=?", (int(start),))]
        for aid in ids:
            rows = c.execute("SELECT ts,status FROM samples WHERE agent=? AND ts>=? ORDER BY ts", (aid, int(start))).fetchall()
            evs = c.execute("SELECT ts,duration,detail FROM events WHERE agent=? AND ts>=? AND kind='run' ORDER BY ts",
                            (aid, int(start))).fetchall()
            out[aid] = {"segments": _segments(rows, start, now),
                        "runs": [{"end": e[0], "duration": e[1], "detail": e[2]} for e in evs]}
    return {"start": start, "now": now, "history_since": first, "agents": out}


def first_ts() -> float | None:
    with _lock:
        return db().execute("SELECT MIN(ts) FROM samples").fetchone()[0]

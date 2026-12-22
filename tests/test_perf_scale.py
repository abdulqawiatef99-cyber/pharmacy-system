"""scripts/perf/scale.py (#253): a synthetic pharmacy from an empty database, measured at each snapshot.

A tiny run: every snapshot's stock check is clean, everything is measured, the work folder is gone.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import speed_folder

ROOT = Path(__file__).resolve().parents[1]


class TestScale(unittest.TestCase):
    def tiny_run(self, tmp: Path) -> tuple[dict, str]:
        """One tiny scale run, checked for everything that does not depend on the machine's speed."""
        tmp.mkdir()
        work = tmp / "work"
        work.mkdir()
        out = tmp / "scale.txt"
        sql = tmp / "proposed.sql"       # a second pass on every snapshot with a proposed index
        sql.write_text("CREATE INDEX IF NOT EXISTS ix_test_alloc_line ON sale_allocations(sale_line_id);\n")
        r = subprocess.run([sys.executable, str(ROOT / "scripts/perf/scale.py"), "--profile", "", "--days", "2,3",
                            "--items", "60", "--customers", "4", "--suppliers", "2", "--per-day", "8-12",
                            "--transfer-share", "0.3", "--attachment-kb", "2", "--repeat", "1", "--end", "2026-01-15",
                            "--out-txt", str(out), "--work", str(work), "--turns", str(tmp / "turns"),
                            "--indexes-sql", str(sql)],
                           capture_output=True, text=True, timeout=600, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(list(work.iterdir()), [])
        self.assertEqual(list((tmp / "turns").iterdir()), [])
        data = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "finished")
        self.assertEqual([s["label"] for s in data["snapshots"]],
                         ["custom - 2 days", "custom - 2 days + indexes", "custom - 3 days", "custom - 3 days + indexes"])
        for s in data["snapshots"]:
            self.assertNotIn("error", s)
            self.assertTrue(s["stock_check"]["ok"], s["stock_check"])
            self.assertGreater(s["stock_check"]["movements"], 60)
            if not s["label"].endswith("indexes"):
                self.assertEqual(s["backup"]["verify_problems"], [])
            self.assertIn("complete sale", s["cashier"])
            for name in ("unsold items (all years)", "order suggestions", "stock check (run now)",
                         "transfers (month)", "expenses (all years)"):
                self.assertEqual(s["requests"][name]["status"], 200, name)
        self.assertIn("stock check: all balances match", out.read_text(encoding="utf-8"))
        return data, out.read_text(encoding="utf-8")

    def test_tiny_run_measures_every_snapshot(self):
        with speed_folder.folder() as tmp:
            data, _ = speed_folder.within_limits(self, Path(tmp), lambda n: self.tiny_run(Path(tmp) / f"run{n}"))
            self.assertEqual([l.split(": ")[1] for l in data["summary"]], ["ALL PASS"] * 4)


class TestTheSpeedGate(unittest.TestCase):
    """The decision of the two speed tests, without running anything: one step over its limit is a failure, unless the disk itself was
    seen holding a write during that very run, and then the second run must pass."""

    def runs(self, *runs):
        """Each run: (its verdicts, the ms the disk held a small write meanwhile). How many of them were taken, and how it ended."""
        watching, taken = [], []

        class Disk:
            def __init__(self, where):
                self.longest = 0

            def __enter__(self):
                watching.append(self)
                return self

            def __exit__(self, *_):
                watching.remove(self)

        def run(n):
            verdicts, held = runs[n - 1]
            taken.append(n)
            for disk in watching:           # what the disk did is known only to one who was watching while the program worked
                disk.longest = held
            return {"summary": [f"size {i}: {v}" for i, v in enumerate(verdicts)]}, "text"

        with mock.patch.object(speed_folder, "Disk", Disk), mock.patch("sys.stderr", io.StringIO()):
            try:
                speed_folder.within_limits(self, Path("nowhere"), run)
            except AssertionError as e:
                return len(taken), str(e)
        return len(taken), "passed"

    def test_only_a_run_in_which_the_disk_held_a_write_is_taken_once_more(self):
        good, slow, bad = ["ALL PASS", "ALL PASS"], ["ALL PASS", "1 SLOW: complete sale 340 ms"], ["1 SLOW: add line 310 ms", "INCOMPLETE: backup HTTP 500"]
        for name, runs, taken, says in (("nothing slow", [(good, 500)], 1, "passed"),
                                        ("the disk held a write", [(slow, 250), (good, 3)], 2, "passed"),
                                        ("a calm disk", [(slow, 99), (good, 3)], 1, "complete sale 340 ms"),
                                        ("something failed", [(bad, 500), (good, 3)], 1, "backup HTTP 500"),
                                        ("slow again, the disk calm", [(slow, 250), (slow, 4), (good, 3)], 2, "complete sale 340 ms"),
                                        ("slow again, the disk not", [(slow, 250), (slow, 250), (good, 3)], 2, "in each of 2 runs")):
            with self.subTest(name):
                n, end = self.runs(*runs)
                self.assertEqual(n, taken)
                self.assertIn(says, end)

    def test_the_longest_write_of_the_whole_run_is_kept(self):
        real, writes = os.fsync, []

        def fsync(f):
            writes.append(f)
            time.sleep(0.2 if len(writes) == 2 else 0)       # neither the first nor the last
            real(f)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("os.fsync", side_effect=fsync), speed_folder.Disk(Path(tmp)) as disk:
                until = time.monotonic() + 10
                while len(writes) < 4 and time.monotonic() < until:
                    time.sleep(0.01)
            self.assertGreaterEqual(len(writes), 4)
            self.assertGreaterEqual(disk.longest, 200)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_they_work_in_memory_where_there_is_room(self):
        with tempfile.TemporaryDirectory() as memory:
            for free, inside in ((2_000_000_000, True), (500_000_000, False)):
                with self.subTest(free=free), mock.patch.object(speed_folder, "MEMORY", Path(memory)), \
                        mock.patch("shutil.disk_usage", return_value=mock.Mock(free=free)), speed_folder.folder() as work:
                    self.assertEqual(Path(work).parent == Path(memory), inside)
            with mock.patch.object(speed_folder, "MEMORY", Path(memory) / "none"), speed_folder.folder() as work:
                self.assertTrue(Path(work).is_dir())
        if sys.platform == "linux" and os.environ.get("CI"):       # GitHub's machines have it, with 7.7 GB free
            with speed_folder.folder() as work:
                self.assertEqual(Path(work).parent, Path("/dev/shm"))


TURNS_WORKER = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
import scale
real_sleep = time.sleep
scale.time.sleep = lambda s: real_sleep(0.0005)          # the waits of Turns, shortened
folder, rounds = sys.argv[2], int(sys.argv[3])
t = scale.Turns(folder)
inside = os.path.join(folder, "inside")
while not os.path.exists(os.path.join(folder, "go")):     # all workers start their first attempt together
    real_sleep(0.0005)
overlaps = 0
for _ in range(rounds):
    t.measure(True)
    try:
        os.close(os.open(inside, os.O_CREAT | os.O_EXCL | os.O_WRONLY))   # fails when another one is inside too
        real_sleep(0.0005)
        os.unlink(inside)
    except FileExistsError:
        overlaps += 1
    t.measure(False)
print(overlaps)
"""

RESTART_SCRIPT = r"""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import bench, real_years as ry
tmp = Path(sys.argv[2])
data = tmp / "snap" / "data"
data.mkdir(parents=True)
(data / "pharmacy.db").write_bytes(b"")
servers, asked = [], []

class FakeServer:
    def __init__(self, data, at, env_extra=None):
        self.base, self.ready_s, self.stopped = f"fake-{len(servers)}", 0.1, False
        servers.append(self)
    def stop(self):
        self.stopped = True

class FakeClient:
    def __init__(self, base):
        self.base = base
    def login(self, u, p):
        return 200, {}, 1.0, 0
    def req(self, method, path, body=None, timeout=600):
        return 200, {}, 1.0, 0

def timed(client, method, path, body=None, n=5, timeout=600):
    asked.append((path.split("?")[0], client.base))
    gone = "unsold" in path and "from=2026-01-01" in path           # the month report never answers
    return {"median_ms": 1.0, "max_ms": 1.0, "status": "TimeoutError" if gone else 200, "bytes": 0}

bench.Server, bench.Client, bench.timed = FakeServer, FakeClient, timed
bench.facts = lambda p: {"day": "2026-01-15", "end_local": "2026-01-15T20:00", "top_item": "i", "supplier": "s",
                         "stocked": [{"id": "x", "name_en": "Abcd 5mg Tab", "barcode": "2990000000001", "public_price": 100}],
                         "customer": "c", "shift": "h", "counts": {}, "largest_tables": {}}
rec = {"label": "fake"}
ry.measure(data, "owner", ry.date(2025, 12, 1), 1, rec, ry.Report(tmp / "r.txt"), backup=False)
unsold = [(p, b) for p, b in asked if "unsold" in p]
after = asked[asked.index(unsold[0]) + 1]
print(rec.get("restarts"), unsold[0][1] != after[1], servers[0].stopped, all(s.stopped for s in servers), len(servers))
"""


class TestTurns(unittest.TestCase):
    """scale.py --turns: one process measures at a time and no simulated day starts under a measurement."""

    def run_py(self, code, *args, timeout=120):
        return subprocess.run([sys.executable, "-c", code, str(ROOT / "scripts/perf"), *map(str, args)],
                              capture_output=True, text=True, timeout=timeout, cwd=str(ROOT))

    def test_simultaneous_attempts_never_measure_together(self):
        # three processes take the turn 200 times each, the first attempt at the same moment (Codex P2/P1 on #296:
        # "look for a marker, then write your own" let two in together)
        with tempfile.TemporaryDirectory() as tmp:
            ps = [subprocess.Popen([sys.executable, "-c", TURNS_WORKER, str(ROOT / "scripts/perf"), tmp, "200"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(ROOT)) for _ in range(3)]
            (Path(tmp) / "go").touch()
            outs = [p.communicate(timeout=120) for p in ps]
            self.assertEqual([p.returncode for p in ps], [0, 0, 0], outs)
            self.assertEqual([o[0].strip() for o in outs], ["0", "0", "0"])
            self.assertEqual(sorted(f.name for f in Path(tmp).iterdir()), ["go"])       # lock and marks are gone

    def test_a_day_waits_for_the_measurement_and_the_measurement_for_the_day(self):
        code = r"""
import os, sys, threading, time
sys.path.insert(0, sys.argv[1])
import scale
real_sleep = time.sleep
scale.time.sleep = lambda s: real_sleep(0.002)
folder = sys.argv[2]
me = scale.Turns(folder)
lock, other_day = os.path.join(folder, "measure.lock"), os.path.join(folder, "day.999999")
out = []
# 1. somebody else measures: my day does not start, and leaves no mark while it waits
open(lock, "w").close()
th = threading.Thread(target=lambda: me.day(True)); th.start(); real_sleep(0.1)
out.append(th.is_alive())
os.unlink(lock); th.join(5)
out.append((not th.is_alive(), os.path.exists(me.mine)))
me.day(False)
# 2. somebody else is in the middle of a day: I hold the lock but do not measure until that day ends
open(other_day, "w").close()
th = threading.Thread(target=lambda: me.measure(True)); th.start(); real_sleep(0.1)
out.append((th.is_alive(), os.path.exists(lock)))
os.unlink(other_day); th.join(5)
out.append(not th.is_alive())
me.measure(False)
out.append(os.listdir(folder))
print(out)
"""
        with tempfile.TemporaryDirectory() as tmp:
            r = self.run_py(code, tmp)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), "[True, (True, True), (True, True), True, []]")


SNAPSHOT_TURN = r"""
import os, sqlite3, sys, threading, time
sys.path.insert(0, sys.argv[1])
import scale
real_sleep = time.sleep
scale.time.sleep = lambda s: real_sleep(0.002)
tmp = sys.argv[2]
data, turns = os.path.join(tmp, "snap", "data"), os.path.join(tmp, "turns")
os.makedirs(data); os.makedirs(turns)
c = sqlite3.connect(os.path.join(data, "pharmacy.db"))
c.execute("CREATE TABLE sales (status TEXT, completed_at TEXT)")
c.execute("INSERT INTO sales VALUES ('completed', '2026-01-14T10:00:00.000Z'), ('completed', '2026-01-15T10:00:00.000Z')")
c.commit(); c.close()
lock = os.path.join(turns, "measure.lock")
calls, out = [], []

def fake(snap, rec, start, a, report):
    calls.append(os.path.exists(lock))
    if len(calls) == 2:
        raise RuntimeError("measurement failed")

scale.measure_snapshot = fake
args = ["--snapshot", data, "--label", "kept", "--turns", turns, "--out-txt", os.path.join(tmp, "r.txt")]
# 1. somebody else measures: the kept snapshot waits, then measures holding the lock, then gives it back
open(lock, "w").close()
th = threading.Thread(target=lambda: scale.main(args)); th.start(); real_sleep(0.3)
out.append((th.is_alive(), calls == []))
os.unlink(lock); th.join(20)
out.append((not th.is_alive(), list(calls), os.listdir(turns)))
# 2. a measurement that fails gives the turn back too
try:
    scale.main(args)
    out.append("no error")
except RuntimeError:
    out.append((calls, os.listdir(turns)))
print(out)
"""

SETUP_TURN = r"""
import os, sys, threading, time
sys.path.insert(0, sys.argv[1])
import scale, loadgen
real_sleep = time.sleep
scale.time.sleep = lambda s: real_sleep(0.002)
tmp = sys.argv[2]
turns = os.path.join(tmp, "turns")
os.makedirs(turns)
lock = os.path.join(turns, "measure.lock")
seen = []
real_setup = loadgen.Generator.setup

def setup(self):
    seen.append(("setup", os.path.exists(lock), [f for f in os.listdir(turns) if f.startswith("day.")] != []))
    raise SystemExit("stop here")                 # the rest of the run is not under test

loadgen.Generator.setup = setup
args = ["--profile", "", "--days", "1", "--items", "5", "--per-day", "1-1", "--turns", turns,
        "--out-txt", os.path.join(tmp, "r.txt"), "--work", tmp]
open(lock, "w").close()
th = threading.Thread(target=lambda: scale.main(args)); th.start(); real_sleep(0.4)
waited = th.is_alive() and seen == []
os.unlink(lock); th.join(20)
print(waited, seen, os.listdir(turns))
"""


class TestTurnsInRuns(unittest.TestCase):
    """The two places of a run that take a turn besides the simulated days (Codex on #296)."""

    def run_py(self, code, tmp):
        return subprocess.run([sys.executable, "-c", code, str(ROOT / "scripts/perf"), tmp],
                              capture_output=True, text=True, timeout=120, cwd=str(ROOT))

    def test_a_kept_snapshot_waits_for_its_turn_and_gives_it_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.run_py(SNAPSHOT_TURN, tmp)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip().splitlines()[-1],
                             "[(True, True), (True, [True], []), ([True, True], [])]")

    def test_the_generator_setup_waits_for_a_measurement(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.run_py(SETUP_TURN, tmp)
            # it waited while the lock was there; setup then ran without the lock and with its own day mark;
            # nothing is left in the turns folder
            self.assertEqual(r.stdout.strip().splitlines()[-1], "True [('setup', False, True)] []", r.stderr)


class TestMeasureOrder(unittest.TestCase):
    def test_a_report_that_never_answers_gets_a_new_server(self):
        # its query goes on inside the server after the client gave up; the next request must not be measured
        # under it (Codex P2 on #296). Fake server and client: only the order of real_years.measure is under test.
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, "-c", RESTART_SCRIPT, str(ROOT / "scripts/perf"), tmp],
                               capture_output=True, text=True, timeout=120, cwd=str(ROOT))
            self.assertEqual(r.returncode, 0, r.stderr)
            # one restart; the request after the silent one went to another server; every server was stopped;
            # 3 servers: the first, the one after the restart, the second start-up at the end
            self.assertEqual(r.stdout.strip(), "1 True True True 3")


if __name__ == "__main__":
    unittest.main()

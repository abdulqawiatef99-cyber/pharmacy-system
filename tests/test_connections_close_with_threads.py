"""A thread that ends closes its database connection. The web server starts threads when a screen asks for many things at
once and ends them after ten quiet seconds: each left its connection open, with its memory, until the program was closed."""
import threading
import time
import unittest
from unittest import mock

import anyio
from anyio._backends import _asyncio

from app.catalog import matching, service as cat
from app.db import Database
from tests.helpers import DBTestCase


class TestConnectionsCloseWithThreads(DBTestCase):
    def open_now(self) -> int:
        return len(self.db._all)

    def in_threads(self, n: int, work) -> list:
        """n threads at the same moment, each with its own answer; all of them ended when it returns."""
        gate, out = threading.Barrier(n), []

        def run():
            gate.wait()
            out.append(work())
        threads = [threading.Thread(target=run) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return out

    def test_a_day_of_threads_leaves_nothing_open(self):
        self.db.one("SELECT 1")
        before = self.open_now()
        for _ in range(5):
            self.assertEqual([r["n"] for r in self.in_threads(8, lambda: self.db.one("SELECT count(*) n FROM organizations"))], [1] * 8)
        self.assertEqual(self.open_now(), before)

    def test_the_web_servers_own_threads(self):
        """The same with the pool every request goes through, its quiet time cut to nothing."""
        self.db.one("SELECT 1")

        def ask():
            return self.db.one("SELECT count(*) n FROM organizations")["n"]

        async def day():
            for _ in range(6):
                async with anyio.create_task_group() as g:
                    for _ in range(10):
                        g.start_soon(anyio.to_thread.run_sync, ask)
                await anyio.sleep(0.02)
        before = self.open_now()
        with mock.patch.object(_asyncio.WorkerThread, "MAX_IDLE_TIME", 0):
            anyio.run(day)
        until = time.monotonic() + 10                       # the last ones are told to end when the loop ends
        while self.open_now() > before and time.monotonic() < until:
            time.sleep(0.01)
        self.assertEqual(self.open_now(), before)

    def test_a_connection_that_ends_in_the_middle_of_nothing_loses_nothing(self):
        def write():
            with self.db.transaction():
                self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?)", (self.ctx.org_id, threading.current_thread().name, "1"))
        self.in_threads(6, write)
        self.assertEqual(self.db.one("SELECT count(*) n FROM org_settings WHERE key LIKE 'Thread-%'")["n"], 6)

    def test_close_still_closes_everybodys(self):
        hold, ready = threading.Event(), threading.Event()
        seen = []

        def work():
            seen.append(self.db.conn)
            ready.set()
            hold.wait()
        t = threading.Thread(target=work)
        t.start()
        ready.wait()
        mark = self.db.change_marker()
        mine = self.db.conn
        self.db.close()
        for conn in (mine, *seen):
            with self.assertRaisesRegex(Exception, "closed"):
                conn.execute("SELECT 1")
        hold.set()
        t.join()
        self.assertEqual(self.open_now(), 0)
        self.assertNotEqual(self.db.change_marker(), mark)                 # and it opens again when it is asked
        self.assertEqual(self.db.one("SELECT count(*) n FROM organizations")["n"], 1)

    def test_two_transactions_never_carry_one_number(self):
        """The search index of a write that is not saved yet is kept under this number: two threads one after the other may
        be given the same place in memory, never the same number."""
        def number():
            with self.db.transaction():
                return self.db.write_serial
        numbers = [n for _ in range(3) for n in self.in_threads(4, number)]
        self.assertEqual(len(set(numbers)), 12)

    def test_an_index_built_in_a_write_that_failed_is_not_kept_for_the_next_thread(self):
        def failed():
            try:
                with self.db.transaction():
                    cat.create_item(self.db, self.ctx, {"name_en": "Neversaved 5mg 2 tab", "pack_size": 2, "public_price": 100})
                    matching.fuzzy_candidates(self.db, self.ctx.org_id, "Neversaved 5mg 2 tab", 3)
                    raise RuntimeError("not saved")
            except RuntimeError:
                return None

        def next_write():
            with self.db.transaction():
                return [c.label for c in matching.fuzzy_candidates(self.db, self.ctx.org_id, "Neversaved 5mg 2 tab", 3)]
        for _ in range(5):
            self.in_threads(1, failed)
            self.assertEqual(self.in_threads(1, next_write), [[]])


class TestMemoryDatabase(unittest.TestCase):
    def test_a_database_in_memory_lives_as_long_as_its_thread(self):
        db = Database(":memory:")
        db.migrate()
        self.assertEqual(db.one("SELECT count(*) n FROM organizations")["n"], 0)
        db.close()


if __name__ == "__main__":
    unittest.main()

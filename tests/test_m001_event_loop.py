"""M-001: a handler that waits for the database write lock must not freeze the server's event loop.
Real uvicorn server; another thread holds db.write_lock; /api/health must still answer fast.
Synthetic data only."""
import socket
import threading
import time
import unittest
from dataclasses import replace

from tests.test_cashier_v2 import V2

PW_LIMIT = 0.5   # seconds /api/health may take while a write handler waits for the lock


class TestM001EventLoop(V2):
    def _serve(self):
        import uvicorn
        from app import config
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        st = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None,
                     data_dir=self.tmp, backup_dir=self.tmp / "b")
        app = create_app(self.db, st, Purchasing(self.db, st))
        sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        t = threading.Thread(target=srv.run, daemon=True); t.start()
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)
        self.assertTrue(srv.started)
        return srv, t, f"http://127.0.0.1:{port}"

    def _health_while_waiting(self, request):
        import httpx
        from tests.helpers import OWNER_PW
        from tests.test_api import H
        srv, t, base = self._serve()
        try:
            with httpx.Client(base_url=base, timeout=20) as c1, httpx.Client(base_url=base, timeout=20) as c2:
                self.assertEqual(c1.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW},
                                         headers=H).status_code, 200)
                c2.get("/api/health")
                held, release = threading.Event(), threading.Event()

                def hold():
                    with self.db.write_lock:
                        held.set(); release.wait(10)
                th = threading.Thread(target=hold); th.start(); held.wait(5)
                w = threading.Thread(target=lambda: request(c1, H)); w.start()
                time.sleep(0.5)
                t0 = time.perf_counter()
                try:
                    c2.get("/api/health"); waited = time.perf_counter() - t0
                except httpx.TimeoutException:
                    waited = 99
                release.set(); th.join(); w.join()
                return waited
        finally:
            srv.should_exit = True; t.join(5)

    def test_sale_create_does_not_freeze_health(self):
        w = self._health_while_waiting(lambda c, H: c.post("/api/sales", json={}, headers=H))
        self.assertLess(w, PW_LIMIT, f"health took {w:.2f}s while POST /api/sales waited on the lock")

    def test_sale_add_line_does_not_freeze_health(self):
        sid = self.s.create(self.ctx)
        w = self._health_while_waiting(lambda c, H: c.post(
            f"/api/sales/{sid}/lines", json={"item_id": self.pan, "units": 1}, headers=H))
        self.assertLess(w, PW_LIMIT, f"health took {w:.2f}s while add-line waited on the lock")

    def test_cash_move_does_not_freeze_health(self):
        w = self._health_while_waiting(lambda c, H: c.post(
            "/api/cash/movements", json={"amount": 100, "kind": "expense", "note": "x"}, headers=H))
        self.assertLess(w, PW_LIMIT, f"health took {w:.2f}s while cash move waited on the lock")


class TestM001ClientRefRace(V2):
    """M-001 v2: handlers run in parallel worker threads, so the client_ref repeat check and the insert must be
    one atomic step. Two requests with the same client_ref at the same moment add ONE line / ONE unit."""

    def _pair(self, fire):
        """Runs fire() in two threads started together; returns the sale lines afterwards."""
        sid = self.s.create(self.ctx)
        go = threading.Barrier(2)
        errs = []

        def run():
            try:
                go.wait(5)
                fire(sid)
            except Exception as e:      # a refused duplicate is fine; a crash is not
                errs.append(e)
        ts = [threading.Thread(target=run) for _ in range(2)]
        [t.start() for t in ts]
        [t.join(20) for t in ts]
        self.assertEqual(errs, [])
        return self.db.all("SELECT qty_base, client_ref FROM sale_lines WHERE sale_id=?", (sid,))

    def test_same_client_ref_at_once_adds_one_unit_forced_interleave(self):
        """Forces the bad interleaving: both threads finish the repeat check before either one writes."""
        from app.db import Database
        real = Database.one
        meet = threading.Barrier(2)

        def one(db, sql, params=()):
            r = real(db, sql, params)
            if "instr(" in sql and "client_ref" in sql:
                try:
                    meet.wait(1.5)      # v1: both reach here with "no line yet". v2: the 2nd is held by the lock
                except threading.BrokenBarrierError:
                    pass
            return r
        Database.one = one
        try:
            lines = self._pair(lambda sid: self.s.add_line(self.ctx, sid, self.pan, units=1, client_ref="scan-1"))
        finally:
            Database.one = real
        self.assertEqual(sum(l["qty_base"] for l in lines), 1, f"duplicate add: {[dict(l) for l in lines]}")

    def test_same_client_ref_at_once_adds_one_unit_plain(self):
        for n in range(10):
            lines = self._pair(lambda sid, n=n: self.s.add_line(self.ctx, sid, self.pan, units=1, client_ref=f"r{n}"))
            self.assertEqual(sum(l["qty_base"] for l in lines), 1)

    def test_different_client_refs_both_count(self):
        sid = self.s.create(self.ctx)
        refs = iter(["a", "b"])
        go = threading.Barrier(2)
        def run(r):
            go.wait(5); self.s.add_line(self.ctx, sid, self.pan, units=1, client_ref=r)
        ts = [threading.Thread(target=run, args=(r,)) for r in refs]
        [t.start() for t in ts]; [t.join(20) for t in ts]
        self.assertEqual(sum(l["qty_base"] for l in self.db.all("SELECT qty_base FROM sale_lines WHERE sale_id=?", (sid,))), 2)


if __name__ == "__main__":
    unittest.main()

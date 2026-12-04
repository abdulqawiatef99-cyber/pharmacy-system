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


if __name__ == "__main__":
    unittest.main()

"""Codex C2 (reviews/codex-audits-2026-12-10.md, section 2; app/api/app.py:3725, app/sales/cash.py:364): a close
that names no shift closed whichever shift was open when it arrived. A count screen left open for a shift that
another till closed in the meantime therefore closed the NEXT shift with the earlier count, and the next shift
showed a shortage it never had (#324 M2-06 guarded only the close that names its shift).

A close now names the shift it counted; without one it is refused and nothing changes. Synthetic data only."""
from app.sales.cash import CashDrawer
from tests.test_api import APICase, H


class TestCloseNamesItsShift(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.counted = {"counted_cash": 10000, "note": "فكة ناقصة", "float_ack": True}

    def close(self, **body):
        return self.c.post("/api/cash/close", json={**self.counted, **body}, headers=H)

    def test_a_close_that_names_no_shift_is_refused_and_closes_nothing(self):
        first = self.db and CashDrawer(self.db).open(self.ctx, 10000)
        refused = self.close()
        self.assertEqual(refused.status_code, 422, refused.text)
        self.assertEqual(refused.json()["error"]["code"], "shift_required")
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts WHERE id=?", (first,))["status"], "open")
        self.assertEqual(self.db.one("SELECT count(*) FROM audit_log WHERE action='cash.shift_close'")[0], 0)
        self.assertEqual(self.close(shift_id=first).status_code, 200)

    def test_a_stale_count_never_closes_the_shift_that_followed_it(self):
        stale = CashDrawer(self.db).open(self.ctx, 10000)
        self.assertEqual(self.close(shift_id=stale).status_code, 200)
        following = CashDrawer(self.db).open(self.ctx, 5000)
        refused = self.close(counted_cash=5000)                    # the screen still showed the closed shift
        self.assertEqual(refused.status_code, 422, refused.text)
        self.assertEqual(refused.json()["error"]["code"], "shift_required")
        row = self.db.one("SELECT status, difference FROM cash_shifts WHERE id=?", (following,))
        self.assertEqual((row["status"], row["difference"]), ("open", None))

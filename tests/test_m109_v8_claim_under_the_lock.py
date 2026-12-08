"""M-109 v8 (Codex on PR 702, head 41776ef): `issue` read the claim and checked the screen's fingerprint before the
write transaction took the write lock, so a sale or a return posted in between was left out of a claim saved with the
fingerprint of a moment that had already passed: the row kept figures the screen never showed.

The test holds a second connection to the same database file and, at the moment `issue` reads the figures, tries to
post through it. Inside the write transaction that writer cannot get in (BEGIN IMMEDIATE holds the lock) and the row
keeps the figures the owner saw; on 41776ef the writer gets in, the claim is recomputed with it, and the save is
refused only because the fingerprint no longer matches - the row and the money moved without the owner seeing them.
"""
import sqlite3
from unittest.mock import patch

from app.core.errors import Conflict
from app.db import Database
from app.reports import hikma_claim as hk
from tests.test_hospital_store import Base


class TestTheFiguresAreReadUnderTheLock(Base):
    def setUp(self):
        super().setUp()
        self.on()
        self.load(units=1, cost="12.05", price=3000)

    def sell(self, at):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=1)
        done = self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (at, done["id"]))
        return done

    def test_a_writer_cannot_post_between_the_figures_and_the_save(self):
        self.sell("2026-01-10T10:00:00.000000Z")            # the invoice the January claim is about
        late = self.sell("2026-03-10T10:00:00.000000Z")     # an invoice outside it
        shown = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.assertEqual((shown["invoices"], shown["total"]), (1, 1738))

        other = Database(self.db.path)                      # the cashier's own connection
        other.conn.execute("PRAGMA busy_timeout = 0")       # do not wait: say at once whether the lock is there
        tried: list[str] = []
        real = hk.claim

        def hook(*a, **kw):
            if not tried:                                   # the moment `issue` reads the figures
                try:
                    other.conn.execute("UPDATE sales SET completed_at='2026-01-20T10:00:00.000000Z' WHERE id=?",
                                       (late["id"],))
                    tried.append("posted")
                except sqlite3.OperationalError as e:
                    tried.append(str(e))
            return real(*a, **kw)

        try:
            with patch.object(hk, "claim", side_effect=hook):
                try:
                    saved = hk.issue(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31",
                                     expected=shown["fingerprint"])
                except Conflict as e:                        # 41776ef: the sale landed, the figures changed under it
                    saved = {"error": e.code}
        finally:
            other.close()

        # the other writer could not get in while the figures were read: the lock is held for both
        self.assertEqual(tried, ["database is locked"])
        self.assertNotIn("error", saved)
        row = self.db.one("SELECT invoices, total FROM hikma_claims WHERE id=?", (saved["saved"]["id"],))
        self.assertEqual((row["invoices"], row["total"]), (shown["invoices"], shown["total"]))
        # and the row still holds what the claim says now: nothing moved under the save
        now = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31", regen=saved["saved"]["id"])
        self.assertEqual((now["invoices"], now["total"]), (row["invoices"], row["total"]))

"""Codex audit 4 (10/12/2026), the P1-4 side hole in the transfer proof: uploading a proof image is a WRITE on the
invoice, but it only checked who may OPEN it, so a staff member holding sales.return_others could put a file on
another cashier's draft.

The upload now takes the same ownership check as every other draft change (`_may_edit`: its own seller, or
sales.totals); reading the proof stays on the view check, as before. Synthetic data only.
"""
import unittest

from app.core import people
from app.core.errors import Forbidden
from app.sales import attachments as att
from tests.test_sales import SalesCase

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
PW = "Staff-Pass-2026"


class AttachmentWriteCase(SalesCase):
    def setUp(self):
        super().setUp()
        self.cashier_id = people.add_user(self.db, self.ctx, username="cash4", full_name="كاشير رابع",
                                          password=PW, role_code="assistant")
        self.cashier = self.login("cash4", PW)
        self.other_id = people.add_user(self.db, self.ctx, username="ret4", full_name="موظف إثبات",
                                        password=PW, role_code="assistant")
        people.set_exception(self.db, self.ctx, self.other_id, "sales.return_others", "grant")
        self.other = self.login("ret4", PW)
        self.sid = self.s.create(self.cashier)
        self.s.add_line(self.cashier, self.sid, self.pan, packs=1)

    def test_uploading_a_proof_to_another_cashiers_draft_needs_sales_totals(self):
        with self.assertRaises(Forbidden) as e:
            att.attach(self.db, self.tmp, self.other, self.sid, PNG, "shot.png")
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["permission"], "sales.totals")
        self.assertEqual(self.db.one("SELECT count(*) n FROM sale_attachments")["n"], 0)

    def test_the_seller_and_a_supervisor_still_upload(self):
        att.attach(self.db, self.tmp, self.cashier, self.sid, PNG, "mine.png")
        self.assertEqual(len(att.listing(self.db, self.cashier, self.sid)), 1)
        att.attach(self.db, self.tmp, self.ctx, self.sid, PNG + b"x", "boss.png")     # the owner: sales.totals
        self.assertEqual(len(att.listing(self.db, self.cashier, self.sid)), 2)

    def test_reading_the_proof_is_unchanged_for_someone_who_may_see_the_invoice(self):
        r = att.attach(self.db, self.tmp, self.cashier, self.sid, PNG, "shot.png")
        self.assertEqual(len(att.listing(self.db, self.other, self.sid)), 1)          # the view check, as before
        data, mime = att.file(self.db, self.tmp, self.other, r["attachments"][0]["id"])
        self.assertEqual((data, mime), (PNG, "image/png"))


if __name__ == "__main__":
    unittest.main()

"""Void slip (owner 04/12/2026): a voided invoice prints a receipt that says it was cancelled, why, when and by
whom, that the items went back to stock, with no return policy and never a drawer pulse. Synthetic data only."""
from app.printing import escpos
from tests.test_sales import SalesCase
from tests.test_u2_23_receipt import texts


class TestVoidSlipLines(SalesCase):
    def _voided(self):
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        return self.s.get(self.ctx, sid)

    def test_the_slip_says_cancelled_with_the_reason_and_no_return_policy(self):
        sale = {**self._voided(), "voided_when": "اليوم 2:18", "voided_by_name": "مدير تجربة"}
        t = texts(escpos.receipt_lines("صيدلية تجربة", sale, "اليوم", {}, return_days=14))
        for part in ("إيصال إلغاء", "هذه الفاتورة ملغاة", "السبب: العميل لغى الأوردر", "أُلغيت: اليوم 2:18",
                     "ألغاها: مدير تجربة", "أُعيدت هذه الأصناف إلى المخزون"):
            self.assertIn(part, t)
        self.assertNotIn("المرتجع خلال", t)

    def test_a_completed_receipt_is_unchanged(self):
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        d = self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        t = texts(escpos.receipt_lines("صيدلية تجربة", d, "اليوم", {}, return_days=14))
        self.assertNotIn("إلغاء", t)
        self.assertIn("المرتجع خلال 14 يومًا", t)

    def test_the_printer_path_accepts_a_voided_invoice_and_never_opens_the_drawer(self):
        from app.printing import service as ps
        sale = self._voided()
        sent = []
        from PIL import Image
        orig = escpos.send, ps._receipt_destination, ps.receipt_image, escpos.receipt_job
        escpos.send = lambda dest, job: sent.append(job)
        ps._receipt_destination = lambda *a, **k: "file:/dev/null"
        # the drawing needs the Arabic shaping library, missing on the Windows runner: this test is about the
        # drawer and the status check, so the picture is a blank one and the job keeps its drawer flag
        ps.receipt_image = lambda *a, **k: Image.new("1", (8, 8), 1)
        escpos.receipt_job = lambda img, drawer, timing, copies: escpos.DRAWER_KICK if drawer else b"JOB"
        try:
            self.assertEqual(ps.print_receipt(self.db, self.ctx, sale["id"], open_drawer=True), {"ok": True})
        finally:
            escpos.send, ps._receipt_destination, ps.receipt_image, escpos.receipt_job = orig
        self.assertEqual(len(sent), 1)
        self.assertNotIn(escpos.DRAWER_KICK, sent[0])
        self.assertFalse(self.db.all("SELECT id FROM audit_log WHERE action='cash.drawer_auto' AND entity_id=?",
                                     (sale["id"],)))

    def test_a_discarded_draft_has_no_slip(self):
        from app.core.errors import ValidationFailed
        from app.printing import service as ps
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=1)
        self.s.discard(self.ctx, sid) if hasattr(self.s, "discard") else self.s.void(self.ctx, sid, "مسودة")
        self.assertEqual(self.s.get(self.ctx, sid)["status"], "voided")
        with self.assertRaises(ValidationFailed):
            ps.print_receipt(self.db, self.ctx, sid)


from tests.test_owner_plan_priority_1_2 import PlanCase          # noqa: E402


class TestVoidSlipPage(PlanCase):
    def test_the_browser_page_prints_the_void_slip(self):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        sid = self.draft()
        d = self.line(sid, self.box, packs=1)
        done = self.complete(sid, [{"method": "cash", "amount": d["total"]}])
        self.call("POST", f"/api/sales/{done['id']}/void", 200, json={"reason": "العميل لغى الأوردر"})
        page = self.c.get(f"/receipt/{done['id']}")
        self.assertEqual(page.status_code, 200)
        for part in ("إيصال إلغاء", "هذه الفاتورة ملغاة", "السبب: العميل لغى الأوردر", "أُعيدت هذه الأصناف إلى المخزون"):
            self.assertIn(part, page.text)

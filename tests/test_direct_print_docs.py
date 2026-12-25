"""Owner 5 Dec: "when printing a receipt, a page opens outside the program" (E-Stock printed straight away).
The return slip, the shift (closing) report and the supplier-return slip now print from inside the program to the
till's receipt printer, like a sale receipt. No printer: PrintFailed(no_printer) with a reason, never a page.
Synthetic data only; the printer is faked at escpos.send."""
import unittest
from unittest import mock

from app.catalog import service as cat
from app.printing import documents as docs, escpos, settings as rs
from tests.test_api import H
from tests.test_owner_plan_priority_1_2 import PlanCase
from tests.test_printing import NO_RAQM

PRINTER = "tcp:127.0.0.1:9100"


def text(rows):
    return "\n".join(f"{a} {b}" for _, a, b in rows)


class DocCase(PlanCase):
    def setUp(self):
        super().setUp()
        self.sent = []
        p = mock.patch.object(escpos, "send", side_effect=lambda dest, data, timeout=5.0: self.sent.append((dest, data)))
        p.start()
        self.addCleanup(p.stop)
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})

    def printer(self, target=PRINTER):
        rs.save(self.db, self.ctx, {"receipt_target": target})

    def made_sale_and_return(self):
        sale = self.sell(self.pan, units=2)
        ret = self.call("POST", f"/api/sales/{sale['id']}/return", 200,
                        json={"lines": {sale["lines"][0]["id"]: 1}, "refund_method": "cash", "reason": "مرتجع تجربة"})
        return sale, ret["return_id"]

    def closed_shift(self):
        self.sell(self.pan, units=1)
        return self.call("POST", "/api/cash/close", 200, json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 1}, "note": "ملاحظة الإغلاق"})["id"]

    def made_supplier_return(self):
        supplier = cat.create_supplier(self.db, self.ctx, name="مورد المرتجع التجريبي")
        batch = self.stock(self.pan, 5, "15", batch="SR-1")
        r = self.call("POST", "/api/supplier-returns", 200, json={"supplier_id": supplier, "note": "ملاحظة المورد", "lines": [
            {"item_id": self.pan, "batch_id": batch, "qty_base": 2, "reason": "overstock"}]})
        return r["id"]

    def audit(self, action, outcome):
        return self.db.one("SELECT count(*) FROM audit_log WHERE action=? AND json_extract(after_json,'$.outcome')=?",
                           (action, outcome))[0]


class TestRows(DocCase):
    """What each paper says (the same facts as its HTML page)."""

    def test_return_slip(self):
        sale, rid = self.made_sale_and_return()
        from app.sales.service import Sales
        x = Sales(self.db).return_receipt(self.ctx, rid)
        t = text(docs.return_rows("صيدلية تجربة", x, rs.get(self.db, self.ctx.org_id)))
        for part in ("إيصال مرتجع", f"فاتورة رقم {sale['sale_no']}", "مرتجع تجربة", "المبلغ المرتجع", "نقدًا من الخزينة",
                     "توقيع العميل", "20.00"):
            self.assertIn(part, t, part)

    def test_shift_report(self):
        sid = self.closed_shift()
        from app.sales.cash import CashDrawer
        r = CashDrawer(self.db).report(self.ctx, sid)
        t = text(docs.shift_rows("صيدلية تجربة", r, rs.get(self.db, self.ctx.org_id)))
        for part in ("تقرير إغلاق الشيفت", "عدد الفواتير", "إجمالي المبيعات", "المتوقع في الخزينة", "المعدود", "100.00",
                     "ملاحظة: ملاحظة الإغلاق", "فتح الدرج مع البيع النقدي", "توقيع الكاشير", "توقيع المستلم"):
            self.assertIn(part, t, part)

    def test_supplier_return_slip(self):
        rid = self.made_supplier_return()
        from app.procurement import returns
        r = returns.get(self.db, self.ctx, rid)
        t = text(docs.supplier_return_rows("صيدلية تجربة", r, rs.get(self.db, self.ctx.org_id)))
        year, month, _ = self.db.one("SELECT expiry_date e FROM batches WHERE batch_no='SR-1'")["e"].split("-")
        for part in ("إذن مرتجع للمورد", "مورد المرتجع التجريبي", "SR-1", f"صلاحية {month}/{year}", "ملاحظة: ملاحظة المورد", "توقيع مندوب المورد"):
            self.assertIn(part, t, part)


@unittest.skipUnless(escpos.shaping_available(), NO_RAQM)
class TestEndpointsPrintStraightToThePrinter(DocCase):
    def go(self, path, expected=200):
        self.sent.clear()                                     # the sale itself may have pulsed the drawer
        r = self.c.post(path, json={}, headers=H)
        self.assertEqual(r.status_code, expected, r.text)
        return r.json()

    def check_one_job(self, action):
        self.assertEqual(len(self.sent), 1)
        dest, data = self.sent[0]
        self.assertEqual(dest, PRINTER)
        self.assertTrue(data.startswith(escpos.INIT + escpos.GS + b"v0"), "a raster image, one job")
        self.assertTrue(data.endswith(escpos.CUT))
        self.assertNotIn(escpos.DRAWER_KICK, data)                       # a slip or report never opens the drawer
        self.assertEqual(self.audit(action, "sent"), 1)

    def test_return_slip(self):
        self.printer()
        _, rid = self.made_sale_and_return()
        self.assertEqual(self.go(f"/api/print/return-receipt/{rid}"), {"ok": True})
        self.check_one_job("print.return_receipt")

    def test_shift_report(self):
        self.printer()
        sid = self.closed_shift()
        self.assertEqual(self.go(f"/api/print/shift-report/{sid}"), {"ok": True})
        self.check_one_job("print.shift_report")

    def test_supplier_return_slip(self):
        self.printer()
        rid = self.made_supplier_return()
        self.assertEqual(self.go(f"/api/print/supplier-return/{rid}"), {"ok": True})
        self.check_one_job("print.supplier_return")

    def test_sale_receipt_reprint_still_direct_and_never_opens_the_drawer(self):
        self.printer()
        sale = self.sell(self.pan, units=1)
        self.assertEqual(self.go(f"/api/print/receipt/{sale['id']}"), {"ok": True})
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn(escpos.DRAWER_KICK, self.sent[0][1])

    def test_unknown_ids_are_404_and_nothing_is_sent(self):
        self.printer()
        for kind in ("return-receipt", "shift-report", "supplier-return"):
            self.assertEqual(self.go(f"/api/print/{kind}/nope", 404)["error"]["code"], "not_found")
        self.assertEqual(self.sent, [])

    def test_a_printer_that_refuses_is_print_failed_and_audited_not_a_page(self):
        self.printer()
        rid = self.made_supplier_return()
        with mock.patch.object(escpos, "send", side_effect=escpos.PrinterError("الطابعة لا تستجيب")):
            e = self.go(f"/api/print/supplier-return/{rid}", 502)["error"]
        self.assertEqual((e["code"], e["message"]), ("print_failed", "الطابعة لا تستجيب"))
        self.assertEqual((self.audit("print.supplier_return", "not_printed"), self.audit("print.supplier_return", "sent")), (1, 0))

    def test_needs_a_signed_in_session(self):
        self.c.cookies.clear()
        for kind in ("receipt", "return-receipt", "shift-report", "supplier-return"):
            self.assertEqual(self.c.post(f"/api/print/{kind}/x", json={}, headers=H).status_code, 401)


class TestNoPrinterIsAskedNotOpened(DocCase):
    """With no receipt printer every paper answers no_printer with the reason, sends nothing, and the checkout
    result says why. The screen turns that into a message (settings / print on a page), never a page on its own."""

    def reason(self, path):
        r = self.c.post(path, json={}, headers=H)
        self.assertEqual(r.status_code, 502, r.text)
        e = r.json()["error"]
        self.assertEqual(e["code"], "no_printer")
        return e["details"]

    def all_paths(self):
        sale, rid = self.made_sale_and_return()
        return [f"/api/print/receipt/{sale['id']}", f"/api/print/return-receipt/{rid}",
                f"/api/print/shift-report/{self.closed_shift()}", f"/api/print/supplier-return/{self.made_supplier_return()}"]

    def test_not_set(self):
        for path in self.all_paths():
            self.assertEqual(self.reason(path), {"reason": "not_set", "browser_on_purpose": False})
        self.assertEqual(self.sent, [])

    def test_browser_chosen_on_purpose_is_flagged_so_the_screen_may_print_the_page(self):
        self.printer("browser")
        for path in self.all_paths():
            self.assertEqual(self.reason(path), {"reason": "browser", "browser_on_purpose": True})
        self.assertEqual(self.sent, [])

    def test_checkout_reports_the_reason_with_the_receipt(self):
        sid = self.draft()
        d = self.line(sid, self.pan, units=1)
        done = self.complete(sid, [{"method": "cash", "amount": d["total"]}], receipt=True)
        dv = done["devices"]
        self.assertEqual((dv["receipt"], dv["receipt_reason"], dv["browser_on_purpose"]), ("browser", "not_set", False))
        self.assertIn("لم تُختر طابعة الإيصال", dv["message"])
        self.printer("browser")
        sid = self.draft()
        d = self.line(sid, self.pan, units=1)
        dv = self.complete(sid, [{"method": "cash", "amount": d["total"]}], receipt=True)["devices"]
        self.assertEqual((dv["receipt"], dv["browser_on_purpose"]), ("browser", True))
        self.assertEqual(self.sent, [])


class TestEveryPrintablePageCanBeFramed(DocCase):
    """The «اطبع في صفحة» button loads the page in a hidden frame of the program. A page whose headers forbid
    framing prints nothing, silently (the supplier-return slip was missing from PRINT_PAGES)."""

    def made_expired_request(self) -> dict:
        """The papers of decision 715: one lot that ended and was asked for, and one that ends in two months."""
        from datetime import timedelta
        from app.core.clock import local_today
        from app.inventory import service as inv
        from app.procurement import expired_returns as er
        today, sup = local_today(), cat.create_supplier(self.db, self.ctx, name="مورد الورق")
        item = cat.create_item(self.db, self.ctx, {"name_en": "Paper Expired Tab", "pack_size": 1, "public_price": 1000})
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, item, "B9", (today - timedelta(days=2)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=1, batch_id=lot, movement_type="opening")
        er.set_enabled(self.db, self.ctx, True)
        rows = er.set_aside(self.db, self.ctx, [{"batch_id": lot, "qty_base": 1, "line_id": None, "supplier_id": sup, "box_batch": "MK1"}])["rows"]
        near = {"supplier_id": sup, "supplier": "مورد الورق", "name_en": "Paper Early Tab", "name_ar": None, "box_batch": "", "expiry_date": today.isoformat(), "packs": 1,
                "invoice_no": None, "invoice_date": None}
        early = mock.patch.object(er, "early", return_value=[near])
        early.start(), self.addCleanup(early.stop)
        return {"/expired-request/": er.ask(self.db, self.ctx, sup, rows)["id"], "/expired-register": f"?from={today}&to={today}", "/early-request": f"?supplier={sup}"}

    def test_every_printable_route_allows_the_program_to_frame_it(self):
        from app.api.app import PRINT_PAGES
        sale, rid = self.made_sale_and_return()
        shift = self.closed_shift()
        ids = {"/receipt/": sale["id"], "/return-receipt/": rid, "/shift-report/": shift, "/shift-slip/": shift,
               "/supplier-return/": self.made_supplier_return(), "/labels": "", **self.made_expired_request()}
        self.assertEqual(set(ids), set(PRINT_PAGES), "a printable page was added without a test id here")
        for prefix, ident in ids.items():
            url = (prefix + ident) if ident else f"/labels?items={self.pan}:1"
            r = self.c.get(url, headers=H)
            self.assertEqual(r.status_code, 200, (url, r.text[:200]))
            self.assertIn("frame-ancestors 'self'", r.headers["content-security-policy"], url)
            self.assertEqual(r.headers["x-frame-options"], "SAMEORIGIN", url)
            self.assertEqual(r.headers["cache-control"], "no-store", url)


if __name__ == "__main__":
    unittest.main()

"""M-023 (receipt settings, from the code review): the preview showed one fixed cash sale dated 23/11/2026,
so the owner could not see what a delivery receipt, a credit receipt (the customer's balances) or a void
slip looks like before printing a real one. The preview now has a sample per state. Synthetic data only."""
import re
from pathlib import Path

import unittest

from app.printing import escpos, service as ps, settings as rs
from tests.test_api import APICase, H

WHEN = "23/11/2026 2:05 م"
JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")


class TestPreviewStates(APICase):
    def rows(self, kind, **cfg):
        sale = ps.preview_sale(kind, WHEN)
        given = 6000 if kind == "store" else 0          # the preview shows the change on the cash sale only
        return escpos.receipt_lines("صيدلية", sale, WHEN, {**rs.DEFAULTS, **cfg}, given=given)

    @staticmethod
    def texts(out, kind="row"):
        return [r[1] for r in out if r[0] == kind]

    @staticmethod
    def pairs(out):
        return {r[1]: r[2] for r in out if r[0] in ("row", "total")}

    def test_the_cash_sale_is_the_one_it_always_was(self):
        out = self.rows("store")
        self.assertEqual(self.pairs(out)["المطلوب"], "55.00")
        self.assertEqual(self.pairs(out)["الباقي"], "5.00")
        self.assertNotIn("رسوم التوصيل", self.pairs(out))
        self.assertNotIn("آجل", " ".join(self.texts(out)))
        self.assertFalse(any("إيصال إلغاء" in t for t in self.texts(out)))

    def test_delivery_shows_the_fee_the_address_and_cash_on_delivery(self):
        out = self.rows("delivery")
        m = self.pairs(out)
        self.assertEqual(m["رسوم التوصيل"], "5.00")
        self.assertEqual(m["المطلوب"], "60.00")               # the fee is part of the total
        self.assertEqual(m["نقدي عند الاستلام"], "60.00")
        self.assertNotIn("الباقي", m)
        self.assertIn("العنوان: شارع تجريبي 12 - الدور الثاني", self.texts(out, "customer"))

    def test_credit_shows_the_customer_balances(self):
        out = self.rows("credit")
        m = self.pairs(out)
        self.assertEqual(m["آجل"], "55.50")
        self.assertEqual(m["الرصيد السابق"], "120.00")
        self.assertEqual(m["الرصيد الحالي"], "175.50")
        self.assertNotIn("الباقي", m)

    def test_a_credit_sale_is_never_rounded(self):
        """The program rounds only when part is paid in cash (cash_due > 0 and paid_cash > 0), so a
        credit invoice never carries a rounding line and the whole total goes on the account."""
        sale = ps.preview_sale("credit", WHEN)
        self.assertEqual(sale["rounding"], 0)
        self.assertEqual(sale["on_credit"], sale["total"])
        out = self.rows("credit", show_rounding=True)
        self.assertFalse(any(r[1] == "التقريب" for r in out))
        self.assertEqual(self.pairs(out)["المطلوب"], "55.50")

    def test_void_is_its_own_slip(self):
        out = self.rows("void")
        self.assertIn("إيصال إلغاء", self.texts(out, "total"))
        self.assertIn("الفاتورة دي ملغاة", self.texts(out, "center"))
        self.assertIn("السبب: العميل غيّر رأيه", self.texts(out, "small"))
        self.assertIn(f"اتلغت: {WHEN}", self.texts(out, "small"))
        self.assertIn("ألغاها: مدير تجريبي", self.texts(out, "small"))
        self.assertFalse(any("المرتجع خلال" in t for t in self.texts(out, "small")))   # no return policy on a void

    @unittest.skipUnless(escpos.shaping_available(), "The receipt picture needs libraqm (missing on Windows CI)")
    def test_each_state_is_a_different_picture_and_an_unknown_one_falls_back(self):
        self.http_login()

        def png(sample):
            body = {"preview": True} if sample is None else {"preview": True, "sample": sample}
            r = self.c.put("/api/settings/receipt", json=body, headers=H)
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()["png"]

        store = png("store")
        for kind in ("delivery", "credit", "void"):
            self.assertNotEqual(store, png(kind), kind)
        self.assertEqual(store, png("nonsense"))
        self.assertEqual(store, png(None))

    def test_a_preview_writes_nothing(self):
        self.http_login()
        before = self.c.get("/api/settings/receipt", headers=H).json()
        self.c.put("/api/settings/receipt", json={"preview": True, "sample": "credit", "title": "اسم آخر"}, headers=H)
        self.assertEqual(self.c.get("/api/settings/receipt", headers=H).json(), before)

    def test_the_screen_offers_the_four_states(self):
        chips = re.findall(r'data-sample="(store|delivery|credit|void)"', JS)
        self.assertEqual(sorted(chips), ["credit", "delivery", "store", "void"])
        self.assertIn("sample: RC_SAMPLE", JS)                # and the chosen one goes with the preview request

    def test_the_cash_chip_starts_marked_selected(self):
        """The CSS marks the chosen chip with .on only, so the default has to carry it or the screen
        shows nothing selected until the first click."""
        self.assertIn('class="chip tgl on" data-sample="store" aria-pressed="true"', JS)

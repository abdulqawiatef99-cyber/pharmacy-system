"""Owner 20/12/2026: «لما بطبع إيصال التسليم (قصير) بيطبع ورقة كلها علامات استفهام».

The short hand-over slip was the only paper that printed from its page: the browser's print dialog handed it to the
receipt printer's Windows driver, which cannot draw Arabic, so the whole sheet came out as «؟». Every other paper
(سale receipt, return slip, closing report, supplier-return slip) is drawn as one bitmap and sent straight to the
till's printer, so Arabic survives. The slip now takes the same road — same facts, same reader rule (only what the
closer counted, the float he left and what he hands in: no expected, no difference, no breakdown).

Synthetic data only; the printer is faked at escpos.send."""
import unittest
from unittest import mock

from app.core import people
from app.printing import documents as docs, escpos, settings as rs
from app.sales.cash import CashDrawer
from tests.test_api import APICase, H

PRINTER = "tcp:127.0.0.1:9100"
PW = "Staff-Pass-2026"


def text(rows):
    return "\n".join(f"{a} {b}" for _, a, b in rows)


class SlipCase(APICase):
    def setUp(self):
        super().setUp()
        self.cd = CashDrawer(self.db)
        self.shift = self.cd.open(self.ctx, 10000)
        self.http_login()
        self.sent = []
        p = mock.patch.object(escpos, "send", side_effect=lambda dest, data, timeout=5.0: self.sent.append((dest, data)))
        p.start()
        self.addCleanup(p.stop)

    def printer(self, target=PRINTER):
        rs.save(self.db, self.ctx, {"receipt_target": target})

    def close_shift(self, float_left=5000):
        body = {"shift_id": self.shift, "counted_cash": 10000, "note": "تقفيل", "float_ack": True,
                "float_left": float_left}
        r = self.c.post("/api/cash/close", json=body, headers=H)
        self.assertIn(r.status_code, (200, 201), r.text)
        return r.json()["id"]

    def staff(self, username):
        if not self.db.one("SELECT 1 FROM users WHERE username=?", (username,)):
            people.add_user(self.db, self.ctx, username=username, full_name=username, password=PW,
                            role_code="assistant")
        return username


class TestTheSlipPrintsLikeEveryOtherPaper(SlipCase):
    @unittest.skipUnless(escpos.shaping_available(), "The receipt picture needs libraqm (missing on Windows CI)")
    def test_the_short_slip_reaches_the_receipt_printer(self):
        sid = self.close_shift()
        self.printer()
        r = self.c.post(f"/api/print/shift-slip/{sid}", headers=H, json={})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([d for d, _ in self.sent], [PRINTER])          # the till's printer, not a page
        row = self.db.one("SELECT json_extract(after_json,'$.outcome') o FROM audit_log"
                          " WHERE action='print.shift_slip' AND entity_id=?", (sid,))
        self.assertEqual(row["o"], "sent")

    def test_the_paper_says_what_the_page_says_and_hides_what_the_page_hides(self):
        sid = self.close_shift()
        from app.sales import cash as cash_mod
        r = cash_mod.slip_figures(self.db, self.ctx, sid)
        t = text(docs.slip_rows(r["org"], r, rs.get(self.db, self.ctx.org_id)))
        for part in ("إيصال تسليم خزينة", "رصيد البداية (الفكة)", "اللي اتعده في الخزينة",
                     "الفكة اللي فضلت للشيفت الجاي", "اللي بيتسلّم", "الاسم والتوقيع", "100.00", "50.00"):
            self.assertIn(part, t, part)
        for hidden in ("المتوقع", "الفرق", "عجز", "المعدود"):     # a blind count stays blind on paper too
            self.assertNotIn(hidden, t, hidden)

    def test_no_receipt_printer_is_a_message_not_a_page(self):
        sid = self.close_shift()
        # nothing chosen in the settings and no PHARM_PRINTER: this till has no receipt printer
        r = self.c.post(f"/api/print/shift-slip/{sid}", headers=H, json={})
        self.assertEqual(r.status_code, 502, r.text)
        self.assertEqual(r.json()["error"]["code"], "no_printer")
        self.assertEqual(self.sent, [])


class TestTheSlipKeepsItsOwnReaderRule(SlipCase):
    @unittest.skipUnless(escpos.shaping_available(), "The receipt picture needs libraqm (missing on Windows CI)")
    def test_the_owner_prints_the_slip_of_the_shift_he_closed(self):
        sid = self.close_shift()
        self.printer()
        r = self.c.post(f"/api/print/shift-slip/{sid}", headers=H, json={})
        self.assertEqual(r.status_code, 200, r.text)               # his own count, on paper
        self.assertEqual([d for d, _ in self.sent], [PRINTER])

    def test_a_colleague_who_may_not_see_the_drawer_prints_nothing(self):
        sid = self.close_shift()
        self.staff("cashier2")
        self.printer()
        self.c.post("/api/auth/logout", headers=H)
        self.http_login("cashier2", PW)
        r = self.c.post(f"/api/print/shift-slip/{sid}", headers=H, json={})
        self.assertEqual(r.status_code, 403, r.text)               # another person's count is not his to read
        self.assertEqual(self.sent, [])

    def test_a_shift_that_is_not_this_org_is_not_found(self):
        self.printer()
        r = self.c.post("/api/print/shift-slip/01NOSUCHSHIFT000000000000", headers=H, json={})
        self.assertEqual(r.status_code, 404, r.text)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()

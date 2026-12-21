"""M-022 (receipt settings, from the code review): «صلاحية كل صنف» could not be checked before printing.
The preview's synthetic sale had no lots, and the expiry line is built from the line's lots, so switching
the option on changed nothing on the screen: the owner had to print a real invoice to see it. The preview
now carries lots the way a real sale line does. Synthetic data only."""
import unittest

from app.printing import escpos, service as ps, settings as rs
from tests.test_api import APICase, H

WHEN = "23/11/2026 2:05 م"


class TestPreviewExpiry(APICase):
    def lines(self, **cfg):
        return escpos.receipt_lines("صيدلية", ps.preview_sale(), WHEN, {**rs.DEFAULTS, **cfg})

    def expiry_rows(self, out):
        return [r[1] for r in out if r[0] == "detail" and r[1].startswith("الصلاحية")]

    def test_the_preview_sale_has_lots_on_every_line(self):
        """The defect itself: a line without lots prints no expiry, whatever the option says."""
        for line in ps.preview_sale()["lines"]:
            self.assertTrue(line.get("allocations"), line["item"]["name"])

    def test_the_option_shows_the_lots_expiry_month(self):
        rows = self.expiry_rows(self.lines(show_expiry=True))
        # two lots in the same month are said once (owner 05/12), a second month is added
        self.assertEqual(rows, ["الصلاحية: 05/2027 / 09/2027", "الصلاحية: 11/2027"])

    def test_off_by_default_and_nothing_is_added(self):
        self.assertFalse(rs.DEFAULTS["show_expiry"])
        self.assertEqual(self.expiry_rows(self.lines()), [])

    @unittest.skipUnless(escpos.shaping_available(), "The receipt picture needs libraqm (missing on Windows CI)")
    def test_the_preview_picture_changes_with_the_option(self):
        """Through the real settings call: the toggle reaches the bitmap the owner looks at."""
        self.http_login()

        def png(on):
            r = self.c.put("/api/settings/receipt", json={"show_expiry": on, "preview": True}, headers=H)
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()["png"]

        self.assertNotEqual(png(True), png(False))
        self.assertFalse(self.c.get("/api/settings/receipt", headers=H).json()["show_expiry"])

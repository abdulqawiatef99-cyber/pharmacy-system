"""جزء ج (22/12): the width refusal and the size refusal shared one sentence, so a code too long for the label
was answered with «أوقف بعض الحقول», which cannot make a code narrower. Before this change the same item gave
the same 422 text on a 20 mm roll label (code too wide) and on a 6x40 A4 grid (no room for the bars); now the
width refusal names the width it needs and the control that changes it: the size on a roll, the column count on
an A4 sheet.

The numbers in test_the_named_width_is_the_real_boundary were measured on 47f0551b by stepping bar_module in
0.1 mm at 203 dpi: 12-character internal code 48.0, 13 digits with a bad checksum 37.0, EAN-13 30.0, EAN-8 26.0,
11 digits 34.3, four digits 20.5 mm.
"""
import re
import unittest

from app.core.messages import msg, translate
from app.printing import labels as lb, settings as rs
from tests.test_api import APICase, H

ARABIC = re.compile(r"[\u0600-\u06FF]")
BOUNDARY = {"a6edcfac3505": 48.0, "1234567890123": 37.0, "6221025012340": 30.0,
            "12345678": 26.0, "12345678901": 34.3, "1234": 20.5}


class TestLabelWidthRefusal(APICase):
    def setUp(self):
        super().setUp()
        # a code of a known width: the tail of the item's own random id fits 35 mm once in 230 runs, and the check was red for it
        with self.db.transaction():
            self.db.execute("INSERT INTO item_barcodes (org_id, item_id, barcode) VALUES (?,?,'a6edcfac3505')", (self.ctx.org_id, self.pan))
        self.http_login()

    def labels(self, **params):
        return self.c.get("/labels", params={"items": f"{self.pan}:1", **params})

    def error(self, **params):
        r = self.labels(**params)
        self.assertEqual(r.status_code, 422, r.text)
        return r.json()["error"]

    def test_the_named_width_is_the_real_boundary(self):
        for value, mm in BOUNDARY.items():
            self.assertEqual(lb.bar_min_mm(value), mm, value)
            lb.bar_module(value, mm, 203)                          # the width it names does draw the code
            with self.assertRaises(lb.PrinterError):
                lb.bar_module(value, round(mm - 0.1, 1), 203)       # and 0.1 mm under it does not

    def test_a_code_too_wide_names_the_width_it_needs(self):
        rs.save(self.db, self.ctx, {"label_lang": "browser", "label_size": "20x25"})
        e = self.error()
        need, have = e["details"]["needed_mm"], e["details"]["have_mm"]
        self.assertGreater(need, have)
        self.assertNotEqual(e["message"], msg("print.label_too_small"))
        self.assertIn(f"{need:g}", e["message"])                    # the width the code needs
        self.assertIn(f"{have:g}", e["message"])                    # the width the label gives
        self.assertIn("مقاسًا أعرض", e["message"])                  # the control that changes it on a roll
        self.assertNotIn("أوقف بعض الحقول", e["message"])
        english = translate(e["message"])
        self.assertTrue(english and not ARABIC.search(english), english)

    def test_an_a4_width_refusal_names_the_columns(self):
        rs.save(self.db, self.ctx, {"label_lang": "a4", "label_a4": "6x24"})   # 35.00 mm a cell
        e = self.error()
        self.assertEqual(e["details"]["have_mm"], 35.0)
        self.assertIn("أعمدة أقل", e["message"])
        self.assertIn(f"{e['details']['needed_mm']:g}", e["message"])
        english = translate(e["message"])
        self.assertTrue(english and not ARABIC.search(english), english)

    def test_the_size_refusal_keeps_its_own_sentence(self):
        rs.save(self.db, self.ctx, {"label_lang": "a4", "label_a4": "6x40"})   # 35 x 7.42 mm: no room for bars
        e = self.error()
        self.assertEqual(e["message"], msg("print.label_too_small"))
        self.assertNotIn("needed_mm", e.get("details") or {})

    def test_the_two_causes_do_not_read_the_same(self):
        rs.save(self.db, self.ctx, {"label_lang": "browser", "label_size": "20x25"})
        wide = self.error()["message"]
        rs.save(self.db, self.ctx, {"label_lang": "a4", "label_a4": "6x40"})
        small = self.error()["message"]
        self.assertNotEqual(wide, small)
        self.assertNotIn("أوقف بعض الحقول", wide)
        self.assertIn("أوقف بعض الحقول", small)

    def test_the_preview_path_says_the_same(self):
        # the settings screen previews through label_preview, which had the same collapsed sentence
        rs.save(self.db, self.ctx, {"label_lang": "browser", "label_size": "20x25"})
        r = self.c.post("/api/print/label-preview", json={"label_size": "20x25"}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        e = r.json()["error"]
        self.assertEqual(e["details"]["needed_mm"], 20.5)       # the preview's sample is the 4-digit code 8130
        self.assertIn("20.5", e["message"])
        self.assertIn("مقاسًا أعرض", e["message"])

    def long_item(self, n):
        from app.catalog import service as cat
        return cat.create_item(self.db, self.ctx, {"name_en": f"Long code {n}", "pack_size": 1,
                                                   "public_price": 1000, "code": "X" * n})

    def test_the_max_branch_on_a_roll_names_the_widest_size(self):
        iid = self.long_item(45)                       # needs 138.9 mm: wider than the widest roll size
        rs.save(self.db, self.ctx, {"label_lang": "browser", "label_size": "60x60"})
        e = self.error(items=f"{iid}:1")
        self.assertEqual((e["details"]["needed_mm"], e["details"]["widest_mm"]), (138.9, 110.0))
        self.assertIn("أوسع عرض متاح (110 مم)", e["message"])
        self.assertIn("138.9", e["message"])
        self.assertIn("قصّر كود الصنف", e["message"])

    def test_the_max_branch_on_a4_names_a_cell_and_not_a_size(self):
        iid = self.long_item(75)                       # needs 221.5 mm: wider than a one-column cell
        rs.save(self.db, self.ctx, {"label_lang": "a4", "label_a4": "1x1"})
        e = self.error(items=f"{iid}:1")
        self.assertEqual((e["details"]["needed_mm"], e["details"]["widest_mm"]), (221.5, 210.0))
        self.assertIn("أوسع عرض متاح (210 مم)", e["message"])   # a cell width, not «أوسع مقاس»
        self.assertNotIn("مقاس", e["message"])
        self.assertNotIn("أعمدة أقل", e["message"])

    def test_the_direct_print_path_says_the_same(self):
        from app.core.errors import ValidationFailed
        from app.printing.service import print_labels
        iid = self.long_item(30)                       # needs 97.6 mm: fits a 110 mm roll, not this 60 mm one
        rs.save(self.db, self.ctx, {"label_lang": "tspl", "label_target": "win:Xprinter XP-235B", "label_size": "60x60"})
        with self.assertRaises(ValidationFailed) as caught:
            print_labels(self.db, self.ctx, [(iid, 1)])
        self.assertEqual(caught.exception.code, "label_too_small")
        self.assertIn("يحتاج 97.6 مم", caught.exception.message)
        self.assertIn("مقاسًا أعرض", caught.exception.message)

    def test_the_browser_page_in_driver_mode_names_its_own_size(self):
        """Independent review of #908: with the printer off the screen opens the browser page, drawn on the saved size,
        and its refusal said «Windows' paper» of 38 mm for a paper of 60."""
        iid = self.long_item(12)
        rs.save(self.db, self.ctx, {"label_lang": "driver", "label_target": "win:Xprinter XP-235B", "label_size": "38x25"})
        e = self.error(items=f"{iid}:1")
        self.assertNotIn("ويندوز", e["message"])
        self.assertIn("38 مم", e["message"])

    def test_windows_paper_is_never_said_equal_to_what_the_code_needs(self):
        from app.printing import labels as lb
        from app.printing.service import label_refusal
        err = lb.PrinterError("wide")
        for need, have, said in ((23.5, 23.453, "23.4"), (48.0, 38.04, "38"), (24.0, 24.0 - 1e-9, "24")):
            err.needed_mm, err.have_mm = need, have
            self.assertIn(f"{said} مم", label_refusal(err, 60.0, "driver").message)

    def test_every_new_key_translates(self):
        for key in ("print.label_code_too_wide", "print.label_code_too_wide_a4", "print.label_code_too_wide_max",
                    "print.label_code_too_wide_driver"):
            ar = msg(key).format(need="48", have="35", widest="110")
            english = translate(ar)
            self.assertTrue(english, key)
            self.assertFalse(ARABIC.search(english), key)


if __name__ == "__main__":
    unittest.main()

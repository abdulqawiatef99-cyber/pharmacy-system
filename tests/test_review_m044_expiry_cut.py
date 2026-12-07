"""Review full-2026-12-04, M-044 (P2): the expiry report cut both lists at 500 lots and had one flag for both,
so the screen could not say which list was cut. The report now names the cut list. Fails on develop 3670561."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.inventory import service as inv
from app.reports import service as rep
from tests.helpers import DBTestCase

ROOT = Path(__file__).resolve().parents[1]


class TestExpiryCut(DBTestCase):
    def stock(self, item, batch_no, expiry, qty=1):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, batch_no, expiry)
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("1"))

    def build(self, expired, near):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg", "pack_size": 1, "public_price": 100})
        today = date.today()
        # the window is the owner's months now (6 by default), so the near lots sit inside the same cutoff the
        # report uses instead of a fixed 180 days
        horizon = (rep.expiry_cutoff(today, rep.stock_report(self.db, self.ctx)["expiry_months"]) - today).days
        for n in range(expired):
            self.stock(item, f"E{n}", (today - timedelta(days=10 + n)).isoformat())
        for n in range(near):
            self.stock(item, f"N{n}", (today + timedelta(days=1 + n % (horizon - 1))).isoformat())
        return rep.stock_report(self.db, self.ctx)

    def test_only_the_expired_list_cut_is_named(self):
        s = self.build(rep.EXPIRY_ROWS + 1, 3)
        self.assertTrue(s["expiring_truncated"])
        self.assertEqual(s["expiry_cut"], ["expired"])

    def test_both_lists_cut_are_named(self):
        s = self.build(rep.EXPIRY_ROWS + 1, rep.EXPIRY_ROWS + 1)
        self.assertEqual(s["expiry_cut"], ["expired", "near_expiry"])

    def test_only_the_near_expiry_list_cut_is_named(self):
        s = self.build(2, rep.EXPIRY_ROWS + 1)
        self.assertEqual(s["expiry_cut"], ["near_expiry"])
        self.assertTrue(s["expiring_truncated"])

    def test_the_screen_and_the_file_name_the_cut(self):
        # the screen shows a badge per cut list and the exported file carries a note sheet (M-044)
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        for ar in ("قايمة المنتهي مقطوعة: أول ٥٠٠ فقط", "قايمة قريب الانتهاء مقطوعة: أول ٥٠٠ فقط"):
            self.assertIn(ar, js)
            self.assertIn(f'"{ar}":', en)
        self.assertIn("cutNotes.length ? [{ name: \"ملاحظة\"", js)     # the export says it too
        self.assertNotIn("القايمة طويلة ومش ظاهر كلها", js)             # the vague old badge is gone
        self.assertNotIn('${s.expiring_truncated ? "+" : ""}', js)      # and so is the plus sign

    def test_nothing_cut_is_named(self):
        s = self.build(2, 2)
        self.assertEqual((s["expiring_truncated"], s["expiry_cut"]), (False, []))

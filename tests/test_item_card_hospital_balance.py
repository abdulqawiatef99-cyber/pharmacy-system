"""Owner 07/12/2026: the item card's movement report shows the Hikma hospital's store on its own line.

The card's «الرصيد» counts the pharmacy's lots only (card.py: coalesce(b.owner,'pharmacy')='pharmacy'), but the
movement report below it filtered by branch alone, so a hospital opening of 2 units made the same item read
5 packs above and 7 packs below. Now every hospital movement stays in the list, marked «مخزن المستشفى» and
carrying the hospital's own running balance, while «رصيد أول المدة» and «الرصيد آخر المدة» are the pharmacy's
alone — the same number as the card's «الرصيد» — and the hospital's closing balance has its own line.

Display only: nothing here writes stock, money or a movement. Synthetic data only.
"""
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import card
from app.catalog import service as cat
from app.inventory import service as inv
from app.sales.service import local_today
from tests.helpers import today
from tests.test_api import APICase, H
from tests.test_hospital_store import Base as HospitalBase

APP_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"
T = local_today()
EXP = (T + timedelta(days=300)).isoformat()


class Base(HospitalBase):
    """SalesCase's item with 13 pharmacy units (3 old + 10 new lots), the hospital store on, and 4 hospital units
    of the same item when a test asks for them."""

    def setUp(self):
        super().setUp()
        self.on()

    def moves(self, **kw):
        return card.movements(self.db, self.ctx, self.pan, today(), today(), **kw)

    def load_hospital(self, units=4):
        return self.load(units=units)

    def pharmacy_units(self):
        return card.card(self.db, self.ctx, self.pan)["stock_qty"]

    def hospital_units(self):
        return card.card(self.db, self.ctx, self.pan)["hospital_qty"]


class TestTheReportCountsThePharmacyAlone(Base):
    def test_the_closing_balance_is_the_same_number_the_card_shows_above(self):
        self.load_hospital(units=4)                       # HK- lot: +4 the pharmacy never had
        self.assertEqual((self.pharmacy_units(), self.hospital_units()), (13, 4))
        m = self.moves()
        self.assertEqual((m["opening"], m["closing"]), (0, 13))     # was 17 before the fix: the hospital's 4 added in
        self.assertEqual(m["closing"], self.pharmacy_units())       # the two screens agree on the same item
        self.assertEqual((m["hospital"]["opening"], m["hospital"]["closing"], m["hospital"]["rows"]), (0, 4, 1))

    def test_the_hospital_movement_is_marked_and_keeps_its_own_balance(self):
        self.load_hospital(units=4)
        rows = self.moves()["rows"]
        self.assertEqual([r["store"] for r in rows], ["pharmacy", "pharmacy", "hospital"])
        hosp = rows[-1]
        self.assertEqual((hosp["label"], hosp["movement_type"]), ("رصيد افتتاحي", "opening"))
        self.assertEqual((hosp["qty_delta"], hosp["balance_before"], hosp["balance"]), (4, 0, 4))
        self.assertEqual((hosp["statement"], hosp["doc_no"]), ("رصيد افتتاحي", None))
        # the pharmacy rows still chain the pharmacy's own balance, untouched by the hospital's row
        self.assertEqual([(r["balance_before"], r["balance"]) for r in rows[:2]], [(0, 3), (3, 13)])

    def test_the_pharmacy_totals_leave_the_hospital_out(self):
        self.load_hospital(units=4)
        m = self.moves()
        self.assertEqual({t["type"]: t["qty"] for t in m["totals"]}, {"purchase": 13})
        # the type list still counts every row, the hospital's included: the filter can show them
        self.assertEqual({t["type"]: t["count"] for t in m["types"]}, {"purchase": 2, "opening": 1})

    def test_the_filter_shows_the_hospital_row_and_leaves_the_closing_alone(self):
        self.load_hospital(units=4)
        m = self.moves(move_type="opening")
        self.assertEqual([r["store"] for r in m["rows"]], ["hospital"])
        self.assertEqual(m["closing"], 13)                # the item's balance, not the shown total
        self.assertEqual(m["totals"], [])                 # no pharmacy movement of that type in the period
        self.assertEqual(m["hospital"]["closing"], 4)     # its own line still says where the hospital stands

    def test_an_item_with_no_hospital_stock_keeps_every_number(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Amixana 500mg", "pack_size": 2,
                                                   "public_price": 3000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, "A1", EXP)
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=6, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("10"))
        m = card.movements(self.db, self.ctx, item, today(), today())
        self.assertEqual((m["opening"], m["closing"]), (0, 6))
        self.assertEqual([r["store"] for r in m["rows"]], ["pharmacy"])
        self.assertEqual({t["type"]: t["qty"] for t in m["totals"]}, {"purchase": 6})
        self.assertEqual((m["hospital"]["closing"], m["hospital"]["rows"]), (0, 0))

    def test_a_sale_from_the_hospital_store_is_marked_and_leaves_the_pharmacy_balance_alone(self):
        self.load_hospital(units=4)
        sid, d = self.hospital_sale(units=2)
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        m = self.moves()
        sale = next(r for r in m["rows"] if r["movement_type"] == "sale")
        self.assertEqual(sale["store"], "hospital")
        self.assertEqual(sale["qty_delta"], -2)
        self.assertEqual(m["closing"], 13)                              # the pharmacy's own stock: not sold from
        self.assertEqual((m["hospital"]["closing"], m["hospital"]["moved"]), (2, 2))    # +4 loaded, -2 sold

    def test_the_report_writes_nothing(self):
        self.load_hospital(units=4)
        before = self.db.one("SELECT count(*) n, coalesce(sum(qty_delta),0) q FROM stock_movements"
                             " WHERE org_id=?", (self.ctx.org_id,))
        card.card(self.db, self.ctx, self.pan)
        self.moves()
        after = self.db.one("SELECT count(*) n, coalesce(sum(qty_delta),0) q FROM stock_movements"
                            " WHERE org_id=?", (self.ctx.org_id,))
        self.assertEqual((after["n"], after["q"]), (before["n"], before["q"]))


class TestTheRoute(APICase):
    def test_the_route_returns_the_store_of_every_row_and_the_hospital_line(self):
        from app.inventory import hospital_store as hs
        self.http_login()
        hs.set_enabled(self.db, self.ctx, True)
        hs.post_opening(self.db, self.ctx, [{"item_id": self.pan, "units": 2, "expiry_date": EXP,
                                            "batch_no": "H1", "unit_cost": "12"}], hs.new_ref())
        d = today()
        r = self.c.get(f"/api/items/{self.pan}/movements?from={d}&to={d}", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual([x["store"] for x in body["rows"]], ["hospital"])
        self.assertEqual(body["hospital"]["closing"], 2)
        self.assertEqual(body["closing"], 0)


class TestTheScreen(unittest.TestCase):
    """The screen itself, read from app.js: the hospital mark on the row and its own line under the table."""

    def setUp(self):
        self.js = APP_JS.read_text(encoding="utf-8")

    def test_the_movement_cell_marks_the_hospital_store(self):
        self.assertIn('${esc(r.label)}${r.store === "hospital" ? ` <span class="badge b-info">مخزن المستشفى</span>` : ""}', self.js)

    def test_the_hospital_line_sits_under_the_table(self):
        self.assertIn("مخزن المستشفى: ${esc(q(mv.hospital.closing))}", self.js)
        self.assertIn("رصيد مخزن مستشفى الحكمة آخر المدة لوحده", self.js)

    def test_the_export_says_which_store_a_row_belongs_to(self):
        self.assertIn('r.store === "hospital" ? `${r.label} (مخزن المستشفى)` : r.label', self.js)


if __name__ == "__main__":
    unittest.main()

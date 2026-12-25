"""A box under a confirmed recall is not «موجود» (24/12/2026). The till refuses it and says why, but the search, the item's card, a purchase line and the
similar items counted it as there to sell: the seller said it was in the shop, and a recalled item was offered in place of another. What is held stays
whole, with its recalled part said beside the expired one. One rule, the till's own. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from app.catalog import alternatives, card, service as cat
from app.inventory import service as inv
from app.purchasing.service import Purchasing
from app.recalls.service import Recalls
from app.sales.service import Sales, local_today
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase


class Shelf(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.day = local_today()
        self.item = self.make("Zanorix 5mg 10 tab", ("GOOD", 400, 30), ("CALLED", 200, 20), ("PAST", -40, 10))
        self.twin = self.make("Zanotwin 5mg 10 tab", ("T1", 300, 10))

    def make(self, name, *lots):
        item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 10, "public_price": 5000, "active_ingredient": "zanorix", "strength": "5mg", "dosage_form": "tab"})
        for no, days, units in lots:
            self.lot(item, no, days, units)
        return item

    def lot(self, item, no, days, units):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, no, self.date(days), public_price=5000)
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=units, batch_id=b, movement_type="purchase", unit_cost=Decimal("3"))

    def date(self, days):
        return (self.day + timedelta(days=days)).isoformat()

    def recall(self, *batches, status="confirmed"):
        r = Recalls(self.db)
        r.add_notice(self.ctx, title="نشرة تجربة", items=[{"product_name": "Zanorix 5mg 10 tab", "batch_numbers": list(batches), "action": "recall"}])
        for m in self.db.all("SELECT id FROM recall_matches WHERE status='pending'") if status else ():
            r.decide(self.ctx, m["id"], status, "كلام" if status == "not_ours" else None)

    def places(self) -> dict:
        p = Purchasing(self.db, self.s)
        i = p.create_manual(self.ctx)
        p.add_line(self.ctx, i, {"item_id": self.item, "qty": 1, "unit_net_price": 3000, "public_price": 5000}, None)
        return {"the till": self.till(), "the search": self.search()["stock_qty"], "the card": card.card(self.db, self.ctx, self.item)["stock_qty"],
                "a purchase line": p.get(self.ctx, i)["lines"][0]["stock_qty"], "the similar items": alternatives.rank(self.db, self.ctx, [{"id": self.item}])[0]["stock_qty"]}

    def till(self):
        return Sales(self.db)._held(self.ctx, self.ctx.branch_id, self.item)[0]

    def search(self, **more):
        return next(r for r in self.c.get("/api/items", params={"q": "zanorix 5mg", **more}).json() if r["id"] == self.item)


class TestTheSameEverywhere(Shelf):
    def test_until_somebody_confirms_it_nothing_changes(self):
        self.recall("CALLED", status=None)
        self.assertEqual(set(self.places().values()), {50})
        self.recall("GOOD", status="not_ours")
        self.assertEqual(set(self.places().values()), {50})

    def test_a_confirmed_recall_is_out_of_every_figure_of_what_can_be_sold(self):
        self.assertEqual(self.search()["nearest_expiry"], self.date(200))
        self.recall("CALLED")
        self.assertEqual(self.places(), dict.fromkeys(self.places(), 30))
        found, held = self.search(), card.card(self.db, self.ctx, self.item)
        for r in (found, held):
            self.assertEqual((r["recalled_qty"], r["expired_qty"], r["on_hand_qty"]), (20, 10, 60))            # what is held stays whole, each part said once
        self.assertEqual((found["nearest_expiry"], alternatives.rank(self.db, self.ctx, [{"id": self.item}])[0]["next_expiry"]), (self.date(400), self.date(400)))

    def test_a_lot_past_its_date_too_is_counted_once(self):
        self.recall("CALLED", "PAST")
        self.assertEqual((self.search()["recalled_qty"], self.search()["expired_qty"], self.search()["stock_qty"]), (20, 10, 30))

    def test_what_came_in_after_it_was_handled_is_held_as_the_till_holds_it(self):
        self.recall("CALLED")
        Recalls(self.db).decide(self.ctx, self.db.one("SELECT id FROM recall_matches")["id"], "handled", "رجعت للمورد")
        self.lot(self.item, "CALLED", 200, 10)
        self.assertEqual(self.places(), dict.fromkeys(self.places(), self.till()))

    def test_with_nothing_else_left_it_is_not_there_and_its_twin_is_offered_first(self):
        self.recall("CALLED", "GOOD")
        self.assertEqual(set(self.places().values()), {0})
        asked = self.c.get("/api/items", params={"q": "zanorix 5mg", "stock": "first", "meta": "1"}).json()
        self.assertNotIn(self.item, [r["id"] for r in asked["items"]])                                    # never among what Enter can sell
        self.assertEqual((asked["gone"]["id"], asked["gone"]["recalled_qty"]), (self.item, 50))
        rows = alternatives.rank(self.db, self.ctx, [{"id": i, "public_price": 5000, "pack_size": 10} for i in (self.item, self.twin)])
        self.assertEqual([r["id"] for r in rows], [self.twin, self.item])

    def test_a_pharmacy_with_no_recall_asks_nothing_more(self):
        with mock.patch.object(Sales, "_stock_many", side_effect=AssertionError("asked")):
            self.assertEqual(self.search()["recalled_qty"], 0)

    def test_another_pharmacys_notice_is_not_ours(self):
        self.recall("CALLED")
        other = self.second_tenant()[1]
        from app.recalls.service import held_back
        self.assertEqual(held_back(self.db, other, other.branch_id, [self.item]), {})


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const words = async (s) => (await p.locator(s).first().innerText()).replace(/\s+/g, ' ').trim(), out = {};
  await p.goto(base + '/#/items'); await p.fill('#q', 'zanorix'); const row = p.locator('#itemsBody tr.clickable', { hasText: 'موقوفة' }); await row.waitFor(); out.list = (await row.innerText()).replace(/\s+/g, ' ');
  await p.goto(base + '/#/items/' + item); await p.waitForSelector('.totals .b-err'); out.card = await words('.totals');
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.fill('#posQ', 'zanorix'); await p.waitForSelector('#posRes .expired-said'); out.sale = await words('#posRes .res');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestItIsSaid(Shelf):
    def test_the_list_the_card_and_the_sale_say_it(self):
        self.recall("CALLED")
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.item)
        self.assertRegex(out["list"], r"منها 2 علبة موقوفة بسحب")
        self.assertRegex(out["card"], r"منها 2 علبة موقوفة بسحب — للبيع 3 علبة")
        self.assertRegex(out["sale"], r"رصيد: 3 علبة .*2 علبة موقوفة بسحب رسمي لا تُباع")


if __name__ == "__main__":
    import unittest
    unittest.main()

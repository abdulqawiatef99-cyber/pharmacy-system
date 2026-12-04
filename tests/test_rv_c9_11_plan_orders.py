"""Review c-purchasing items 9-11 (synthetic data only): the purchases tool's order tracking.

9)  the same order recorded twice by two quick presses (no request key) is recorded once;
10) an order line is cleared by another supplier's invoice for the item (its own supplier's first);
11) a sent line older than SENT_DAYS is no longer on order but is listed under ask-about, never silently gone."""
from datetime import datetime, timedelta, timezone

from app.catalog import service as cat
from app.procurement import purchase_plan as pp
from tests.test_api import APICase, H
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase


class TestSameOrderTwice(PlanBase):
    def setUp(self):
        super().setUp()
        self.it = self.item("Twice Tab", pack_size=2)
        self.months(self.it, {m: 60 for m in MONTHS12})
        self.t = datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)

    def order(self, packs=5, at=None, sup=None):
        return pp.create_order(self.db, self.ctx, supplier_id=sup or self.s1,
                               lines=[{"item_id": self.it, "packs": packs}], now=at or self.t)

    def test_two_quick_presses_record_one_order(self):
        a = self.order()
        b = self.order(at=self.t + timedelta(seconds=3))
        self.assertEqual(b["id"], a["id"])
        self.assertTrue(b["already_recorded"])
        self.assertEqual(len(pp.list_orders(self.db, self.ctx)), 1)
        self.assertEqual(self.rows()[self.it]["on_order"], 10)              # 5 packs x 2, not 20
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='purchase_order.create'")["n"], 1)

    def test_a_different_or_later_order_is_recorded(self):
        self.order()
        self.order(packs=6, at=self.t + timedelta(seconds=3))                       # other quantity
        self.order(sup=self.s2, at=self.t + timedelta(seconds=4))                   # other supplier
        self.order(at=self.t + timedelta(seconds=pp.SAME_ORDER_SECONDS + 5))        # same order, later on purpose
        self.assertEqual(len(pp.list_orders(self.db, self.ctx)), 4)

    def test_a_ticked_order_is_not_reused(self):
        a = self.order()
        pp.set_line(self.db, self.ctx, a["id"], self.it, status="na", now=self.t)
        b = self.order(at=self.t + timedelta(seconds=3))
        self.assertNotEqual(b["id"], a["id"])


class TestSameOrderTwiceAPI(APICase):
    def test_two_posts_without_a_request_key_record_once(self):
        self.http_login()
        s = cat.create_supplier(self.db, self.ctx, name="مورد هـ")
        for _ in range(2):
            r = self.c.post("/api/procurement/orders", json={"supplier_id": s, "lines": [{"item_id": self.pan, "packs": 5}]},
                            headers=H)
            self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(pp.list_orders(self.db, self.ctx)), 1)
        self.assertTrue(r.json()["already_recorded"])


class TestCoverageByItem(PlanBase):
    def setUp(self):
        super().setUp()
        self.it = self.item("Cover Tab", pack_size=2)
        self.months(self.it, {m: 60 for m in MONTHS12})

    def sent(self, sup, packs, days):
        return pp.create_order(self.db, self.ctx, supplier_id=sup, lines=[{"item_id": self.it, "packs": packs}],
                               now=TODAY - timedelta(days=days))

    def test_another_suppliers_invoice_clears_the_sent_line(self):
        self.sent(self.s1, 5, 3)
        self.buy(self.it, self.s2, qty=5, days_ago=1)                      # came on supplier B's invoice
        self.assertEqual(self.rows()[self.it]["on_order"], 0)

    def test_the_own_suppliers_invoice_is_used_first(self):
        self.sent(self.s1, 5, 3)                                            # older order from A
        self.sent(self.s2, 5, 2)                                            # newer order from B
        self.buy(self.it, self.s2, qty=5, days_ago=1)                      # B's goods: B's order, not A's
        r = self.rows()[self.it]
        self.assertEqual(r["on_order"], 10)                                 # A's 5 packs still coming
        self.buy(self.it, self.s2, qty=5, days_ago=0)                      # more on B's invoice: clears A's too
        self.assertEqual(self.rows()[self.it]["on_order"], 0)

    def test_one_invoice_never_clears_two_lines(self):
        self.sent(self.s1, 5, 3)
        self.sent(self.s2, 5, 2)
        self.buy(self.it, self.s2, qty=7, days_ago=1)                      # 5 for B, 2 left for A
        self.assertEqual(self.rows()[self.it]["on_order"], 6)               # A: 3 packs x 2

    def test_partial_line_cleared_by_another_suppliers_invoice(self):
        o = self.sent(self.s1, 5, 3)
        pp.set_line(self.db, self.ctx, o["id"], self.it, status="partial", got=3, now=TODAY - timedelta(days=2))
        self.assertEqual(self.rows()[self.it]["arrived"], 6)
        self.buy(self.it, self.s2, qty=3, days_ago=1)                      # the 3 that came, on B's invoice
        r = self.rows()[self.it]
        self.assertEqual((r["arrived"], r["on_order"]), (0, 0))


class TestOldSentShown(PlanBase):
    def setUp(self):
        super().setUp()
        self.it = self.item("Old Sent Tab", pack_size=2)
        self.months(self.it, {m: 60 for m in MONTHS12})

    def test_an_old_sent_line_is_listed_not_silently_dropped(self):
        pp.create_order(self.db, self.ctx, supplier_id=self.s1, lines=[{"item_id": self.it, "packs": 5}],
                        now=TODAY - timedelta(days=pp.SENT_DAYS + 1))
        out = self.plan()
        row = {r["item_id"]: r for r in out["rows"]}[self.it]
        self.assertEqual(row["on_order"], 0)                                # the 14 days are unchanged
        old = [a for a in out["ask_about"] if a["why"] == "old_sent"]
        self.assertEqual([(a["item_id"], a["missing_packs"], a["supplier"]) for a in old], [(self.it, 5, "مورد أ")])
        self.assertTrue(any("طلبية قديمة" in x for x in row["reasons"]))

    def test_a_recent_or_invoiced_sent_line_is_not_listed(self):
        pp.create_order(self.db, self.ctx, supplier_id=self.s1, lines=[{"item_id": self.it, "packs": 5}],
                        now=TODAY - timedelta(days=pp.SENT_DAYS + 3))
        self.buy(self.it, self.s2, qty=5, days_ago=pp.SENT_DAYS + 1)        # it came (on another supplier's invoice)
        pp.create_order(self.db, self.ctx, supplier_id=self.s1, lines=[{"item_id": self.it, "packs": 1}],
                        now=TODAY - timedelta(days=1))
        self.assertEqual([a for a in self.plan()["ask_about"] if a["why"] == "old_sent"], [])

    def test_the_screen_shows_it(self):
        from pathlib import Path
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        self.assertIn('a.why === "old_sent"', js)
        self.assertIn("already_recorded", js)

"""Plan item 11 = full review 15/12/2026 (purchasing and stock), findings N1 + N9. Synthetic data only.

N1, behind the owner's switch (off by default, manager 16/12/2026: new purchase behaviour ships off until the owner
tries it): with the switch on, a real discount above the ceiling (60% unless the owner sets another) or a net price
of 0 never wins the purchases plan or the order cost. Such a quote stays on the screen, is never the best supplier
and never «أرخص», the row says «خصم غير منطقي — راجع» with its invoice and date, and the line goes to the plan's
discount check list. Each quote is judged on its own: there is no rule against the other suppliers.
Always, switch or not: archive lines with a net price of 0 or less are skipped like a quantity of 0, and an archive
line saved without a list price has no discount (N9: it was measured against today's price).
The first three tests are the review's probes (N1ImplausibleDiscount x2, N1Archive)."""
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import timedelta

from app.catalog import service as catalog
from app.core.errors import Forbidden, ValidationFailed
from app.procurement import purchase_plan as pp
from tests.test_procurement_estock_quotes import ArchiveBase
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase

ODD = "خصم غير منطقي — راجع"


def _dmy(days_ago: int) -> str:
    d = TODAY - timedelta(days=days_ago)
    return f"{d.day:02d}/{d.month:02d}/{d.year}"


class N1ImplausibleDiscount(PlanBase):
    """With the owner's switch on (60%)."""
    def setUp(self):
        super().setUp()
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)
        self.it = self.item("Probe 40 Tab", public_price=10000)
        self.months(self.it, {m: 30 for m in MONTHS12})
        self.buy(self.it, self.s1, public=10000, net=7500, qty=10, days_ago=5)        # usual: 25%

    def row(self, ctx=None):
        return {r["item_id"]: r for r in self.plan(ctx=ctx)["rows"]}[self.it]

    def side(self, row):
        return {s["supplier_id"]: s["implausible"] for s in row["suppliers"]}

    # ---- the review's probes
    def test_one_percent_net_does_not_win(self):
        self.buy(self.it, self.s2, public=10000, net=100, qty=1, days_ago=40)         # a slip: 99%
        row = self.row()
        self.assertNotEqual(row["best"]["supplier_id"], self.s2)

    def test_no_fake_saving_in_order_cost(self):
        self.buy(self.it, self.s2, public=10000, net=100, qty=1, days_ago=40)
        out = pp.order_cost(self.db, self.ctx, [{"supplier_id": self.s1, "lines": [{"item_id": self.it, "packs": 10}]}],
                            today=TODAY)
        self.assertIsNone(out["groups"][0]["items"][0]["cheaper"])                    # develop: diff 74000 (740.00)

    # ---- the flag, the check list, the invoice and the date
    def test_the_slip_is_flagged_with_its_invoice_and_date(self):
        inv = self.buy(self.it, self.s2, public=10000, net=100, qty=1, days_ago=40)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_no='SYN-77' WHERE id=?", (inv,))
        out = self.plan()
        row = {r["item_id"]: r for r in out["rows"]}[self.it]
        self.assertEqual(row["best"]["supplier_id"], self.s1)
        self.assertTrue(row["implausible_discount"])
        self.assertEqual(self.side(row), {self.s1: None, self.s2: "ceiling"})
        (check,) = out["check_discounts"]
        self.assertEqual((check["item_id"], check["supplier_id"], check["why"], check["discount_bp"], check["source"],
                          check["invoice_no"], check["inv"], check["date"]),
                         (self.it, self.s2, "ceiling", 9900, "program", "SYN-77", inv,
                          (TODAY - timedelta(days=40)).isoformat()))
        for text in (check["text"], next(x for x in row["reasons"] if ODD in x)):
            self.assertIn(ODD, text)
            self.assertIn("مورد ب", text)
            self.assertIn("99.00%", text)
            self.assertIn("60.00%", text)                                            # the ceiling it went over
            self.assertIn("SYN-77", text)
            self.assertIn(_dmy(40), text)
        self.assertEqual(out["discount_ceiling_bp"], 6000)

    def test_a_net_price_of_zero_is_never_the_best(self):
        self.buy(self.it, self.s2, public=10000, net=0, qty=5, days_ago=3)            # goods typed in at 0.00
        row = self.row()
        self.assertEqual(row["best"]["supplier_id"], self.s1)
        self.assertEqual(self.side(row)[self.s2], "zero_price")

    # ---- the ceiling is the owner's setting
    def test_the_ceiling_is_60_percent_unless_the_owner_sets_another(self):
        self.assertEqual(pp.ceiling_setting(self.db, self.ctx.org_id), {"enabled": True, "bp": 6000})
        self.buy(self.it, self.s1, public=10000, net=3500, qty=10, days_ago=1)        # 65% from the only supplier
        row = self.row()
        self.assertIsNone(row["best"])                                                 # not recommended unchecked
        self.assertEqual(self.side(row), {self.s1: "ceiling"})
        self.assertEqual(pp.set_discount_ceiling(self.db, self.ctx, enabled=True, bp=7000), {"enabled": True, "bp": 7000})
        self.assertEqual(pp.discount_ceiling(self.db, self.ctx.org_id), 7000)
        row = self.row()
        self.assertEqual((row["best"]["supplier_id"], row["best"]["discount_bp"]), (self.s1, 6500))
        self.assertFalse(row["implausible_discount"])
        a = self.db.all("SELECT before_json, after_json FROM audit_log WHERE action='settings.purchase_discount_ceiling'"
                        " ORDER BY seq")
        self.assertEqual(len(a), 2)                                                    # on (setUp), then 70%
        self.assertIn('"enabled": false', a[0]["before_json"])
        self.assertIn("6000", a[1]["before_json"])
        self.assertIn("7000", a[1]["after_json"])

    def test_the_switch_is_the_owner_s_and_refuses_impossible_values(self):
        for bad in (0, 99, 10001, -6000, "abc", "", 55.5, True):
            with self.subTest(bp=bad), self.assertRaises(ValidationFailed):
                pp.set_discount_ceiling(self.db, self.ctx, enabled=True, bp=bad)
        for bad in (None, 1, 0, "on", "true"):
            with self.subTest(enabled=bad), self.assertRaises(ValidationFailed):
                pp.set_discount_ceiling(self.db, self.ctx, enabled=bad)
        manager = replace(self.ctx, role_code="manager")                               # settings.manage, not the owner
        staff = replace(self.ctx, permissions=self.ctx.permissions - {"settings.manage"})
        for who in (manager, staff):
            with self.subTest(who=who.role_code), self.assertRaises(Forbidden):
                pp.set_discount_ceiling(self.db, who, enabled=False)
        self.assertEqual(pp.ceiling_setting(self.db, self.ctx.org_id), {"enabled": True, "bp": 6000})
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='settings.purchase_discount_ceiling'")
                         ["n"], 1)                                                     # setUp's only
        for damaged in ("abc", "[1]", '{"enabled": "yes", "bp": 7000}', '{"enabled": true, "bp": 50}'):
            with self.db.transaction():
                self.db.execute("UPDATE org_settings SET value=? WHERE org_id=? AND key=?",
                                (damaged, self.ctx.org_id, pp.DISCOUNT_CEILING_KEY))
            with self.subTest(damaged=damaged):
                got = pp.ceiling_setting(self.db, self.ctx.org_id)
                self.assertEqual(got["bp"], 7000 if "7000" in damaged else 6000)
                self.assertEqual(got["enabled"], damaged == '{"enabled": true, "bp": 50}')   # only a real true is on

    # ---- nothing for whoever may not read costs
    def test_staff_without_costs_read_learn_nothing_from_the_check(self):
        self.buy(self.it, self.s2, public=10000, net=100, qty=1, days_ago=40)
        staff = replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"})
        out = self.plan(ctx=staff)
        row = {r["item_id"]: r for r in out["rows"]}[self.it]
        self.assertFalse(row["implausible_discount"])
        self.assertEqual(out["check_discounts"], [])
        self.assertIsNone(out["discount_ceiling_bp"])
        self.assertTrue(all(s["implausible"] is None for s in row["suppliers"]))
        self.assertFalse([x for x in row["reasons"] if ODD in x])

    # ---- the downward flags no longer compare with a slip
    def test_a_slip_on_the_last_purchase_does_not_say_below_last(self):
        self.buy(self.it, self.s2, public=10000, net=100, qty=1, days_ago=1)          # the newest purchase: a slip
        row = self.row()
        self.assertEqual(row["last"]["supplier_id"], self.s2)
        self.assertEqual(row["best"]["supplier_id"], self.s1)
        self.assertNotIn("below_last", row["flags"])

    def test_a_slip_on_the_previous_invoice_does_not_say_below_last(self):
        self.buy(self.it, self.s1, public=10000, net=100, qty=1, days_ago=30)         # the same supplier, before
        row = self.row()
        self.assertEqual((row["best"]["discount_bp"], row["best"]["prev_bp"]), (2500, 9900))   # shown as recorded
        self.assertNotIn("below_last", row["flags"])

    # ---- order cost: the price nobody believes is not a price
    def test_order_cost_counts_an_implausible_price_as_unknown(self):
        self.buy(self.it, self.s2, public=10000, net=100, qty=1, days_ago=40)
        out = pp.order_cost(self.db, self.ctx, [{"supplier_id": self.s2, "lines": [{"item_id": self.it, "packs": 10}]}],
                            today=TODAY)
        line = out["groups"][0]["items"][0]
        self.assertEqual((line["cost"], line["cheaper"], out["total"], out["unknown"]), (None, None, 0, 1))
        self.assertEqual((line["implausible"]["why"], line["implausible"]["bp"]), ("ceiling", 9900))
        self.assertIn(ODD, line["implausible"]["text"])

    def test_order_cost_still_names_a_real_cheaper_supplier(self):
        self.buy(self.it, self.s2, public=10000, net=7000, qty=10, days_ago=3)        # 30%: a real offer
        out = pp.order_cost(self.db, self.ctx, [{"supplier_id": self.s1, "lines": [{"item_id": self.it, "packs": 10}]}],
                            today=TODAY)
        line = out["groups"][0]["items"][0]
        self.assertEqual((line["cost"], line["implausible"]), (75000, None))
        self.assertEqual((line["cheaper"]["supplier"], line["cheaper"]["diff"]), ("مورد ب", 5000))


class CeilingSwitchOffByDefault(PlanBase):
    """Manager 16/12/2026 (OWNER_RULES §6: new purchase behaviour ships off until the owner tries it): while the switch
    is off nothing is judged against the ceiling, and the plan and the order cost rank discounts as before."""
    def setUp(self):
        super().setUp()
        self.it = self.item("Probe Switch", public_price=10000)
        self.months(self.it, {m: 30 for m in MONTHS12})
        self.buy(self.it, self.s1, public=10000, net=7500, qty=10, days_ago=5)         # 25%
        self.buy(self.it, self.s2, public=10000, net=100, qty=1, days_ago=40)          # 99%

    def marks(self):
        out = self.plan()
        row = {r["item_id"]: r for r in out["rows"]}[self.it]
        return out, row, {s["supplier_id"]: s["implausible"] for s in row["suppliers"]}

    def test_off_by_default_nothing_is_marked(self):
        self.assertEqual(pp.ceiling_setting(self.db, self.ctx.org_id), {"enabled": False, "bp": 6000})
        self.assertIsNone(pp.discount_ceiling(self.db, self.ctx.org_id))
        out, row, marks = self.marks()
        self.assertEqual(marks, {self.s1: None, self.s2: None})
        self.assertEqual((row["implausible_discount"], out["check_discounts"], out["discount_ceiling_bp"]), (False, [], None))
        self.assertFalse([x for x in row["reasons"] if ODD in x])
        self.assertEqual(row["best"]["supplier_id"], self.s2)                          # the highest discount, as before
        line = pp.order_cost(self.db, self.ctx, [{"supplier_id": self.s1, "lines": [{"item_id": self.it, "packs": 10}]}],
                             today=TODAY)["groups"][0]["items"][0]
        self.assertEqual((line["cost"], line["implausible"], line["cheaper"]["diff"]), (75000, None, 74000))

    def test_switched_off_again_the_marks_go_and_the_ceiling_stays(self):
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True, bp=7000)
        _, row, marks = self.marks()
        self.assertEqual((marks[self.s2], row["best"]["supplier_id"]), ("ceiling", self.s1))
        self.assertEqual(pp.set_discount_ceiling(self.db, self.ctx, enabled=False), {"enabled": False, "bp": 7000})
        _, row, marks = self.marks()
        self.assertEqual((marks[self.s2], row["best"]["supplier_id"]), (None, self.s2))


class NoGapRule(PlanBase):
    """Independent reviews of #841: the 20-point rule (more than 20 points above the next supplier) took a box bought at
    the list price, or a plain discount beside a real bonus deal, for the market price and pushed the ordinary offer
    out of the ranking. It is gone (manager, 16/12/2026): the best real discount wins again, bonus counted."""
    def setUp(self):
        super().setUp()
        self.it = self.item("Probe Ordinary 25", public_price=10000)
        self.months(self.it, {m: 30 for m in MONTHS12})
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)                       # judged, and still no mark
        self.buy(self.it, self.s1, public=10000, net=7500, qty=10, days_ago=5)         # the distributor: 25%

    def judged(self):
        row = self.rows()[self.it]
        return {s["supplier_id"]: s["implausible"] for s in row["suppliers"]}, row

    def cost(self, supplier):
        out = pp.order_cost(self.db, self.ctx, [{"supplier_id": supplier, "lines": [{"item_id": self.it, "packs": 10}]}],
                            today=TODAY)
        return out["groups"][0]["items"][0], out

    def test_a_box_at_the_list_price_does_not_unseat_the_distributor(self):
        self.buy(self.it, self.s2, public=10000, net=10000, qty=1, days_ago=20)        # one box at the list price
        flags, row = self.judged()
        self.assertEqual(flags, {self.s1: None, self.s2: None})
        self.assertEqual(row["best"]["supplier_id"], self.s1)
        self.assertFalse(row["implausible_discount"])
        line, out = self.cost(self.s1)
        self.assertEqual((line["cost"], out["unknown"], line["implausible"]), (75000, 0, None))
        line, _ = self.cost(self.s2)
        self.assertEqual((line["cost"], line["cheaper"]["supplier"], line["cheaper"]["diff"]), (100000, "مورد أ", 25000))

    def test_a_real_bonus_deal_is_the_best(self):
        self.buy(self.it, self.s2, public=10000, net=7500, qty=10, bonus=5, days_ago=6)  # 25% and 10+5: 50% real
        flags, row = self.judged()
        self.assertEqual({s["supplier_id"]: s["discount_bp"] for s in row["suppliers"]}, {self.s1: 2500, self.s2: 5000})
        self.assertEqual((flags, row["best"]["supplier_id"]), ({self.s1: None, self.s2: None}, self.s2))
        line, _ = self.cost(self.s1)
        self.assertEqual((line["cheaper"]["supplier"], line["cheaper"]["diff"]), ("مورد ب", 25000))   # 10 x (75.00 - 50.00)

    def test_the_highest_believable_discount_is_the_best(self):
        s3 = catalog.create_supplier(self.db, self.ctx, name="مورد ج")
        self.buy(self.it, self.s2, public=10000, net=7400, qty=10, days_ago=6)         # 26%
        self.buy(self.it, s3, public=10000, net=5300, qty=10, days_ago=7)              # 47%: 21 points above 26%
        flags, row = self.judged()
        self.assertEqual(flags, {self.s1: None, self.s2: None, s3: None})
        self.assertEqual((row["best"]["supplier_id"], row["best"]["discount_bp"]), (s3, 4700))
        self.assertFalse(row["implausible_discount"])


class NoDiscountNeverCheaper(PlanBase):
    """Independent reviews of #841, P1-2, always (switch or not): a quote without a discount (a program line saved
    without a list price, an archive line without one after N9) is never named «أرخص»: a 1.00 slip on such a line was
    still «أرخص … 740.00». With the owner's switch on, its price is also judged against today's public price, for
    plausibility only: no discount is ever shown for it."""
    def setUp(self):
        super().setUp()
        self.it = self.item("Probe 40 Tab", public_price=10000)
        self.months(self.it, {m: 30 for m in MONTHS12})
        self.buy(self.it, self.s1, public=10000, net=7500, qty=10, days_ago=5)         # usual: 25%

    def cost(self, supplier):
        out = pp.order_cost(self.db, self.ctx, [{"supplier_id": supplier, "lines": [{"item_id": self.it, "packs": 10}]}],
                            today=TODAY)
        return out["groups"][0]["items"][0], out

    def test_a_slip_without_a_list_price_is_never_cheaper(self):                      # the reviewer's probe
        self.buy(self.it, self.s2, public=None, net=100, qty=1, days_ago=40)          # 1.00, no list price
        for on in (False, True):
            pp.set_discount_ceiling(self.db, self.ctx, enabled=on)
            with self.subTest(switch=on):
                line, _ = self.cost(self.s1)
                self.assertEqual((line["cost"], line["cheaper"]), (75000, None))       # develop: diff 74000

    def test_a_fair_price_without_a_list_price_is_not_named_cheaper_either(self):
        self.buy(self.it, self.s2, public=None, net=7000, qty=10, days_ago=3)         # 70.00 with no list price
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)
        line, _ = self.cost(self.s1)
        self.assertIsNone(line["cheaper"])                                             # nothing guessed
        line, out = self.cost(self.s2)                                                 # its own price still counts
        self.assertEqual((line["cost"], line["implausible"], out["unknown"]), (70000, None, 0))
        row = self.rows()[self.it]
        self.assertEqual({s["supplier_id"]: (s["discount_bp"], s["implausible"]) for s in row["suppliers"]},
                         {self.s1: (2500, None), self.s2: (None, None)})

    def test_with_the_switch_on_the_slip_is_judged_on_today_s_price(self):
        inv = self.buy(self.it, self.s2, public=None, net=100, qty=1, days_ago=40)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_no='SYN-78' WHERE id=?", (inv,))
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)
        out = self.plan()
        row = {r["item_id"]: r for r in out["rows"]}[self.it]
        self.assertEqual({s["supplier_id"]: (s["discount_bp"], s["implausible"]) for s in row["suppliers"]},
                         {self.s1: (2500, None), self.s2: (None, "price")})               # still no discount shown
        (check,) = out["check_discounts"]
        self.assertEqual((check["supplier_id"], check["why"], check["discount_bp"], check["invoice_no"]),
                         (self.s2, "price", None, "SYN-78"))
        for text in (check["text"], next(x for x in row["reasons"] if ODD in x)):
            self.assertIn("1.00", text)                                                # its net price
            self.assertIn("100.00", text)                                              # today's public price
            self.assertNotIn("%", text)                                                # no discount made up
        line, out = self.cost(self.s2)
        self.assertEqual((line["cost"], line["implausible"]["why"], out["unknown"]), (None, "price", 1))

    def test_an_item_without_a_price_today_cannot_be_judged(self):
        self.buy(self.it, self.s2, public=None, net=100, qty=1, days_ago=40)
        with self.db.transaction():
            self.db.execute("UPDATE items SET public_price=NULL WHERE id=?", (self.it,))
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)
        row = self.rows()[self.it]
        self.assertIsNone({s["supplier_id"]: s["implausible"] for s in row["suppliers"]}[self.s2])
        line, _ = self.cost(self.s1)
        self.assertIsNone(line["cheaper"])


class N1N9Archive(ArchiveBase):
    def _other(self):
        other = catalog.create_supplier(self.db, self.ctx, name="مصادر متفرقة تجريبي")
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("INSERT INTO map_suppliers VALUES ('85', ?)", (other,))
        return other

    def _two(self, net):
        other = self._other()
        self.old_buy("1", vendor="84", price="100.00", net="75.00", qty="10", bonus="0", days_ago=5)
        self.old_buy("2", vendor="85", price="100.00", net=net, qty="1", bonus="0", days_ago=60)
        return other, self.rows()[self.it]

    def test_archive_net_zero_does_not_win(self):
        other, row = self._two("0")                                                  # develop: 100% wins
        self.assertNotEqual(row["best"]["supplier_id"], other)

    def test_archive_net_zero_is_skipped_like_a_zero_quantity(self):
        _, row = self._two("0")
        self.assertEqual([s["supplier_id"] for s in row["suppliers"]], [self.ibn])

    def test_archive_negative_net_is_skipped_too(self):
        _, row = self._two("-5.00")
        self.assertEqual([s["supplier_id"] for s in row["suppliers"]], [self.ibn])

    def test_archive_line_without_a_list_price_has_no_discount(self):
        """N9: bought at 75.00 when the box was 100.00 (25%), saved without the list price; against today's 120.00
        it read 37.50% and won the plan."""
        other = self._other()
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("UPDATE e_Products SET sell_price='120.00' WHERE product_id='901'")
        self.old_buy("1", vendor="84", price="100.00", net="80.00", qty="10", bonus="0", days_ago=5)   # 20%
        self.old_buy("2", vendor="85", price=None, net="75.00", qty="10", bonus="0", days_ago=8)
        row = self.rows()[self.it]
        self.assertEqual({s["supplier_id"]: s["discount_bp"] for s in row["suppliers"]}, {self.ibn: 2000, other: None})
        self.assertEqual(row["best"]["supplier_id"], self.ibn)

    def test_archive_line_with_a_zero_list_price_has_no_discount(self):
        other = self._other()
        self.old_buy("1", vendor="84", price="100.00", net="80.00", qty="10", bonus="0", days_ago=5)   # 20%
        self.old_buy("2", vendor="85", price="0", net="75.00", qty="10", bonus="0", days_ago=8)
        row = self.rows()[self.it]
        self.assertEqual({s["supplier_id"]: s["discount_bp"] for s in row["suppliers"]}, {self.ibn: 2000, other: None})
        self.assertEqual(row["best"]["supplier_id"], self.ibn)

    def test_a_list_price_line_from_another_vendor_does_not_unseat_ibn_sina(self):
        """Review of #841, P1-1 through the archive: one «مصادر متفرقة» box at the list price left no recommendation."""
        self.old_buy("1", vendor="84", price="100.00", net="75.00", qty="10", bonus="0", days_ago=5)    # 25%
        self.old_buy("2", vendor="85", price="100.00", net="100.00", qty="1", bonus="0", days_ago=30)   # 0%, unmapped
        row = self.rows()[self.it]
        self.assertEqual((row["best"] or {}).get("supplier_id"), self.ibn)
        self.assertFalse(row["implausible_discount"])

    def test_an_archive_slip_without_a_list_price_is_never_cheaper(self):              # the reviewer's probe
        other = self._other()
        self.old_buy("1", vendor="84", price="100.00", net="75.00", qty="10", bonus="0", days_ago=5)    # 25%
        self.old_buy("2", vendor="85", price=None, net="1.00", qty="1", bonus="0", days_ago=60)        # no list price
        out = pp.order_cost(self.db, self.ctx, [{"supplier_id": self.ibn, "lines": [{"item_id": self.it, "packs": 10}]}],
                            today=TODAY)
        self.assertIsNone(out["groups"][0]["items"][0]["cheaper"])                    # develop: diff 74000
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)                       # judged on today's 110.00
        row = self.rows()[self.it]
        self.assertEqual({s["supplier_id"]: s["implausible"] for s in row["suppliers"]}, {self.ibn: None, other: "price"})

    def test_the_shortage_list_reads_the_archive_the_same_way(self):
        """Instinct on #841: the shortage list's last purchase reads the same history, so it changes too: a gift at
        0.00 is no purchase, and a line without its own list price has no discount (not today's price)."""
        from app.procurement import suppliers
        self._other()
        self.old_buy("1", vendor="84", price="100.00", net="75.00", qty="10", bonus="0", days_ago=20)   # 25%
        self.old_buy("2", vendor="85", price="100.00", net="0", qty="1", bonus="0", days_ago=3)         # a gift
        d = {x["id"]: x for x in suppliers.shortages(self.db, self.ctx)}[self.it]
        self.assertEqual((d["last_supplier"], d["last_discount_bp"]), ("ابن سينا", 2500))
        self.old_buy("3", vendor="85", price=None, net="75.00", qty="10", bonus="0", days_ago=1)       # no list price
        d = {x["id"]: x for x in suppliers.shortages(self.db, self.ctx)}[self.it]
        self.assertEqual((d["last_supplier"], d["last_discount_bp"], d["last_net_price"]),
                         ("مصادر متفرقة تجريبي", None, 7500))

    def test_an_archive_slip_says_its_old_invoice(self):
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)
        other = self._other()
        self.old_buy("1", vendor="84", price="100.00", net="75.00", qty="10", bonus="0", days_ago=5)   # 25%
        self.old_buy("2", vendor="85", price="100.00", net="1.00", qty="1", bonus="0", days_ago=60)    # 99%
        with closing(sqlite3.connect(self.path)) as con, con:              # E-Stock's own paper number, padded
            con.execute("ALTER TABLE e_Purchase_header ADD COLUMN bill_number TEXT")
            con.execute("UPDATE e_Purchase_header SET bill_number=' B-55 ' WHERE purchase_id='2'")
        out = self.plan()
        row = {r["item_id"]: r for r in out["rows"]}[self.it]
        self.assertEqual(row["best"]["supplier_id"], self.ibn)
        (check,) = out["check_discounts"]
        self.assertEqual((check["supplier_id"], check["why"], check["source"], check["invoice_no"], check["date"]),
                         (other, "ceiling", "estock", "B-55", (TODAY - timedelta(days=60)).isoformat()))
        self.assertIn("فاتورة إي ستوك B-55", check["text"])
        self.assertIn(_dmy(60), check["text"])


class OwnerTextsFollowTheGlossary(PlanBase):
    """docs/GLOSSARY.md: screen texts and error messages in simplified fus-ha. Every text this change shows the owner,
    rendered, against the repo's banned list (tests/test_rejection_messages.py) and the colloquial forms the
    independent reviews named (Instinct on #841)."""
    EXTRA = [r"من غير", r"بأكتر", r"(?<!\S)اتسجل", r"(?<!\S)لازم(?!\S)", r"خصمه"]

    def texts(self):
        out = []
        for why, extra in (("ceiling", {"discount_bp": 9900}), ("zero_price", {"discount_bp": 10000, "unit_net_price": 0}),
                           ("price", {"discount_bp": None, "unit_net_price": 100})):
            for source, no, day in (("program", "SYN-1", "2026-10-13"), ("estock", "B-55", ""), ("program", None, None)):
                rec = {"implausible": why, "supplier": "مورد ب", "source": source, "invoice_no": no, "date": day, **extra}
                out.append(pp._odd_text(rec, 6000, 10000))
        out.append(pp.IMPLAUSIBLE_AR)
        manager = replace(self.ctx, role_code="manager")
        for call in (lambda: pp.set_discount_ceiling(self.db, manager, enabled=True),
                     lambda: pp.set_discount_ceiling(self.db, self.ctx, enabled="on"),
                     lambda: pp.set_discount_ceiling(self.db, self.ctx, enabled=True, bp="abc"),
                     lambda: pp.set_discount_ceiling(self.db, self.ctx, enabled=True, bp=50)):
            with self.assertRaises((Forbidden, ValidationFailed)) as e:
                call()
            out.append(e.exception.message)
        return out

    def test_no_colloquial_word_in_what_the_owner_reads(self):
        import re
        from tests.test_rejection_messages import BANNED
        for text in self.texts():
            for pattern in [b for b, _ in BANNED] + self.EXTRA:
                with self.subTest(text=text, pattern=pattern):
                    self.assertIsNone(re.search(pattern, text))


class PortedFromTheSmartOrder(PlanBase):
    """smart_order() was deleted with N1 (no route used it). Its supplier rules that still matter, on the plan."""
    def setUp(self):
        super().setUp()
        self.it = self.item("Fast Tab 20")
        self.months(self.it, {m: 30 for m in MONTHS12})

    def test_an_unknown_latest_discount_hides_the_older_deals(self):
        self.buy(self.it, self.s1, public=5000, net=3000, qty=10, days_ago=60)        # old 40%
        self.buy(self.it, self.s1, public=None, net=4000, qty=10, days_ago=5)         # latest: discount unknown
        self.buy(self.it, self.s2, public=5000, net=4000, qty=10, days_ago=10)        # 20%
        self.assertEqual(self.rows()[self.it]["best"]["supplier_id"], self.s2)

    def test_the_last_purchase_says_if_the_supplier_is_stopped(self):
        self.buy(self.it, self.s1, public=5000, net=4000, qty=10, days_ago=5)
        with self.db.transaction():
            self.db.execute("UPDATE suppliers SET is_active=0 WHERE id=?", (self.s1,))
        r = self.rows()[self.it]
        self.assertIsNone(r["best"])
        self.assertFalse(r["last"]["active"])


if __name__ == "__main__":
    import unittest
    unittest.main()

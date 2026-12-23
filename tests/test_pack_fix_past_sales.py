"""A corrected pack size and what was recorded before it (invented data only).

The ledger keeps an old sale in the units of the pack the card had that day. After «box of 1» was corrected to 24 sachets, ten
boxes sold read as ten sachets, so the order asked for almost none; an old E-Stock strip on a card that said «box of 1» still
read as a whole box, so it asked for too much; and the next purchase at the very same price was stopped as a strange cost."""
from datetime import date, datetime, timedelta, timezone

from app.catalog import repack
from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from app.procurement import demand, suppliers
from app.procurement import purchase_plan as pp
from app.procurement.service import Procurement
from app.purchasing.service import Purchasing
from tests.test_estock_db_import import product
from tests.test_estock_sold_unit import ALWAYS_ONE, BOX, SMALLEST, Case, archive, sale
from tests.test_estock_sold_unit import TODAY as OLD_TODAY
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase


class Ledger(PlanBase):
    def move(self, item, qty, day, kind="sale", lot=None):
        """A movement of a day we choose, written now: the ledger's order is the order of these calls."""
        with self.db.transaction():
            self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, batch_id, qty_delta, movement_type,"
                            " ref_type, ref_id, created_at) VALUES (?,?,?,?,?,?,?,'test',?,?)",
                            (new_id(), self.ctx.org_id, self.ctx.branch_id, item, lot, qty, kind, new_id(), f"{day}T10:00:00.000Z"))
            self.db.execute("INSERT INTO stock_balances (org_id, branch_id, item_id, batch_key, qty) VALUES (?,?,?,?,?)"
                            " ON CONFLICT(org_id, branch_id, item_id, batch_key) DO UPDATE SET qty=qty+excluded.qty",
                            (self.ctx.org_id, self.ctx.branch_id, item, lot or "", qty))

    def fix(self, item, pack):
        repack.correct_pack(self.db, self.ctx, item, pack, "عدّ العلبة", base_unit_name="كيس")

    def sold(self, item):
        m = demand.monthly(self.db, self.ctx, months=13, today=TODAY)["items"].get(item, {})
        one = demand.monthly(self.db, self.ctx, months=13, today=TODAY, item_id=item)["items"].get(item, {})
        self.assertEqual(one, m, "the item's card and the plan say one figure")
        return {k: v["units"] for k, v in m.items()}


class TestTheProgramsOwnSales(Ledger):
    def setUp(self):
        super().setUp()
        self.it = self.item("Zanviscon 24 sach", public_price=28800)
        self.move(self.it, 400, "2025-10-01", "opening")
        for mo in MONTHS12[-6:]:
            self.move(self.it, -10, f"{mo}-10")                             # ten boxes a month
        self.move(self.it, -338, f"{MONTHS12[-1]}-28", "damage")            # two boxes left

    def test_boxes_sold_before_the_correction_are_the_same_boxes_after_it(self):
        before = self.rows()[self.it]
        self.assertEqual((before["qty"], before["on_hand"]), ({"7": 1, "14": 3, "30": 8}, 2))
        self.fix(self.it, 24)
        after = self.rows()[self.it]
        self.assertEqual((after["qty"], after["on_hand"], after["class"]), (before["qty"], 48, before["class"]))
        self.assertEqual(self.sold(self.it), {mo: 240 for mo in MONTHS12[-6:]})
        self.move(self.it, -5, f"{TODAY:%Y-%m}-20")                          # and five sachets sold since are five
        self.assertEqual(self.sold(self.it)[f"{TODAY:%Y-%m}"], 5)

    def test_two_corrections_and_what_came_back_between_them(self):
        now = f"{TODAY:%Y-%m}"
        self.fix(self.it, 12)
        self.move(self.it, -6, f"{now}-05")                                 # half a box, counted in twelfths
        self.move(self.it, 3, f"{now}-06", "sale_return")
        self.fix(self.it, 24)
        self.move(self.it, -1, f"{now}-20")
        self.assertEqual(self.sold(self.it), {**{mo: 240 for mo in MONTHS12[-6:]}, now: (6 - 3) * 2 + 1})
        self.assertEqual([pack for _, pack, _ in repack.older_packs(self.db, self.ctx.org_id)[self.it]], [1, 12])

    def test_a_smaller_pack_rounds_a_month_once(self):
        it = self.item("Ranzapin 21 tab", pack_size=6)
        self.move(it, 60, "2025-10-01", "opening")
        for day in ("03", "09", "17"):
            self.move(it, -1, f"{MONTHS12[-1]}-{day}")                      # three «strips» of six are a strip and a half of three
        self.move(it, -15, f"{MONTHS12[-1]}-28", "damage")
        self.fix(it, 3)
        self.assertEqual(self.sold(it), {MONTHS12[-1]: 2})

    def test_a_hospitals_lot_stays_out(self):
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.it, "H", "2028-01-31", owner="hospital")
        self.move(self.it, 4, f"{MONTHS12[-1]}-02", "opening", lot)
        self.move(self.it, -4, f"{MONTHS12[-1]}-11", lot=lot)
        self.fix(self.it, 24)
        self.assertEqual(self.sold(self.it)[MONTHS12[-1]], 240)

    def test_another_pharmacys_item_and_items_never_corrected_ask_nothing(self):
        self.assertEqual(repack.sold_before(self.db, self.ctx, "2025-01-01"), {})
        self.fix(self.it, 24)
        _, other = self.second_tenant()
        self.assertEqual(repack.sold_before(self.db, other, "2025-01-01"), {})

    def test_the_months_uploaded_by_hand_follow_the_pack(self):
        it = self.item("Uploaded Syrup")
        self.months(it, {MONTHS12[2]: 7})
        self.fix(it, 10)
        self.assertEqual(self.sold(it), {MONTHS12[2]: 70})

    def test_what_was_uploaded_is_not_lost_when_a_correction_is_taken_back(self):
        """One unit of a box of 24 is no whole box; it is one unit again when the card is put back (Codex on 941)."""
        it = self.item("Uploaded 24 tab", pack_size=24)
        self.months(it, {MONTHS12[2]: 1, MONTHS12[3]: 36})
        self.fix(it, 1)
        self.assertEqual(self.sold(it), {MONTHS12[2]: 0, MONTHS12[3]: 2})                     # 1.5 boxes, rounded once
        self.fix(it, 24)
        self.assertEqual(self.sold(it), {MONTHS12[2]: 1, MONTHS12[3]: 36})
        self.assertEqual([r["qty_base"] for r in self.db.all("SELECT qty_base FROM consumption_history WHERE item_id=? ORDER BY period_start", (it,))], [1, 36])

    def test_months_uploaded_again_after_the_correction_are_in_the_new_units(self):
        it = self.item("Uploaded Drops")
        month = lambda q: Procurement(self.db, TODAY).record_consumption(self.ctx, it, f"{MONTHS12[2]}-01", f"{MONTHS12[2]}-28", q)      # noqa: E731
        month(7)
        self.fix(it, 10)
        self.assertEqual(self.sold(it), {MONTHS12[2]: 70})
        month(65)
        self.assertEqual(self.sold(it), {MONTHS12[2]: 65})


class TestTheOtherReaders(Ledger):
    def setUp(self):
        super().setUp()
        self.today = datetime.now(timezone.utc).date()
        self.it = self.item("Zanviscon 24 sach", public_price=28800)
        self.move(self.it, 12, (self.today - timedelta(days=80)).isoformat(), "opening")
        self.move(self.it, -9, (self.today - timedelta(days=20)).isoformat())

    def usage(self):
        p = Procurement(self.db)
        three = (p._usage(self.ctx, self.it, 90), p._usage_many(self.ctx, [self.it], 90)[self.it],
                 p._usage_of(p._all_items(self.ctx, 90)["sold"][self.it], [], 90))
        self.assertEqual(three[0], three[1])
        self.assertEqual(three[0], three[2])
        return three[0]["sold_in_system"]

    def test_usage_reads_the_uploaded_months_the_same_three_ways(self):
        month = (self.today - timedelta(days=60)).isoformat(), (self.today - timedelta(days=31)).isoformat()
        Procurement(self.db, self.today).record_consumption(self.ctx, self.it, *month, 30)
        p = Procurement(self.db)
        before = p._usage(self.ctx, self.it, 90)
        self.assertEqual((before["sold_in_system"], before["history_qty"]), (9, 30))
        self.fix(self.it, 24)
        all_ = p._all_items(self.ctx, 90)
        three = (p._usage(self.ctx, self.it, 90), p._usage_many(self.ctx, [self.it], 90)[self.it],
                 p._usage_of(all_["sold"][self.it], all_["periods"][self.it], 90))
        self.assertEqual(three[0], three[1])
        self.assertEqual(three[0], three[2])
        self.assertEqual((three[0]["sold_in_system"], three[0]["history_qty"]), (9 * 24, 30 * 24))
        self.assertAlmostEqual(three[0]["daily"], before["daily"] * 24)

    def test_usage_and_stock_health(self):
        self.assertEqual(self.usage(), 9)
        self.assertEqual(Procurement(self.db).stock_health(self.ctx)["overstock"], [])       # 3 boxes last a month
        self.fix(self.it, 24)
        self.assertEqual(self.usage(), 9 * 24)
        self.assertEqual(Procurement(self.db).stock_health(self.ctx)["overstock"], [])       # and still do

    def test_shortages(self):
        self.move(self.it, -3, (self.today - timedelta(days=2)).isoformat())
        one = lambda: next(r for r in suppliers.shortages(self.db, self.ctx) if r["id"] == self.it)   # noqa: E731
        self.assertEqual((one()["sold_60d"], one()["suggest_base"]), (12, 6))
        self.fix(self.it, 24)
        self.assertEqual((one()["sold_60d"], one()["suggest_base"]), (12 * 24, 6 * 24))

    def test_shortages_after_more_came_back_than_was_sold(self):
        """90 of the old units of a box of 24 came back from sales older than the 60 days, then the card was corrected to one
        and 60 were sold: 60 less 3.75 boxes is 56, and an item that is sold out is in the list for it (Codex on 941)."""
        it = self.item("Zanback 24 tab", public_price=2400, pack_size=24)
        day = lambda n: (self.today - timedelta(days=n)).isoformat()                                  # noqa: E731
        self.move(it, 24 * 60 + 6, day(90), "opening")
        self.move(it, 90, day(20), "sale_return")
        self.fix(it, 1)
        self.move(it, -60, day(3))
        left = self.db.one("SELECT sum(qty) q FROM stock_balances WHERE item_id=?", (it,))["q"]
        self.move(it, -left, day(2), "damage")
        row = next(r for r in suppliers.shortages(self.db, self.ctx) if r["id"] == it)
        self.assertEqual((row["sold_60d"], row["reasons"], row["suggest_base"]), (56, ["sold_out"], 28))


class TestTheNextPurchase(PlanBase):
    def invoice(self, item, net):
        p, n = Purchasing(self.db), new_id()[-6:]
        i = p.create_manual(self.ctx, supplier_id=self.s1)
        p.update_header(self.ctx, i, {"invoice_no": n, "invoice_date": date.today().isoformat()}, None)
        got = p.add_line(self.ctx, i, {"item_id": item, "qty": 2, "public_price": 28800, "unit_net_price": net, "batch_no": n,
                                       "expiry_date": (date.today() + timedelta(days=900)).isoformat()}, None)
        codes = [x["code"] for x in got["issues"] if x["level"] == "error"]
        if not codes:
            p.approve(self.ctx, i, None)
        return codes

    def told(self):
        return [r["body"] for r in self.db.all("SELECT body FROM notifications WHERE kind='cost_increase'")]

    def test_the_same_price_is_no_strange_cost_after_a_correction(self):
        for old, new in ((1, 24), (24, 1), (6, 3)):
            with self.subTest(f"{old} to {new}"):
                it = self.item(f"Zanviscon {old} sach", public_price=28800, pack_size=old)
                self.assertEqual(self.invoice(it, 22752), [])
                repack.correct_pack(self.db, self.ctx, it, new, "عدّ العلبة", base_unit_name="كيس")
                self.assertEqual(self.invoice(it, 22752), [])
                self.assertEqual(self.told(), [])

    def test_a_price_that_really_changed_is_still_said(self):
        it = self.item("Zanviscon 24 sach", public_price=28800)
        self.invoice(it, 10000)
        repack.correct_pack(self.db, self.ctx, it, 24, "عدّ العلبة", base_unit_name="كيس")
        self.assertEqual(self.invoice(it, 27000), ["unusual_last_cost"])     # 100.00 a box, then 270.00
        self.assertEqual(self.invoice(it, 11000), [])
        self.assertEqual(self.told(), ["Zanviscon 24 sach: 100.00 ← 110.00 (+10.0%)"])


class TestAnOldCardOfOneUnit(Case):
    """In E-Stock the card said «box of 1», and the strip's price was typed on it: its column says 1 on every line."""

    def old(self, factor=ALWAYS_ONE, votes=25):
        t = archive(factor, votes)
        t["Products"].append(product(12, "202", "Testgel 10 sach", sell_price="100.0000", buy_price="80.0000"))
        for n in range(6):
            sale(t, n + 1, 12, 1, ("1", 1), "10.0000", cost="8.0000", factor=ALWAYS_ONE, small=1)
        sale(t, 20, 12, 1, BOX, "100.0000", cost="80.0000", factor=ALWAYS_ONE, small=1)
        return t

    def sold(self, code="202"):
        one = self.item(code)["id"]
        got = demand.monthly(self.db, self.ctx, today=OLD_TODAY)["items"][one]
        self.assertEqual(demand.monthly(self.db, self.ctx, today=OLD_TODAY, item_id=one)["items"][one], got)
        return {k: v["units"] for k, v in got.items()}

    def test_once_the_pack_is_corrected_a_strip_is_a_strip(self):
        for factor in (ALWAYS_ONE, SMALLEST, None):
            with self.subTest(factor and factor(3, 30)):
                self.tearDown()
                self.setUp()
                self.assertEqual(self.months(self.old(factor), "202"), {"2026-11": 7})      # what the card still says
                repack.correct_pack(self.db, self.ctx, self.item("202")["id"], 10, "عدّ العلبة", base_unit_name="كيس")
                self.assertEqual(self.sold(), {"2026-11": 6 + 10})                         # read again without a restart

    def test_an_older_price_a_discount_and_what_came_back(self):
        """Two strips in the box, and its price went from 50.00 to 80.00."""
        t = self.old()
        t["Products"].append(product(13, "203", "Zantwo 20 tab", sell_price="80.0000", buy_price="60.0000"))
        for n, (amount, price, cost, line) in enumerate((
                (1, "50.0000", "37.5000", {}),                                                  # a box at the old price
                (1, "25.0000", "18.7500", {}), (1, "40.0000", "30.0000", {}),                   # a strip then, and now
                (1, "40.0000", "60.0000", {}),                                                  # a box at half its price
                (3, "40.0000", "30.0000", {"back_amount": "1", "back_unit_change": "1"}),       # one strip of three came back
                (1, "0.0000", "60.0000", {}), (2, "0.0000", "0.0000", {}))):                    # given free, with a cost and without
            sale(t, 40 + n, 13, amount, ("1", 1), price, cost=cost, factor=ALWAYS_ONE, small=1, **line)
        self.assertEqual(self.months(t, "203"), {"2026-11": 1 + 1 + 1 + 1 + 2 + 1 + 2})
        repack.correct_pack(self.db, self.ctx, self.item("203")["id"], 2, "عدّ العلبة", base_unit_name="شريط")
        self.assertEqual(self.sold("203"), {"2026-11": 2 + 1 + 1 + 2 + 2 + 2 + 4})

    def test_the_other_items_are_read_as_they_were(self):
        t = self.old()
        sale(t, 30, 10, 3, ("2", 24), "12.0000", cost="9.4800")
        self.assertTrue(self.run_import(tables=t)["ok"])
        demand._cache.clear()
        other = lambda: demand.monthly(self.db, self.ctx, today=OLD_TODAY)["items"][self.item("200")["id"]]  # noqa: E731
        before = other()
        repack.correct_pack(self.db, self.ctx, self.item("202")["id"], 10, "عدّ العلبة", base_unit_name="كيس")
        self.assertEqual(other(), before)

    def test_the_plan_asks_for_the_boxes_that_were_sold(self):
        t = self.old()
        for m in range(1, 12):
            at = (datetime(2026, 11, 3, 10) - timedelta(days=30 * m)).strftime("%Y-%m-%dT%H:%M:%S.000")
            for n in range(20):
                sale(t, 1000 + 100 * m + n, 12, 1, ("1", 1), "10.0000", cost="8.0000", at=at, factor=ALWAYS_ONE, small=1)
        self.months(t, "202")
        plan = lambda: next(r for r in pp.plan(self.db, self.ctx, today=OLD_TODAY)["rows"] if r["code"] == "202")  # noqa: E731
        self.assertEqual(plan()["qty"]["30"], 20)                          # twenty strips a month asked for as twenty boxes
        repack.correct_pack(self.db, self.ctx, self.item("202")["id"], 10, "عدّ العلبة", base_unit_name="كيس")
        self.assertEqual(plan()["qty"]["30"], 2)
        self.assertEqual(plan()["avg_month"], 20)

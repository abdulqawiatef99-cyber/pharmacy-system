"""Plan item 13: full review 15/12/2026 (purchasing and stock), findings N4 and N5. Synthetic data only.

N4: a draft purchase invoice of any age counted as goods «وصل ومش متسجل» (arrived, not entered), so a draft
abandoned 200 days ago hid the item from the purchases plan for good. A draft now counts for SENT_DAYS days, the
limit an order line marked sent already has (purchase_plan._tracked); an older one is listed under «اسأل عليها»,
its sentence with the day as the owner reads every date (day/month/year, independent review P3-2).
N5: the sales and returns of the hospital's own lots (batches.owner='hospital', 0039) counted as the pharmacy's
demand, while the stock side already leaves those lots out: the plan asked the pharmacy to buy what the hospital
supplies itself. The first test of each class is the review's probe as it was run on develop."""
from dataclasses import replace
from datetime import timedelta

from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from app.procurement import demand
from app.procurement import purchase_plan as pp
from app.procurement.service import Procurement
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase


def _day(days_ago: int) -> str:
    """The pharmacy's date of a PlanBase.buy() invoice: it is written at 10:00 UTC, the same day in Cairo."""
    return (TODAY - timedelta(days=days_ago)).isoformat()


def _dmy(days_ago: int) -> str:
    """The same day as the owner reads it on every screen: day/month/year."""
    y, m, d = _day(days_ago).split("-")
    return f"{d}/{m}/{y}"


class N4StaleDraft(PlanBase):
    def setUp(self):
        super().setUp()
        self.it = self.item("Probe Stale Draft")
        self.months(self.it, {m: 30 for m in MONTHS12})                      # regular: 30 units every month

    def old_drafts(self, out=None) -> list[dict]:
        return [a for a in (out or self.plan(scope="all"))["ask_about"] if a["why"] == "old_draft"]

    def test_old_draft_is_not_stock_on_the_way(self):
        self.buy(self.it, self.s1, qty=50, days_ago=200, status="draft")
        rows = {r["item_id"]: r for r in self.plan(scope="all")["rows"]}
        self.assertIn(self.it, rows)                                         # develop: the item is gone
        self.assertEqual((rows[self.it]["arrived"], rows[self.it]["qty"]["30"]), (0, 30))

    def test_a_young_draft_still_counts_as_arriving(self):
        self.buy(self.it, self.s1, qty=10, days_ago=pp.SENT_DAYS - 1, status="draft")
        out = self.plan(scope="all")
        row = {r["item_id"]: r for r in out["rows"]}[self.it]
        self.assertEqual((row["arrived"], row["qty"]["30"]), (10, 20))
        self.assertEqual(self.old_drafts(out), [])

    def test_an_old_draft_is_listed_under_ask_about(self):
        pid = self.buy(self.it, self.s1, qty=50, bonus=5, days_ago=pp.SENT_DAYS + 1, status="draft")
        row = self.rows(scope="all")[self.it]
        self.assertEqual(row["arrived"], 0)                                  # past the limit: not counted
        [a] = self.old_drafts()
        self.assertEqual((a["item_id"], a["label"], a["supplier"], a["missing_packs"], a["since"], a["invoice_id"]),
                         (self.it, "Probe Stale Draft", "مورد أ", 55, _day(pp.SENT_DAYS + 1), pid))
        self.assertEqual(a["text"], f"مسودة شراء قديمة من {_dmy(pp.SENT_DAYS + 1)} (مورد أ): 55 علبة مش محسوبة جاية."
                                    " اعتمدها أو ألغيها")
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET serial_no=7 WHERE id=?", (pid,))
        [a] = self.old_drafts()                                              # the purchases list's «مسلسل»
        self.assertEqual(a["text"], f"مسودة شراء قديمة من {_dmy(pp.SENT_DAYS + 1)} (مورد أ، مسلسل 7): 55 علبة مش"
                                    " محسوبة جاية. اعتمدها أو ألغيها")

    def test_the_sentence_reads_the_day_as_the_owner_does(self):
        # independent review P3-2: every date the owner reads is day/month/year; 13 cannot be a month, so the
        # order is certain. "since" stays ISO: it is data, and the screen turns it into day/month/year itself
        pid = self.buy(self.it, self.s1, qty=5, days_ago=40, status="draft")
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET serial_no=7 WHERE id=?", (pid,))
        [a] = self.old_drafts()
        self.assertEqual(a["since"], "2026-10-13")
        self.assertEqual(a["text"], "مسودة شراء قديمة من 13/10/2026 (مورد أ، مسلسل 7): 5 علبة مش محسوبة جاية."
                                    " اعتمدها أو ألغيها")
        self.assertNotIn("2026-10-13", a["text"])

    def test_a_draft_with_no_supplier_says_so(self):
        self.buy(self.it, None, qty=3, days_ago=40, status="draft")         # no supplier chosen, no name read
        [a] = self.old_drafts()
        self.assertIsNone(a["supplier"])
        self.assertEqual(a["text"], "مسودة شراء قديمة من 13/10/2026 (بدون مورد): 3 علبة مش محسوبة جاية."
                                    " اعتمدها أو ألغيها")

    def test_one_entry_per_old_draft_oldest_first_and_only_drafts(self):
        old = self.buy(self.it, self.s1, qty=50, days_ago=200, status="draft")
        newer = self.buy(self.it, self.s2, qty=20, days_ago=30, status="draft")
        self.buy(self.it, self.s1, qty=4, days_ago=3, status="draft")             # young: counted, not asked
        self.buy(self.it, self.s1, qty=9, days_ago=300, status="approved")        # not a draft
        self.buy(self.it, self.s2, qty=9, days_ago=300, status="cancelled")       # not a draft
        out = self.plan(scope="all")
        self.assertEqual([(a["invoice_id"], a["missing_packs"]) for a in self.old_drafts(out)], [(old, 50), (newer, 20)])
        self.assertEqual({r["item_id"]: r for r in out["rows"]}[self.it]["arrived"], 4)

    def test_one_item_and_every_item_give_the_same_figure(self):
        # the same change in _on_order (one item) as in _all_items (every item), and in the old suggestions list
        big = self.item("Probe Stale Box", pack_size=3)
        self.buy(big, self.s1, qty=50, days_ago=200, status="draft")
        self.buy(big, self.s2, qty=7, days_ago=2, status="draft")
        p = Procurement(self.db, today=TODAY)
        self.assertEqual(p._on_order(self.ctx, big), 21)                    # 7 boxes of 3, not 57
        self.assertEqual(p._all_items(self.ctx, 1)["on_order"].get(big), 21)
        sug = {x["item_id"]: x for x in p.suggest(self.ctx, only_needed=False)}
        self.assertEqual(sug[big]["data"]["on_order"], 21)

    def test_a_hidden_item_stays_hidden_from_who_may_not_see_it(self):
        hid = self.item("Probe Hidden Draft")
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (hid,))
        self.buy(hid, self.s1, qty=5, days_ago=200, status="draft")
        self.assertIn(hid, [a["item_id"] for a in self.old_drafts()])
        staff = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.assertNotIn(hid, [a["item_id"] for a in self.plan(ctx=staff)["ask_about"]])

    def test_another_pharmacys_old_draft_is_not_listed(self):
        _, other = self.second_tenant()
        oit = cat.create_item(self.db, other, {"name_en": "Probe Other Draft", "public_price": 5000})
        osup = cat.create_supplier(self.db, other, name="مورد تاني")
        at = _day(200) + "T10:00:00.000Z"
        pid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no, invoice_date,"
                            " status, source_type, created_at) VALUES (?,?,?,?,?,?,'draft','manual',?)",
                            (pid, other.org_id, other.branch_id, osup, pid, at[:10], at))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id, qty,"
                            " bonus_qty, public_price, unit_net_price, match_status, match_method)"
                            " VALUES (?,?,?,1,'x',?,5,0,5000,4000,'confirmed','manual')", (new_id(), pid, other.org_id, oit))
        self.assertEqual(self.old_drafts(), [])
        self.assertEqual([a["item_id"] for a in self.old_drafts(pp.plan(self.db, other, today=TODAY, scope="all"))],
                         [oit])


class N5HospitalDemand(PlanBase):
    def setUp(self):
        super().setUp()
        self.it = self.item("Probe Hospital Item")
        with self.db.transaction():
            self.hosp = inv.get_or_create_batch(self.db, self.ctx, self.it, "H1", "2028-01-31", owner="hospital")
            self.ours = inv.get_or_create_batch(self.db, self.ctx, self.it, "P1", "2028-01-31")

    def move(self, lot, qty, kind, at):
        with self.db.transaction():
            self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, batch_id, qty_delta,"
                            " movement_type, ref_type, ref_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (new_id(), self.ctx.org_id, self.ctx.branch_id, self.it, lot, qty, kind, "sale",
                             new_id(), at))

    def monthly(self) -> dict:
        return demand.monthly(self.db, self.ctx, months=13, today=TODAY)["items"].get(self.it, {})

    def test_hospital_lot_sales_are_not_pharmacy_demand(self):
        for mo in MONTHS12:
            self.move(self.hosp, -40, "sale", f"{mo}-15T10:00:00.000Z")
        self.assertEqual(sum(v["units"] for v in self.monthly().values()), 0)   # develop: 480

    def test_a_hospital_lot_return_is_left_out_too(self):
        mo = MONTHS12[-1]
        self.move(self.ours, -30, "sale", f"{mo}-10T10:00:00.000Z")
        self.move(self.hosp, 10, "sale_return", f"{mo}-12T10:00:00.000Z")      # develop: 30 - 10 = 20
        self.assertEqual(self.monthly()[mo], {"units": 30, "events": 1})

    def test_pharmacy_lot_and_no_lot_sales_still_count(self):
        self.move(self.ours, -30, "sale", f"{MONTHS12[-1]}-10T10:00:00.000Z")
        self.move(None, -5, "sale", f"{MONTHS12[-2]}-10T10:00:00.000Z")       # a movement with no lot
        self.move(self.ours, 2, "sale_return", f"{MONTHS12[-2]}-11T10:00:00.000Z")
        got = {mo: v["units"] for mo, v in self.monthly().items()}
        self.assertEqual(got, {MONTHS12[-1]: 30, MONTHS12[-2]: 3})

    def test_the_usage_figures_leave_the_hospital_out_too(self):
        # _all_items (suggestions, stock health, smart order), _usage (an offer) and _usage_many (the purchase
        # entry's expiry check) give the pharmacy's 30, not 30 + 40 - 10
        at = _day(10) + "T10:00:00.000Z"
        self.move(self.ours, -30, "sale", at)
        self.move(self.hosp, -40, "sale", at)
        self.move(self.hosp, 10, "sale_return", at)
        p = Procurement(self.db, today=TODAY)
        self.assertEqual(p._all_items(self.ctx, 90)["sold"].get(self.it), 30)
        self.assertEqual(p._usage(self.ctx, self.it, 90)["sold_in_system"], 30)
        self.assertEqual(p._usage_many(self.ctx, [self.it], 90)[self.it]["sold_in_system"], 30)
        sug = {x["item_id"]: x for x in p.suggest(self.ctx, only_needed=False)}
        self.assertEqual(sug[self.it]["data"]["usage"]["sold_in_system"], 30)

    def test_the_plan_does_not_buy_for_the_hospital(self):
        # the review's case end to end: dispensed only from a hospital lot, 40 a month
        for mo in MONTHS12:
            self.move(self.hosp, -40, "sale", f"{mo}-15T10:00:00.000Z")
        self.assertNotIn(self.it, self.rows(scope="all"))                    # develop: regular, 40 to buy

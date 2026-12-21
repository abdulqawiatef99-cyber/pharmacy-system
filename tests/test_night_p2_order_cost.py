"""Night 05/12 P2: the split shows its money — cost per supplier group, the order total, and what taking the
cheaper supplier would have saved. Owner's spec for the purchases tool (docs/specs/04 §2): «تقارن عروض الموردين،
والأسعار، والخصومات، والبونص... وتكلفة الشراء الفعلية»، and «تعرض أسباب التوصية بكل مورد».
Read-only, synthetic data, costs.read only; nothing is ordered and no price changes."""
from datetime import date, timedelta
from fractions import Fraction

from app.catalog import service as cat
from app.core import accounts
from app.db import new_id
from app.procurement import demand
from app.procurement import purchase_plan as pp
from tests.helpers import OWNER_PW
from tests.test_api import APICase, H

TODAY = date(2026, 11, 22)
MONTHS12 = [f"{y:04d}-{m:02d}" for y, m in
            [(2025, 11), (2025, 12)] + [(2026, k) for k in range(1, 11)]]      # the 12 complete months before Nov 2026


class CostCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.a = cat.create_supplier(self.db, self.ctx, name="مورد أ")
        self.b = cat.create_supplier(self.db, self.ctx, name="مورد ب")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Augmentin 1g", "pack_size": 1,
                                                       "public_price": 10000})
        self.other = cat.create_item(self.db, self.ctx, {"name_en": "Panadol Extra", "public_price": 5000})
        # The money here is checked on synthetic deep discounts (40.00 of a 100.00 box is 60%, 2.00 is 98%): the
        # owner's plausibility switch (N1, off by default) stays off. It has its own tests in
        # tests/test_plan_implausible_discount.py.
        pp.set_discount_ceiling(self.db, self.ctx, enabled=False)

    def buy(self, item, supplier, *, net, public=10000, qty=10, bonus=0, days_ago=10, status="approved"):
        pid = new_id()
        at = (TODAY - timedelta(days=days_ago)).isoformat() + "T10:00:00.000Z"
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no,"
                            " invoice_date, status, source_type, approved_at, created_at)"
                            " VALUES (?,?,?,?,?,?,?,'manual',?,?)",
                            (pid, self.ctx.org_id, self.ctx.branch_id, supplier, pid, at[:10], status,
                             at if status == "approved" else None, at))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id,"
                            " qty, bonus_qty, public_price, unit_net_price, match_status, match_method)"
                            " VALUES (?,?,?,1,?,?,?,?,?,?,'confirmed','manual')",
                            (new_id(), pid, self.ctx.org_id, "x", item, qty, bonus, public, net))

    def cost(self, groups, client=None):
        return (client or self.c).post("/api/procurement/order-cost", json={"groups": groups}, headers=H)

    def group(self, supplier, *pairs):
        return {"supplier_id": supplier, "lines": [{"item_id": i, "packs": p} for i, p in pairs]}


class TestOrderCost(CostCase):
    def test_group_cost_total_and_the_saving_missed(self):
        self.buy(self.item, self.a, net=4000)
        self.buy(self.item, self.b, net=3600)
        r = self.cost([self.group(self.a, (self.item, 10))])
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["total"], 40000)                      # 10 boxes x 40.00
        g = body["groups"][0]
        self.assertEqual(g["cost"], 40000)
        self.assertEqual(g["unknown"], 0)
        self.assertEqual(g["items"][0]["cheaper"]["diff"], 4000)     # 10 x (40.00 - 36.00)
        self.assertEqual(g["items"][0]["cheaper"]["eff_unit"], 3600)

    def test_the_cheapest_supplier_has_no_saving_note(self):
        self.buy(self.item, self.a, net=4000)
        self.buy(self.item, self.b, net=3600)
        body = self.cost([self.group(self.b, (self.item, 10))]).json()
        self.assertEqual(body["groups"][0]["cost"], 36000)
        self.assertIsNone(body["groups"][0]["items"][0]["cheaper"])

    def test_groups_add_up(self):
        self.buy(self.item, self.a, net=4000)
        self.buy(self.other, self.b, net=2500)
        body = self.cost([self.group(self.a, (self.item, 3)), self.group(self.b, (self.other, 4))]).json()
        self.assertEqual([g["cost"] for g in body["groups"]], [12000, 10000])
        self.assertEqual(body["total"], 22000)
        self.assertEqual(body["suppliers"], 2)

    def test_a_supplier_with_no_purchase_is_counted_never_guessed(self):
        self.buy(self.item, self.a, net=4000)
        body = self.cost([self.group(self.b, (self.item, 5))]).json()
        self.assertEqual(body["groups"][0]["cost"], 0)
        self.assertEqual(body["groups"][0]["unknown"], 1)
        self.assertEqual(body["unknown"], 1)
        self.assertIsNone(body["groups"][0]["items"][0]["net_unit"])

    def test_a_line_with_no_supplier_has_no_price(self):
        self.buy(self.item, self.a, net=4000)
        body = self.cost([{"supplier_id": None, "lines": [{"item_id": self.item, "packs": 2}]}]).json()
        self.assertEqual(body["unknown"], 1)
        self.assertEqual(body["total"], 0)

    def test_a_suspended_supplier_is_not_a_saving(self):
        self.buy(self.item, self.a, net=4000)
        self.buy(self.item, self.b, net=3600)
        with self.db.transaction():
            self.db.execute("UPDATE suppliers SET is_active=0 WHERE id=?", (self.b,))
        body = self.cost([self.group(self.a, (self.item, 10))]).json()
        self.assertIsNone(body["groups"][0]["items"][0]["cheaper"])

    def test_the_newest_purchase_of_a_supplier_is_the_price(self):
        self.buy(self.item, self.a, net=5000, days_ago=30)
        self.buy(self.item, self.a, net=4000, days_ago=2)
        body = self.cost([self.group(self.a, (self.item, 1))]).json()
        self.assertEqual(body["groups"][0]["items"][0]["net_unit"], 4000)

    def test_bad_input_is_refused(self):
        self.assertEqual(self.cost([self.group(self.a, (self.item, 0))]).status_code, 422)
        self.assertEqual(self.cost([self.group(self.a, ("nope", 1))]).status_code, 404)
        self.assertEqual(self.cost([self.group("nope", (self.item, 1))]).status_code, 404)
        dup = {"supplier_id": self.a, "lines": [{"item_id": self.item, "packs": 1},
                                                {"item_id": self.item, "packs": 2}]}
        self.assertEqual(self.cost([dup]).status_code, 422)
        self.assertEqual(self.cost([]).json()["total"], 0)

    def test_only_who_may_read_costs(self):
        for role, name in (("assistant", "asst"), ("manager", "mgr")):
            accounts.add_user(self.db, self.ctx, username=name, full_name=name,
                              password="Assist-Pass-2026", role_code=role)
            other = self.client_for(name)
            self.assertEqual(self.cost([self.group(self.a, (self.item, 1))], client=other).status_code, 403)

    def client_for(self, username):
        from starlette.testclient import TestClient
        c = TestClient(self.app)
        self.http_login(username, OWNER_PW if username == "owner" else "Assist-Pass-2026", client=c)
        return c


class TestTheBonusAndTheSplit(CostCase):
    """Reviewer's case: public 100.00, 10 boxes; A at 40.00 with no bonus; B at 42.00 on 10+2. A looks cheaper per
    box and B is the cheaper box delivered (42.00 x 10 / 12 = 35.00). The money must follow the delivered box and
    must pick the supplier the split ranks first, so the two can never point two ways."""

    def setUp(self):
        super().setUp()
        demand._cache.clear()

    def months(self, item):
        with self.db.transaction():
            for mo in MONTHS12:
                y, m = int(mo[:4]), int(mo[5:])
                end = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).isoformat()
                self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start,"
                                " period_end, qty_base, source) VALUES (?,?,?,?,?,?,30,'manual')",
                                (new_id(), self.ctx.org_id, self.ctx.branch_id, item, f"{mo}-01", end))

    def test_the_bonus_decides_the_cheaper_box_and_the_split_agrees(self):
        self.buy(self.item, self.a, net=4000)
        self.buy(self.item, self.b, net=4200, bonus=2)
        self.months(self.item)
        demand._cache.clear()
        row = {r["item_id"]: r for r in pp.plan(self.db, self.ctx, today=TODAY)["rows"]}[self.item]
        self.assertEqual(row["best"]["supplier_id"], self.b)          # the split ranks B first: 10+2 at 42.00
        line = self.cost([self.group(self.a, (self.item, 10))]).json()["groups"][0]["items"][0]
        self.assertEqual(line["net_unit"], 4000)                      # A: 40.00 a box, no bonus
        self.assertEqual(line["eff_unit"], 4000)
        self.assertEqual(line["cheaper"]["supplier"], "مورد ب")
        self.assertEqual(line["cheaper"]["eff_unit"], 3500)           # B: 42.00 x 10 over 12 boxes
        self.assertEqual(line["cheaper"]["diff"], 5000)               # 10 x 5.00
        self.assertGreater(line["cheaper"]["bp"], line["bp"])         # same ranking as the split: 6500 vs 6000
        # the money is the discount the split ranks on, not a second opinion of its own
        self.assertEqual(line["eff_unit"], 10000 * (10000 - line["bp"]) // 10000)
        self.assertEqual(line["cheaper"]["eff_unit"], 10000 * (10000 - line["cheaper"]["bp"]) // 10000)
        # from B's side A's 40.00 is not a saving over a 35.00 box
        line_b = self.cost([self.group(self.b, (self.item, 10))]).json()["groups"][0]["items"][0]
        self.assertEqual(line_b["eff_unit"], 3500)
        self.assertIsNone(line_b["cheaper"])

    def test_a_price_carries_the_date_of_its_purchase(self):
        self.buy(self.item, self.a, net=4000, days_ago=200)
        self.buy(self.item, self.b, net=3600, days_ago=5)
        line = self.cost([self.group(self.a, (self.item, 1))]).json()["groups"][0]["items"][0]
        self.assertEqual(line["date"], (TODAY - timedelta(days=200)).isoformat())
        self.assertEqual(line["cheaper"]["date"], (TODAY - timedelta(days=5)).isoformat())

    def test_the_cheapest_box_wins_even_when_its_discount_is_lower(self):
        # reviewer's case: A eff 4000 bp 6000, B eff 4100 bp 6583 (its last purchase had a higher public price),
        # C eff 3900 bp 6100. Ranking by discount would pick B and miss C, which saves 1.00 a box.
        c = cat.create_supplier(self.db, self.ctx, name="مورد ج")
        self.buy(self.item, self.a, net=4000)
        self.buy(self.item, self.b, net=4100, public=12000)
        self.buy(self.item, c, net=3900)
        line = self.cost([self.group(self.a, (self.item, 10))]).json()["groups"][0]["items"][0]
        self.assertEqual(line["bp"], 6000)
        self.assertEqual(line["cheaper"]["supplier"], "مورد ج")
        self.assertEqual(line["cheaper"]["eff_unit"], 3900)
        self.assertEqual(line["cheaper"]["bp"], 6100)
        self.assertEqual(line["cheaper"]["diff"], 1000)              # 10 x 1.00

    def test_a_fractional_archive_quantity_does_not_break_the_price(self):
        # the archive reader keeps a fractional quantity as text (purchase_plan.py:438); the price must read it the
        # same way instead of raising and taking the whole route down with a 500
        self.assertEqual(pp._unit_price({"qty": "2.5", "bonus": 0, "unit_net_price": 4000})["eff"], 4000)
        self.assertEqual(pp._unit_price({"qty": "2.5", "bonus": "0.5", "unit_net_price": 4000})["eff"], 3333)
        self.assertIsNone(pp._unit_price({"qty": "غير رقم", "bonus": 0, "unit_net_price": 4000}))


class TestMoneyIsRoundedOnceAtTheLine(CostCase):
    """Codex P1 on #625: the delivered box price was rounded to the piaster before it was multiplied by the packs,
    so a fraction of a piaster a box became a whole piaster a box across an order (300 boxes of 66.66... cost
    20100 instead of 20000). Money is carried exact and rounded once, at the line."""

    def line(self, groups):
        return self.cost(groups).json()["groups"][0]["items"][0]

    def test_300_boxes_are_not_rounded_per_box(self):
        # one box at 2.00 with two free: 66.666... piasters a delivered box
        self.buy(self.item, self.a, net=200, qty=1, bonus=2)
        line = self.line([self.group(self.a, (self.item, 300))])
        self.assertEqual(line["eff_unit"], 67)                      # the screen still shows whole piastres, half up
        self.assertEqual(line["cost"], 20000)                       # not 300 x 67 = 20100
        self.assertEqual(self.cost([self.group(self.a, (self.item, 300))]).json()["total"], 20000)

    def test_the_saving_missed_is_rounded_once_too(self):
        self.buy(self.item, self.a, net=4000, qty=1, bonus=2)       # 40.00 a box, 1 + 2 free: 1333.33... delivered
        self.buy(self.item, self.b, net=1332, qty=10, bonus=0)      # 13.32 a box, the cheaper one
        line = self.line([self.group(self.a, (self.item, 300))])
        self.assertEqual(line["eff_unit"], 1333)                    # shown half up
        self.assertEqual(line["cheaper"]["eff_unit"], 1332)
        self.assertEqual(line["cheaper"]["diff"], 400)              # 300 x 1.3333..., not 300 x (1333 - 1332) = 300

    def test_every_quantity_and_price_fraction_rounds_once(self):
        # cost = round_half_up(net x qty / (qty + bonus) x packs), computed here from the purchase numbers alone
        cases = ((200, 1, 2), (4000, 5, 1), (1234, 7, 3), (999, 3, 0), (10000, 2, 1), (250, 4, 0))
        for n, (net, qty, bonus) in enumerate(cases):
            sup = cat.create_supplier(self.db, self.ctx, name=f"مورد {n}")
            item = cat.create_item(self.db, self.ctx, {"name_en": f"صنف {n}", "public_price": 10000})
            self.buy(item, sup, net=net, qty=qty, bonus=bonus)
            exact = Fraction(net) * Fraction(qty) / Fraction(qty + bonus)
            for packs in (1, 3, 7, 30, 300):
                with self.subTest(net=net, qty=qty, bonus=bonus, packs=packs):
                    body = self.cost([self.group(sup, (item, packs))]).json()
                    self.assertEqual(body["total"], int(exact * packs + Fraction(1, 2)))

    def test_a_saving_under_half_a_piaster_is_not_a_note(self):
        self.buy(self.item, self.a, net=733, qty=10, bonus=1)       # 666.36... a delivered box
        self.buy(self.item, self.b, net=666, qty=10, bonus=0)       # 666.00 a box, cheaper by a third of a piaster
        line = self.line([self.group(self.a, (self.item, 1))])
        self.assertEqual(line["eff_unit"], 666)
        self.assertIsNone(line["cheaper"])                          # nothing to save in whole piastres on 1 box
        self.assertEqual(self.line([self.group(self.a, (self.item, 300))])["cheaper"]["diff"], 109)   # 300 x 0.3636...

"""«التكلفة: كل علبة بخصمها» (ADR-032): the page the owner reads before he opens the switch, the switch over the API, and each
lot's own discount on his sale line and on the item's card once it is open. Invented data only.
"""
from __future__ import annotations

import json
import unittest
from base64 import b64decode
from dataclasses import replace
from datetime import date, timedelta
from io import BytesIO

from openpyxl import load_workbook
from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.catalog import card
from app.catalog.card import ensure_default_categories
from app.core import people
from app.core.clock import local_today
from app.core.errors import DomainError
from app.db import new_id
from app.finance import expenses
from app.inventory import adjust, layers, service as inv
from app.purchasing.service import Purchasing
from app.reports import cost_per_lot, hikma_claim as claims, invoices, service as reports
from tests.helpers import OWNER_PW, needs_browser, today
from tests.pos_browser import LOGIN, run_node
from tests.test_cost_layers import FAR, Case, month_year
from tests.test_cost_layers_month import Month

H = {"X-Requested-With": "pharm"}


class TestThePageSaysWhatHeWillGet(unittest.TestCase):
    def month(self, seed, on):
        class One(Month):
            def nothing(self):
                """A month that is lived and not tested."""
        One.seed = seed
        m = One("nothing")
        m.setUp()
        self.addCleanup(m.tearDown)
        ensure_default_categories(m.db)               # the stock report rounds each category on its own
        with m.db.transaction():
            for n, (item, _, _) in enumerate(m.items):
                m.db.execute("UPDATE items SET category_id=(SELECT id FROM categories ORDER BY sort LIMIT 1 OFFSET ?) WHERE id=?", (n % 5, item))
        if on:
            m.open_now()
        m.op_buy()
        for _ in range(260):              # not a number of movements: what comes back to two layers is two of them
            m.one()
        return m

    def test_the_same_month_closed_and_open(self):
        """The closed pharmacy's page names, to the piaster, the profit and the shelf of the one that had it open from the start."""
        for seed in (7, 8, 9):
            closed, opened = self.month(seed, False), self.month(seed, True)
            self.assertEqual(closed.done, {k: v for k, v in opened.done.items() if k != "line at its own cost"})
            page = cost_per_lot.report(closed.db, closed.ctx)
            now = page["months"][-1]
            t = today()
            theirs = expenses.profit(opened.db, opened.ctx, t, t)
            ours = expenses.profit(closed.db, closed.ctx, t, t)
            self.assertEqual((now["cost"], now["profit"]), (ours["cost"], ours["gross_profit"]))
            self.assertLessEqual(abs(now["cost_layers"] - theirs["cost"]), 1)        # the average is rounded once before the step
            self.assertEqual(page["shelf"]["value"], reports.stock_report(closed.db, closed.ctx)["value_cost"])
            self.assertEqual(page["shelf"]["value_layers"], reports.stock_report(opened.db, opened.ctx)["value_cost"])
            self.assertEqual(closed.db.one("SELECT count(*) n FROM cost_layers")["n"], 0)
            # and once it is open the page has one way to show
            theirs = cost_per_lot.report(opened.db, opened.ctx)
            self.assertEqual((theirs["state"], theirs["shelf"]["value"], theirs["shelf"]["difference"]), ("on", None, 0))
            self.assertEqual(theirs["shelf"]["value_layers"], reports.stock_report(opened.db, opened.ctx)["value_cost"])


class TestTheClaim(Case):
    def month(self, on):
        c = Case("run")
        c.setUp()
        self.addCleanup(c.tearDown)
        if on:
            c.open_now()
        his = new_id()
        with c.db.transaction():
            c.db.execute("INSERT INTO customers (id, org_id, name, credit_limit) VALUES (?,?,?,?)", (his, c.ctx.org_id, "عميل تجربة", 10_000_000))
        claims.save_settings(c.db, c.ctx, "shibin", his)
        x, y = c.item("Claimin Tab", pack=3), c.item("Otherin Tab")
        for item, net in ((x, 8000), (y, 7100), (x, 9100), (y, 8900), (x, 7000)):
            c.buy(item, 2, net)

        def sell(item, units, cash=False):
            sid = c.s.create(c.ctx, his)
            total = c.s.add_line(c.ctx, sid, item, units=units)["total"]
            f = c.s.safety_check(c.ctx, sid)
            return c.s.complete(c.ctx, sid, **({"paid_cash": total} if cash else {"on_credit": total}),
                                safety_decisions={i: "ok" for i in range(len(f))})
        sell(x, 7)
        sell(y, 1, cash=True)                                    # settled at the counter: in no claim
        back = sell(x, 5)
        c.s.return_items(c.ctx, back["id"], {back["lines"][0]["id"]: 2}, refund_method="credit", reason="مرتجع تجربة")
        sell(y, 2)
        return c

    def test_its_difference_is_the_claims_own(self):
        closed, opened = self.month(False), self.month(True)
        asked = [claims.claim(c.db, c.ctx, "shibin", today(), today())["due"] for c in (closed, opened)]
        self.assertNotEqual(*asked)
        page = cost_per_lot.report(closed.db, closed.ctx)["months"][-1]
        self.assertEqual([(c["title"], c["difference"]) for c in page["claims"]], [(claims.BRANCHES["shibin"][0], asked[1] - asked[0])])

    def test_a_pharmacy_with_no_claim_reads_nothing_of_it(self):
        x = self.item()
        for net in (8000, 9000):
            self.buy(x, 1, net)
        self.sell(x, 1)
        self.assertEqual([m["claims"] for m in cost_per_lot.report(self.db, self.ctx)["months"]], [[]])


class TestThePage(Case):
    def setUp(self):
        super().setUp()
        self.x = self.item("Pagein Tab")
        for net, supplier in ((8000, self.sup), (9000, self.sup2), (7000, self.sup)):
            self.buy(self.x, 1, net, supplier=supplier)

    def test_three_boxes_as_he_reads_them(self):
        self.sell(self.x, 1)
        adjust.adjust(self.db, self.ctx, self.x, qty_delta=1, batch_id=self.lot(self.x), reason="found")
        r = cost_per_lot.report(self.db, self.ctx)
        self.assertEqual((r["state"], r["can_switch"], r["next"]), ("off", True, layers.next_month(date.today()).isoformat()))
        self.assertEqual(r["months"][-1] | {"from": None, "to": None}, {
            "month": today()[:7], "from": None, "to": None, "revenue": 10000, "cost": 8000, "profit": 2000, "cost_layers": 8000,
            "profit_layers": 2000, "difference": 0, "claims": [], "refused": 0, "unknown_cost_lines": 0})
        self.assertEqual(r["shelf"], {"value": 24000, "value_layers": 23000, "difference": -1000, "estimated_units": 1, "unknown_units": 0})
        (row,) = r["items"]
        self.assertEqual((row["qty"], row["average_pack"], row["average_discount_bp"], row["shelf_difference"]), (3, 8000, 2000, -1000))
        self.assertEqual([(b["qty"], b["cost_pack"], b["discount_bp"], b["basis"], b["supplier"]) for b in row["boxes"]],
                         [(1, 9000, 1000, "invoice", "مورد تجربة ب"), (1, 7000, 3000, "invoice", "مورد تجربة أ"),
                          (1, 7000, 3000, "estimate", None)])
        self.assertEqual(row["boxes"][0]["day"], today())

    def test_the_shelf_is_rounded_as_the_stock_report_rounds_it(self):
        """Two items of 6.666666 in two categories are 6.67 and 6.67 there, not 13.33."""
        ensure_default_categories(self.db)
        for n in (0, 1):
            y = self.item(f"Thirdin {n} Tab", price=1200, pack=3)
            self.buy(y, 1, 1000, price=1200)
            self.sell(y, 1)
            with self.db.transaction():
                self.db.execute("UPDATE items SET category_id=(SELECT id FROM categories ORDER BY sort LIMIT 1 OFFSET ?) WHERE id=?", (n, y))
        shelf = cost_per_lot.report(self.db, self.ctx)["shelf"]
        self.assertEqual((shelf["value"], shelf["value_layers"], shelf["difference"]), (24000 + 2 * 667, 24000 + 2 * 667, 0))

    def test_a_discount_that_the_very_box_cannot_bear(self):
        """12% off 100.00 leaves 88.00: enough at the average of 80.00 and for a box of 80.00, too little for the one of 90.00."""
        def sell():
            sid = self.s.create(self.ctx)
            line = self.s.add_line(self.ctx, sid, self.x, units=1)["lines"][0]["id"]
            return self.finish(sid, self.s.update_line(self.ctx, sid, line, discount_bp=1200)["total"])
        first = sell()["id"]
        sell()
        refused = lambda: cost_per_lot.report(self.db, self.ctx)["months"][-1]["refused"]      # noqa: E731
        self.assertEqual(refused(), 1)
        with self.db.transaction():                                            # one from before the rule, under the average already
            self.db.execute("UPDATE sale_lines SET line_total=7000 WHERE sale_id=?", (first,))
        self.assertEqual(refused(), 1)
        self.buy(self.x, 1, 9000)
        self.sell(self.x, 1)                                                   # the box of 70.00: the one of 90.00 is next
        self.open_now()
        with self.assertRaises(DomainError) as no:
            sell()
        self.assertEqual(no.exception.code, "below_cost")                       # refused as it is typed

    def test_what_the_change_moved_is_said_once_it_is_open(self):
        sale = self.sell(self.x, 1)                                # charged the average, 80.00; the box itself cost 80.00
        dear = self.sell(self.x, 1)                                # charged 80.00; this one cost 90.00
        self.assertIsNone(cost_per_lot.report(self.db, self.ctx)["change"])
        self.open_now()
        self.assertIsNone(cost_per_lot.report(self.db, self.ctx)["change"])                           # nothing has moved yet
        for s in (sale, dear):
            self.s.return_items(self.ctx, s["id"], {s["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع علبة")
        r = cost_per_lot.report(self.db, self.ctx)
        self.assertEqual(r["change"], {"day": today(), "step": -1000, "back": 1000})                  # 70.00 for 80.00, then 90.00 for 80.00
        self.assertEqual(r["shelf"]["value_layers"], 24000)                                           # what the three were bought at

    def test_a_line_of_two_costs_is_no_difference_once_it_is_closed_again(self):
        """Codex on 972: a box of 80 and one of 90 on one line, sold while the boxes' own costs were read. Closed again, the page
        counted the two at the last one's cost."""
        self.open_now()
        sale = self.sell(self.x, 2)
        self.assertEqual(self.costs(sale), [(1, "80.000000"), (1, "90.000000")])
        with self.db.transaction():
            self.db.execute("UPDATE org_settings SET value=? WHERE org_id=? AND key=?", (
                json.dumps({"from": date.today().replace(day=1).isoformat(), "until": today()}), self.ctx.org_id, layers.KEY))
        now = cost_per_lot.report(self.db, self.ctx)["months"][-1]
        self.assertEqual((now["cost"], now["cost_layers"], now["difference"]), (17000, 17000, 0))

    def test_units_with_no_cost_at_all_are_told_apart(self):
        y = self.item("Nocostin Tab")
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=y, qty_delta=5, movement_type="opening")
        shelf = cost_per_lot.report(self.db, self.ctx)["shelf"]
        self.assertEqual((shelf["unknown_units"], shelf["value"], shelf["value_layers"]), (5, 24000, 24000))

    def test_a_voided_sale_is_in_neither_way(self):
        self.s.void(self.ctx, self.sell(self.x, 2)["id"], "اتعملت بالغلط")
        self.assertEqual(cost_per_lot.report(self.db, self.ctx)["months"], [])
        self.sell(self.x, 1)
        now = cost_per_lot.report(self.db, self.ctx)["months"][-1]
        self.assertEqual((now["cost"], now["cost_layers"]), (8000, 8000))

    def test_an_order_cancelled_in_the_next_month(self):
        """Boxes at 80.00 and 90.00, an order of last month at the average, brought back in this one: its month holds it both ways, and this one gives it back."""
        this = local_today().replace(day=1)
        before = this - timedelta(days=1)
        y = self.item("Pagelate Tab")
        self.buy(y, 1, 8000)
        self.buy(y, 3, 9000)
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, y, units=1)
        self.finish(sid, self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 0}})["total"])
        with self.db.transaction():                        # an invented ledger: the order was made last month
            at = before.isoformat() + "T12:00:00.000000Z"
            self.db.execute("DROP TRIGGER stock_movements_no_update")
            self.db.execute("UPDATE stock_movements SET created_at=? WHERE ref_id=?", (at, sid))
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (at, sid))
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        self.assertEqual([(m["cost"], m["cost_layers"], m["difference"], m["claims"], m["refused"]) for m in cost_per_lot.report(self.db, self.ctx)["months"]],
                         [(8750, 8000, 750, [], 0), (-8750, -8000, -750, [], 0)])

    def test_one_cost_is_no_difference(self):
        y = self.item("Samein Tab")
        self.buy(y, 4, 8000)
        self.sell(y, 2)
        r = cost_per_lot.report(self.db, self.ctx)
        self.assertNotIn(y, [i["item_id"] for i in r["items"]])

    def test_who_may_not_read_costs(self):
        people.add_user(self.db, self.ctx, username="help", full_name="مساعد", password="Help-Pass-2026", role_code="assistant")
        with self.assertRaises(DomainError):
            cost_per_lot.report(self.db, self.login("help", "Help-Pass-2026"))

    def test_his_sale_line_and_the_card(self):
        sid = self.s.create(self.ctx)
        line = self.s.add_line(self.ctx, sid, self.x, units=2)["lines"][0]
        self.assertNotIn("cost_lots", line)
        self.assertNotIn("boxes", card.card(self.db, self.ctx, self.x)["batches"][0])
        self.open_now()
        line = self.s.get(self.ctx, sid)["lines"][0]
        self.assertEqual([(l["qty"], l["cost_pack"], l["discount_bp"]) for l in line["cost_lots"]], [(1, 8000, 2000), (1, 9000, 1000)])
        self.assertEqual([[(b["qty"], b["discount_bp"]) for b in lot["boxes"]] for lot in line["item"]["batches"]],
                         [[(1, 2000), (1, 1000), (1, 3000)]])
        self.assertEqual((line["cost"], line["margin"]), (17000, 3000))
        c = card.card(self.db, self.ctx, self.x)
        self.assertEqual([(b["qty"], b["cost_pack"], b["discount_bp"]) for b in c["batches"][0]["boxes"]],
                         [(1, 8000, 2000), (1, 9000, 1000), (1, 7000, 3000)])
        self.assertEqual(c["avg_cost_pack"], 8000)

    def test_a_lot_sold_at_two_costs_is_one_lot_in_the_invoices_list(self):
        self.open_now()
        sale = self.sell(self.x, 2)
        self.assertEqual(self.costs(sale), [(1, "80.000000"), (1, "90.000000")])
        (row,) = invoices.report(self.db, self.ctx, date_from=today(), date_to=today(), with_lines=True)["rows"]
        self.assertEqual([e["qty"] for e in row["items"][0]["expiries"]], [2])
        self.assertEqual(row["profit"], 3000)

    def test_a_person_without_costs_sees_none_of_it(self):
        self.open_now()
        people.add_user(self.db, self.ctx, username="help", full_name="مساعد", password="Help-Pass-2026", role_code="assistant")
        his = self.login("help", "Help-Pass-2026")
        self.assertNotIn("boxes", card.card(self.db, his, self.x)["batches"][0])
        sid = self.s.create(his)
        line = self.s.add_line(his, sid, self.x, units=2)["lines"][0]
        self.assertEqual({"cost", "cost_unit", "cost_lots", "margin"} & set(line), set())


class Served(Case):
    def setUp(self):
        super().setUp()
        s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp, backup_dir=self.tmp / "backups")
        self.app = create_app(self.db, s, Purchasing(self.db, s))


class TestTheSwitchOverTheApi(Served):
    def enter(self, username, password):
        c = TestClient(self.app, headers=H)
        self.assertEqual(c.post("/api/auth/login", json={"username": username, "password": password}).status_code, 200)
        return c

    def test_the_owner_opens_it_and_a_manager_does_not(self):
        people.add_user(self.db, self.ctx, username="boss", full_name="مدير", password="Boss-Pass-2026", role_code="manager")
        owner, boss = self.enter("owner", OWNER_PW), self.enter("boss", "Boss-Pass-2026")
        self.assertEqual(boss.put("/api/settings/cost-per-lot", json={"enabled": True}).status_code, 403)
        for wrong in ({"enabled": 1}, {"enabled": "true"}, {}, []):
            self.assertEqual(owner.put("/api/settings/cost-per-lot", json=wrong).status_code, 422, wrong)
        self.assertEqual(owner.get("/api/reports/cost-per-lot").json()["state"], "off")
        r = owner.put("/api/settings/cost-per-lot", json={"enabled": True})
        self.assertEqual((r.status_code, r.json()["state"], r.json()["from"]), (200, "kept", layers.next_month(date.today()).isoformat()))
        self.assertEqual(owner.get("/api/reports/cost-per-lot").json()["state"], "kept")
        self.assertEqual(owner.put("/api/settings/cost-per-lot", json={"enabled": False}).json()["state"], "off")


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item, sale] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { errors: [] };
  p.on('pageerror', (e) => out.errors.push(String(e)));
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/owner-reports'); await p.waitForSelector("a[href='#/cost-per-lot']");
  await p.click("a[href='#/cost-per-lot']"); await p.waitForSelector('#cplItems tbody tr');
  const text = (q) => p.$$eval(q, (l) => l.map((x) => x.innerText.replace(/\s+/g, ' ').trim()));
  out.totals = await text('#cplTotals tbody tr'); out.items = await text('#cplItems tbody tr td');
  out.box = (await text('#cplBox'))[0];
  const [file] = await Promise.all([p.waitForEvent('download'), p.click('[data-xl="cpl"]')]);
  out.name = file.suggestedFilename(); out.file = require('fs').readFileSync(await file.path()).toString('base64');
  out.wide = await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
  await p.click('[data-cpl-ask]'); out.asks = (await text('#cplSwitch'))[0];
  await p.click('[data-cpl-no]'); out.no = (await text('#cplSwitch'))[0];
  await p.click('[data-cpl-ask]'); await p.click("[data-cpl='1']"); await p.waitForSelector('#cplSwitch .b-info');
  out.kept = (await text('#cplSwitch'))[0];
  await p.setViewportSize({ width: 390, height: 844 });
  out.phone = await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

OPEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item, sale] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  const text = (q) => p.$$eval(q, (l) => l.map((x) => x.innerText.replace(/\s+/g, ' ').trim())), out = {};
  await p.goto(base + '/#/items/' + item); await p.waitForSelector('#adjForm');
  out.card = (await text('#app table')).find((t) => t.includes('التكلفة وخصم الشراء'));
  await p.goto(base + '/#/pos'); await p.waitForSelector('.line-cost');
  out.line = (await text('.line-cost'))[0]; out.lots = (await text('.line-note'))[0];
  out.height = await p.$eval('.line-cost', (x) => Math.round(x.parentElement.getBoundingClientRect().height / parseFloat(getComputedStyle(x).lineHeight)));
  await p.goto(base + '/#/cost-per-lot'); await p.waitForSelector('#cplTotals');
  out.on = (await text('#cplSwitch'))[0]; out.box = (await text('#cplBox'))[0];
  await p.goto(base + '/#/sales/' + sale); await p.waitForSelector('[data-ret]');
  out.sold = await text('td.muted');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheScreen(Served):
    def setUp(self):
        super().setUp()
        self.x = self.item("Screenin Tab")
        for net in (8000, 9500, 7000):
            self.buy(self.x, 1, net)

    def test_he_reads_it_and_opens_it(self):
        self.sell(self.x, 1)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item("Nocostin Tab"), qty_delta=5, movement_type="opening")
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        first = layers.next_month(date.today()).strftime("%d/%m/%Y")
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["totals"][0], "قيمة الرصيد النهارده بالتكلفة 163.33 165.00 +1.67")
        self.assertIn("18.33 20.00 +1.67", out["totals"][1])
        self.assertIn("5 وحدة على الرف من غير تكلفة خالص", out["box"])
        self.assertTrue(out["totals"][2].endswith(" 0 0 —"), out["totals"])          # no discount would have been refused
        self.the_file_says_what_the_page_says(out)
        self.assertEqual(out["items"][-2], "81.67 (18.3%)")
        self.assertIn("95.00 (5%)", out["items"][-1])
        self.assertEqual((out["wide"], out["phone"]), (True, True))
        self.assertIn(first, out["asks"])
        self.assertIn("الطريقة الحالية: المتوسط", out["no"])
        self.assertIn(first, out["kept"])
        self.assertEqual(layers.status(self.db, self.ctx.org_id)["state"], "kept")

    def the_file_says_what_the_page_says(self, out):
        book = load_workbook(BytesIO(b64decode(out["file"])))
        rows = [[c for c in r if c is not None] for sheet in book for r in sheet.iter_rows(values_only=True)]
        self.assertEqual(out["name"], "التكلفة  كل علبة بخصمها.xlsx")
        self.assertIn(["قيمة الرصيد النهارده بالتكلفة", 163.33, 165, 1.67], rows)
        self.assertIn([18.33, 20, 1.67], [r[1:] for r in rows if r and str(r[0]).startswith("مجمل الربح في")])
        (item,) = [r for r in rows if r and r[0] == "Screenin Tab"]
        self.assertEqual(item[1:5], [2, 1.67, 1.67, 81.67])
        self.assertIn("1 وحدة × 95.00 (5%)", item[5])

    def test_once_it_is_open(self):
        self.open_now()
        y = self.item("Soldin Tab")
        for net in (8000, 9500):
            self.buy(y, 1, net)
        sold = self.sell(y, 2)
        self.assertEqual(len(self.costs(sold)), 2)
        self.s.add_line(self.ctx, self.s.create(self.ctx), self.x, units=2)
        out = run_node(self, OPEN, "owner", OWNER_PW, self.x, sold["id"])
        self.assertIn(f"{month_year(FAR)}: 2", out["sold"])       # one lot, though two rows in the books
        self.assertNotIn("الطريقتين بيدّوا نفس الأرقام", out["box"])
        self.assertIn("فرق قيمة الرصيد في أول يوم", out["box"])
        self.assertIn("80.00 (20%)", out["card"])
        self.assertIn("70.00 (30%)", out["card"])
        self.assertIn("175.00", out["line"])
        self.assertIn("(20%, 5%, 30%)", out["lots"])             # beside its lot, not on the balance's line
        self.assertEqual(out["height"], 1)                       # which stays one line high
        self.assertIn("شغّالة", out["on"])


if __name__ == "__main__":
    unittest.main()

"""مرتجع المورد بالعلبة الكاملة بس، لكل الناس — كلام المالك 05/12/2026 (وأعاده 15/12/2026: شاشة «مرتجع جديد
للمورد» كانت «بايظة جدا»): «مفيش مرتجع بالشريط لمورد لاننا بنشتري برضه بالعلبة ... و المرتجع يكون نفس العلبة
بتاعة المورد اللي دخلت ع فاتورة الشرا بتاعته بنفس الخصم اللي جاي منه و مينفعش نعمل مرتجع ب عدد علب اكتر من
اللي اشتريناه من نفس المورد».

Before, only the owner (purchases.return_by_box) could return by the box; everyone else returned strips. Now a
multi-unit item goes back in whole boxes for every user, a strip is refused by the server, and the screen, the
invoice return and the slip count boxes. Reference case: an item of 3 strips a box, 10 boxes bought at 160.00
less a 56.70 invoice discount = 1,543.30, so a box is 154.33 after the discount, and 2 boxes are 308.66 — a figure
that is not a whole number of piasters a strip (51.443...), so the box is priced as a box. Synthetic data only.
"""
from dataclasses import replace
from datetime import date, timedelta

from starlette.testclient import TestClient

from app import config
from app.catalog import service as cat
from app.core import people
from app.core.errors import Conflict, ValidationFailed
from app.inventory import service as inv
from app.procurement import returns, suppliers as sup
from app.purchasing.service import Purchasing
from tests.helpers import needs_browser, OWNER_PW
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"
FUT = (date.today() + timedelta(days=400)).isoformat()
BOX = 15433                     # 154.33 a box after the invoice discount


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد الشرايط")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Strip tab", "pack_size": 3, "public_price": 16000})
        self.inv = self.buy(self.sup, self.item, "INV-1", "S1", 10, 16000, extra_discount=5670)
        people.add_user(self.db, self.ctx, username="pharm1", full_name="Pharmacist", password=PW,
                        role_code="pharmacist")
        self.pharm = self.login("pharm1", PW)

    def buy(self, supplier, item, no, batch_no, boxes, unit_net, extra_discount=0):
        inv_id = self.p.create_manual(self.ctx, supplier_id=supplier)
        v = self.p.get(self.ctx, inv_id)["invoice"]["version"]
        self.p.update_header(self.ctx, inv_id, {"invoice_no": no, "invoice_date": date.today().isoformat(),
                                                "extra_discount": extra_discount}, v)
        v = self.p.get(self.ctx, inv_id)["invoice"]["version"]
        self.p.add_line(self.ctx, inv_id, {"item_id": item, "qty": boxes, "bonus_qty": 0, "public_price": unit_net,
                                           "discount_bp": 0, "unit_net_price": unit_net,
                                           "line_total": boxes * unit_net, "batch_no": batch_no, "expiry_date": FUT}, v)
        self.p.approve(self.ctx, inv_id, self.p.get(self.ctx, inv_id)["invoice"]["version"])
        return inv_id

    def batch(self, item=None):
        return self.db.one("SELECT batch_id FROM stock_movements WHERE org_id=? AND item_id=? AND movement_type='purchase'"
                           " ORDER BY rowid DESC LIMIT 1", (self.ctx.org_id, item or self.item))["batch_id"]

    def on_hand(self, item=None):
        return inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, item or self.item, self.batch(item))

    def balance(self):
        return sup.balance(self.db, self.ctx.org_id, self.sup)

    def state(self):
        return (self.on_hand(), self.balance(), self.db.one("SELECT count(*) n FROM supplier_returns")["n"],
                self.db.one("SELECT count(*) n FROM stock_movements WHERE movement_type='supplier_return'")["n"])

    def ret(self, ctx, **line):
        return returns.create(self.db, ctx, self.sup, [{"item_id": self.item, "batch_id": self.batch(),
                                                        "reason": "expired", **line}])

    def lines_of(self, rid):
        return [(r["qty_base"], r["unit_value"]) for r in self.db.all(
            "SELECT qty_base, unit_value FROM supplier_return_lines WHERE return_id=? ORDER BY rowid", (rid,))]

    def total_of(self, rid):
        return self.db.one("SELECT total FROM supplier_returns WHERE id=?", (rid,))["total"]


class TestAStripIsRefused(Base):
    def test_one_strip_of_a_three_strip_item_is_refused_for_the_owner_and_the_pharmacist(self):
        before = self.state()
        for ctx in (self.ctx, self.pharm):
            with self.assertRaises(ValidationFailed) as e:
                self.ret(ctx, qty_base=1)
            self.assertEqual(e.exception.code, "return_whole_box")
            self.assertIn("بالعلبة الكاملة فقط", e.exception.message)
            self.assertEqual(e.exception.details, {"pack_size": 3, "qty_base": 1})
        with self.assertRaises(ValidationFailed):            # 4 strips: a box and a strip, still not whole boxes
            self.ret(self.ctx, qty_base=4)
        self.assertEqual(self.state(), before)                # nothing left the shelf, nothing credited

    def test_the_save_route_answers_422_in_arabic(self):
        c = TestClient(self.app)
        self.http_login("pharm1", PW, client=c)
        before = self.state()
        r = c.post("/api/supplier-returns", headers=H,
                   json={"supplier_id": self.sup, "lines": [{"item_id": self.item, "batch_id": self.batch(),
                                                             "qty_base": 1, "reason": "expired"}]})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "return_whole_box")
        self.assertIn("«Strip tab» يُرجع للمورد بالعلبة الكاملة فقط (العلبة فيها 3 وحدة)",
                      r.json()["error"]["message"])
        self.assertEqual(self.state(), before)

    def test_a_strip_from_the_invoice_return_is_refused_too(self):
        line = returns.from_invoice(self.db, self.ctx, self.sup, "INV-1")["lines"][0]
        with self.assertRaises(ValidationFailed) as e:
            returns.create_from_invoice(self.db, self.pharm, self.sup, self.inv,
                                        [{"purchase_line_id": line["id"], "paid_units": 1, "reason": "expired"}])
        self.assertEqual(e.exception.code, "return_whole_box")
        r = returns.create_from_invoice(self.db, self.ctx, self.sup, self.inv,
                                        [{"purchase_line_id": line["id"], "paid_units": 3, "reason": "expired"}])
        self.assertEqual((r["total"], self.on_hand()), (BOX, 27))     # one box at 154.33, 3 strips off the shelf


class TestBoxesForEveryone(Base):
    def test_the_pharmacist_returns_two_boxes_at_twice_the_box_price_after_the_discount(self):
        before = self.balance()
        r = self.ret(self.pharm, qty_packs=2)
        self.assertEqual(self.total_of(r["id"]), 2 * BOX)                  # 308.66, the invoice's net box price
        self.assertEqual(sum(q for q, _ in self.lines_of(r["id"])), 6)    # 2 boxes = 6 strips, stock in base units
        self.assertEqual(sum(q * v for q, v in self.lines_of(r["id"])), 2 * BOX)
        self.assertEqual(self.on_hand(), 24)
        self.assertEqual(self.balance(), before - 2 * BOX)

    def test_six_strips_sent_as_units_are_the_same_two_boxes(self):
        r = self.ret(self.ctx, qty_base=6)
        self.assertEqual((r["total"], self.on_hand()), (2 * BOX, 24))

    def test_the_cap_route_answers_the_pharmacist(self):
        c = TestClient(self.app)
        self.http_login("pharm1", PW, client=c)
        cap = c.get(f"/api/supplier-returns/cap?supplier={self.sup}&item={self.item}&batch={self.batch()}", headers=H)
        self.assertEqual(cap.status_code, 200, cap.text)
        self.assertEqual((cap.json()["pack_size"], cap.json()["left_boxes"]), (3, 10))
        self.assertEqual(returns.cap_for(self.db, self.ctx, self.sup, self.item, self.batch())["box_value"], BOX)

    def test_no_more_boxes_than_were_bought_from_this_supplier(self):
        before = self.state()
        with self.assertRaises(Conflict) as e:
            self.ret(self.pharm, qty_packs=11)
        self.assertEqual(e.exception.code, "return_exceeds_bought")
        self.assertEqual(self.state(), before)
        self.ret(self.pharm, qty_packs=9)
        with self.assertRaises(Conflict) as e:
            self.ret(self.pharm, qty_base=6)                             # 2 boxes as strips: only 1 left
        self.assertEqual(e.exception.code, "return_exceeds_bought")
        self.assertEqual(e.exception.details["left_boxes"], 1)

    def test_a_typed_box_value_credits_boxes_times_that_value(self):
        r = self.ret(self.ctx, qty_packs=2, box_value=15000)
        self.assertEqual(self.total_of(r["id"]), 30000)
        self.assertEqual(sum(q * v for q, v in self.lines_of(r["id"])), 30000)
        with self.assertRaises(ValidationFailed):
            self.ret(self.ctx, qty_packs=1, box_value=15000, unit_value=5000)    # one figure, not two


class TestATypedBoxValueWithoutInvoice(Base):
    def test_a_box_value_above_the_cost_of_opening_stock_needs_a_reason_and_the_approval(self):
        # stock no invoice traces keeps the no-invoice cap (review c12), read for the whole boxes: 3 strips at
        # 15.00 cost are 45.00 a box, so 45.00 goes through and 45.01 needs a written reason and the approval
        from decimal import Decimal
        from app.core.errors import DomainError
        it = cat.create_item(self.db, self.ctx, {"name_en": "Opening strips", "pack_size": 3, "public_price": 6000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=9, movement_type="opening",
                              unit_cost=Decimal("15"))
        ok = returns.create(self.db, self.ctx, self.sup, [{"item_id": it, "qty_packs": 1, "box_value": 4500,
                                                           "reason": "expired"}], explicit_unit_values=True)
        self.assertEqual(ok["total"], 4500)
        with self.assertRaises(DomainError) as e:
            returns.create(self.db, self.ctx, self.sup, [{"item_id": it, "qty_packs": 1, "box_value": 4501,
                                                          "reason": "expired"}], explicit_unit_values=True)
        self.assertEqual(e.exception.code, "reason_required")
        self.assertIn("قيمة المرتجع (45.01 ج)", e.exception.message)
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, it, None), 6)


class TestBoxValueRefusals(Base):
    def test_a_negative_or_broken_box_value_is_refused_and_nothing_moves(self):
        before = self.state()
        for bad in (-1, 1.5, "100", True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationFailed) as e:
                    self.ret(self.ctx, qty_packs=1, box_value=bad)
                self.assertIn(e.exception.message, ("قيمة العلبة غير صحيحة",))
        self.assertEqual(self.state(), before)

    def test_a_box_value_from_who_may_not_see_values_is_refused_403(self):
        c = TestClient(self.app)
        self.http_login("pharm1", PW, client=c)
        before = self.state()
        r = c.post("/api/supplier-returns", headers=H,
                   json={"supplier_id": self.sup, "lines": [{"item_id": self.item, "batch_id": self.batch(),
                                                             "qty_packs": 1, "box_value": 99999, "reason": "expired"}]})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.state(), before)


class TestABoxFromTwoReceiptsIsOneBoxOnTheSlip(Base):
    def test_one_box_drawn_from_two_invoices_of_the_same_lot_prints_as_one_box(self):
        # the lot came on two invoices of this supplier; one strip of the first was sold, so the box that goes back
        # takes 2 strips from the first receipt and 1 from the second: one row, «1 علبة», not «0 علبة + 2 وحدة»
        item = cat.create_item(self.db, self.ctx, {"name_en": "Two receipts", "pack_size": 3, "public_price": 900})
        self.buy(self.sup, item, "R-1", "L1", 1, 900)
        self.buy(self.sup, item, "R-2", "L1", 2, 900)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=-1, batch_id=self.batch(item),
                              movement_type="sale", ref_type="sale", ref_id="synthetic")
        r = returns.create(self.db, self.ctx, self.sup, [{"item_id": item, "batch_id": self.batch(item),
                                                          "qty_packs": 1, "reason": "expired"}])
        lines = returns.get(self.db, self.ctx, r["id"])["lines"]
        self.assertGreater(len({l["purchase_line_id"] for l in lines}), 1)      # it did span two receipts
        rows = returns.slip_lines(lines)
        self.assertEqual([(x["qty_text"], x["value"]) for x in rows], [("1 علبة", r["total"])])


class TestOneUnitABoxIsUnchanged(Base):
    def test_seven_units_of_a_one_unit_item(self):
        single = cat.create_item(self.db, self.ctx, {"name_en": "Bottle", "pack_size": 1, "public_price": 2000})
        self.buy(self.sup, single, "INV-B", "BT1", 10, 1500)
        r = returns.create(self.db, self.pharm, self.sup, [{"item_id": single, "batch_id": self.batch(single),
                                                            "qty_base": 7, "reason": "expired"}])
        self.assertEqual(self.total_of(r["id"]), 7 * 1500)
        self.assertEqual(self.lines_of(r["id"]), [(7, 1500)])
        self.assertEqual(self.on_hand(single), 3)


class TestTheSlipCountsBoxes(Base):
    def test_the_printed_slip_shows_two_boxes_and_their_value(self):
        r = self.ret(self.ctx, qty_packs=2)
        self.http_login()
        page = self.c.get(f"/supplier-return/{r['id']}")
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("<th>الكمية (علبة)</th>", page.text)
        self.assertIn("<td>2 علبة</td>", page.text)                    # one row, not 4 + 2 strips
        self.assertNotIn("الكمية (وحدة)", page.text)
        self.assertIn("<td>154.33</td>", page.text)                    # the box price
        self.assertIn("<td>308.66</td>", page.text)
        rows = returns.slip_lines(returns.get(self.db, self.ctx, r["id"])["lines"])
        self.assertEqual([(x["qty_text"], x["box_price"], x["value"]) for x in rows], [("2 علبة", BOX, 2 * BOX)])


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item, sup] = process.argv.slice(1);
""" + __import__("tests.pos_browser", fromlist=["LOGIN"]).LOGIN + r"""
  let sent = null;
  await p.route('**/api/supplier-returns', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    sent = JSON.parse(route.request().postData());
    return route.fulfill({ status: 422, json: { error: { code: 'x', message: 'stop' } } });
  });
  await p.goto(base + '/#/supplier-returns?item=' + item);
  await p.waitForSelector('#srLines [data-sq="0"]');
  await p.selectOption('#srSup', sup);
  await p.waitForFunction(() => document.querySelector('#srLines [data-sv="0"]')?.value === '154.33');
  const head = await p.locator('#srNew thead').innerText();
  const lots = await p.locator('#srLines [data-sb="0"] option').allInnerTexts();
  const short = await p.locator('#srLines [data-sr-short="0"]').count();
  const units = await p.locator('#srLines [data-su]').count();
  await p.fill('#srLines [data-sq="0"]', '2');
  await p.locator('#srLines [data-sq="0"]').dispatchEvent('change');
  await p.waitForFunction(() => document.querySelector('#srTot').textContent.includes('308.66'));
  const total = await p.locator('#srTot').innerText();
  await p.click('#srGo');
  for (let i = 0; i < 50 && !sent; i++) await p.waitForTimeout(100);
  console.log(JSON.stringify({ head, lots, short, units, total, sent }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


ZERO = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item, sup] = process.argv.slice(1);
""" + __import__("tests.pos_browser", fromlist=["LOGIN"]).LOGIN + r"""
  const asked = [], answers = [null, 'المورد لا يعوّض هذه التشغيلة'];       // he presses cancel first, then writes why
  p.on('dialog', async (d) => { asked.push(d.message()); const a = answers.shift(); await (a == null ? d.dismiss() : d.accept(a)); });
  await p.goto(base + '/#/supplier-returns?item=' + item);
  await p.waitForSelector('#srLines [data-sq="0"]');
  await p.selectOption('#srSup', sup);
  await p.waitForFunction(() => document.querySelector('#srLines [data-sv="0"]')?.value === '154.33');
  await p.fill('#srLines [data-sv="0"]', '0'); await p.locator('#srLines [data-sv="0"]').dispatchEvent('change');
  const answer = () => p.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/api/supplier-returns'));
  let [r] = await Promise.all([answer(), p.click('#srGo')]);
  const refused = r.status();
  await p.waitForTimeout(400);
  const stays = p.url().includes('?item=');
  await p.click('#srGo');
  r = await p.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/api/supplier-returns') && r.status() < 300);
  console.log(JSON.stringify({ asked, refused, stays, sent: JSON.parse(r.request().postData()).lines }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreen(Base):
    def test_a_value_typed_as_zero_asks_why_and_sends_the_answer(self):
        """Independent review of 922: the reason of a zero is asked for itself, not read off the representative's name."""
        from tests.pos_browser import run_node
        out = run_node(self, ZERO, "owner", OWNER_PW, self.item, self.sup)
        self.assertEqual((out["refused"], out["stays"], len(out["asked"])), (422, True, 2), out)
        self.assertIn("154.33", out["asked"][0])
        self.assertEqual(out["sent"][0]["zero_reason"], "المورد لا يعوّض هذه التشغيلة")
        done = self.db.one("SELECT total FROM supplier_returns ORDER BY rowid DESC LIMIT 1")
        self.assertEqual(done["total"], 0)

    def test_two_lines_of_one_item_are_each_asked_once(self):
        """The answer went on the first line whichever was asked about: seven questions, and nothing saved."""
        from tests.pos_browser import run_node
        script = ZERO.replace("answers = [null, 'المورد لا يعوّض هذه التشغيلة']", "answers = ['سبب الأولى', 'سبب التانية', 'زيادة']") \
            .replace("await p.fill('#srLines [data-sv=\"0\"]', '0'); await p.locator('#srLines [data-sv=\"0\"]').dispatchEvent('change');", """
  await p.fill('#srQ', 'Strip'); await p.locator('[data-pick]').first().click(); await p.waitForSelector('#srLines [data-sv="1"]');
  await p.waitForFunction(() => document.querySelector('#srLines [data-sv="1"]')?.value === '154.33');
  for (const n of [0, 1]) { await p.fill(`#srLines [data-sv="${n}"]`, '0'); await p.locator(`#srLines [data-sv="${n}"]`).dispatchEvent('change'); }""") \
            .replace("  const refused = r.status();\n  await p.waitForTimeout(400);\n  const stays = p.url().includes('?item=');\n  await p.click('#srGo');\n", "  const refused = r.status(), stays = true;\n")
        out = run_node(self, script, "owner", OWNER_PW, self.item, self.sup)
        self.assertEqual(len(out["asked"]), 2, out)
        self.assertEqual([x["zero_reason"] for x in out["sent"]], ["سبب الأولى", "سبب التانية"])

    def test_an_item_with_no_cost_asks_for_the_value_of_a_box(self):
        from tests.pos_browser import run_node
        bare = cat.create_item(self.db, self.ctx, {"name_en": "Bare tab", "pack_size": 3, "public_price": 5500})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=bare, qty_delta=6, movement_type="opening")
        script = ZERO.replace("answers = [null, 'المورد لا يعوّض هذه التشغيلة']", "answers = [null, '20.50']") \
            .replace("=== '154.33'", "!== undefined").replace("await p.fill('#srLines [data-sv=\"0\"]', '0'); await p.locator('#srLines [data-sv=\"0\"]').dispatchEvent('change');", "")
        out = run_node(self, script, "owner", OWNER_PW, bare, self.sup)
        self.assertEqual((out["refused"], len(out["asked"]), out["sent"][0]["box_value"]), (422, 2, 2050), out)
        self.assertEqual(self.db.one("SELECT total FROM supplier_returns ORDER BY rowid DESC LIMIT 1")["total"], 2050)

    def test_the_new_return_screen_counts_boxes(self):
        from tests.pos_browser import run_node
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.item, self.sup)
        self.assertIn("الكمية (علبة)", out["head"])
        self.assertIn("قيمة العلبة (ج)", out["head"])
        self.assertNotIn("وحدة", out["head"])
        self.assertEqual(out["units"], 0)                         # no «علبة / وحدة» choice, the owner included
        self.assertEqual(out["lots"], [f"تشغيلة S1 — صلاحية {FUT[5:7]}/{FUT[:4]} — متاح 10 علبة"])
        self.assertEqual(out["short"], 0)                         # 30 strips are 10 whole boxes
        self.assertIn("308.66", out["total"])
        line = out["sent"]["lines"][0]
        self.assertEqual(line.get("qty_packs"), 2)
        self.assertNotIn("qty_base", line)

    def test_strips_that_make_no_box_are_said_plainly_and_a_lot_without_number_is_named(self):
        from tests.pos_browser import run_node
        with self.db.transaction():                               # one strip sold: 29 left, 9 boxes and 2 strips;
                                                                  # and 2 strips of opening stock with no lot
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=-1, batch_id=self.batch(),
                              movement_type="sale", ref_type="sale", ref_id="synthetic")
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=2, batch_id=None,
                              movement_type="opening", ref_type="opening", ref_id="synthetic")
        script = SCREEN.replace("const head = await", "const shortText = await p.locator('#srLines [data-sr-short=\"0\"]').innerText();\n  const head = await") \
                       .replace("short, units", "short, shortText, units")
        out = run_node(self, script, "owner", OWNER_PW, self.item, self.sup)
        self.assertIn("من غير رقم تشغيلة ولا صلاحية (اتسجل كده في فاتورة الشراء) — متاح 0 علبة + 2 وحدة", out["lots"])
        self.assertIn("فيه 2 وحدة مايكملوش علبة: مايترجعوش للمورد", out["shortText"])

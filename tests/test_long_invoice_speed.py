"""Long invoices (500 lines) stay quick to work on, in the sale and in the purchase (owner's note 59 and 63).

Two kinds of proof. The number of database reads per line is counted: it is the same on every machine, so it catches a
change that makes each line dearer. The time is measured with a wide limit: it only fails when a person would really
stand waiting. Measured on 22/12/2026 (two busy cores): the 501st sale line 0.5 s, 18 reads for each line already on
the invoice, because one change reads the whole invoice three times; the 501st purchase line 0.04 s, 3 reads for each.
23/12/2026, measured as he works (one scan each second, machine and page five times slower): the screen was 35 s behind
the scanner at the 100th line. A sale is now read once for each change, each table once for all its lines, and the
screen draws only the lines that changed.
"""
import time
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from app.catalog import service as catalog
from app.db import new_id
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.safety import dispensing
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_perf_queries import QueryRecorder

LINES = 500
EXPIRY = (date.today() + timedelta(days=700)).isoformat()


class LongInvoiceCase(APICase):
    def items(self, count):
        out = []
        for i in range(count):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Probe Item {i:03}", "pack_size": 2,
                                                           "public_price": 1000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", EXPIRY)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
            out.append(item)
        return out

    def copy_line(self, table, line_id, items):
        """The invoice's own first line written again for each item: 500 real adds would take minutes, and it is the
        next one that is measured here."""
        row = dict(self.db.one(f"SELECT * FROM {table} WHERE id=?", (line_id,)))
        with self.db.transaction():
            for n, item in enumerate(items, row["line_no"] + 1):
                new = {**row, "id": new_id(), "line_no": n, "item_id": item}
                if "client_ref" in new:
                    new["client_ref"] = None
                self.db.execute(f"INSERT INTO {table} ({', '.join(new)}) VALUES ({', '.join('?' * len(new))})",
                                tuple(new.values()))

    def reads(self, action):
        seen = []
        self.db.conn.set_trace_callback(seen.append)
        start = time.perf_counter()
        try:
            result = action()
        finally:
            took = time.perf_counter() - start
            self.db.conn.set_trace_callback(None)
        return result, len(seen), took

    def sale(self, items):
        sales = Sales(self.db)
        sid = sales.create(self.ctx)
        first = sales.add_line(self.ctx, sid, items[0], packs=1)["lines"][0]["id"]
        self.copy_line("sale_lines", first, items[1:])
        return sales, sid

    def purchase(self, items):
        purchases = Purchasing(self.db, self.s)
        supplier = self.db.one("SELECT id FROM suppliers WHERE org_id=?", (self.ctx.org_id,))["id"]
        inv = purchases.create_manual(self.ctx, supplier_id=supplier)
        first = purchases.add_line(self.ctx, inv, self.paper(items[0]), None, picked=True)["lines"][0]["id"]
        self.copy_line("purchase_invoice_lines", first, items[1:])
        return purchases, inv

    @staticmethod
    def paper(item):
        return {"item_id": item, "raw_name": "Probe", "qty": 1, "public_price": 1000, "unit_net_price": 800,
                "expiry_date": EXPIRY}


class TestEachLineCostsTheSame(LongInvoiceCase):
    def per_line(self, build, add):
        """How many reads each line already on the invoice adds to the next add."""
        items = self.items(61)
        counts = []
        for size in (20, 60):
            service, doc = build(items[:size])
            result, reads, _ = self.reads(lambda: add(service, doc, items[size]))
            self.assertEqual(len(result["lines"]), size + 1)
            counts.append(reads)
        return (counts[1] - counts[0]) / 40

    def test_a_sale_line_adds_no_reads(self):
        customer = Sales(self.db).create_customer(self.ctx, name="عميل بدون تعاقد")

        def build(items):
            sales, sid = self.sale(items)
            sales.set_details(self.ctx, sid, {"customer_id": customer})
            return sales, sid
        each = self.per_line(build, lambda s, sid, item: s.add_line(self.ctx, sid, item, packs=1))
        self.assertEqual(each, 0, "a line already on the invoice is read again at each change")

    def test_a_change_never_walks_the_list_of_items(self):
        items = self.items(4)
        sales, sid = self.sale(items[:3])
        with QueryRecorder(self.db) as asked:
            sales.add_line(self.ctx, sid, items[3], packs=1)
        for q in dict.fromkeys(asked.selects()):
            plan = [r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + q).fetchall()]
            for table in ("items", "sb", "batches"):
                self.assertEqual([p for p in plan if p.startswith(f"SCAN {table}") or (p.startswith(f"SEARCH {table} ") and p.endswith("(org_id=?)"))],
                                 [], q)

    def test_a_change_reads_the_invoice_once_unless_there_is_a_discount_to_compare(self):
        items = self.items(4)
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='2'")          # room for a discount
        sales, sid = self.sale(items[:3])
        line = sales.get(self.ctx, sid)["lines"][0]["id"]
        with mock.patch.object(Sales, "get", autospec=True, side_effect=Sales.get) as read:
            for name, change, times in (
                    ("a new line", lambda: sales.add_line(self.ctx, sid, items[3], packs=1), 1),
                    ("the same item again", lambda: sales.add_line(self.ctx, sid, items[3], units=1), 1),
                    ("a quantity", lambda: sales.update_line(self.ctx, sid, line, qty_base=6), 1),
                    ("a discount", lambda: sales.update_line(self.ctx, sid, line, discount_bp=500), 2),
                    ("a line, with a discount on another", lambda: sales.add_line(self.ctx, sid, items[2], units=1), 2)):
                read.reset_mock()
                answer = change()
                with self.subTest(name):
                    self.assertLessEqual(read.call_count, times)
                    self.assertEqual(answer, sales.get(self.ctx, sid), "the answer is not what is saved")

    def test_the_question_about_discounts_is_asked_in_its_own_pharmacy(self):
        items = self.items(2)
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='2'")          # room for a discount
        sales, sid = self.sale(items)
        line = sales.get(self.ctx, sid)["lines"][0]["id"]
        other = replace(self.ctx, org_id=new_id())
        for name, discount in (("on a line", lambda bp: sales.update_line(self.ctx, sid, line, discount_bp=bp)),
                               ("on the invoice", lambda bp: sales.set_invoice_discount(self.ctx, sid, bp=bp))):
            with self.subTest(name):
                self.assertFalse(sales._discounted(self.ctx, sid))
                discount(500)
                self.assertTrue(sales._discounted(self.ctx, sid))
                self.assertFalse(sales._discounted(other, sid), "read without the pharmacy of the person asking")
                discount(0)

    def test_the_legal_rules_read_the_name_of_an_item_once(self):
        items = [{"name_en": f"Probe {i} 5mg Tab", "name_ar": f"تجربة {i}", "active_ingredient": None} for i in range(20)]
        rules = [k for k, v in dispensing.get(self.db, self.ctx.org_id).items() if v["enabled"]]
        self.assertGreater(len(rules), 20)
        with mock.patch.object(dispensing, "normalize_text", side_effect=dispensing.normalize_text) as read:
            self.assertEqual(dispensing.for_items(self.db, self.ctx.org_id, items), [])
        self.assertLessEqual(read.call_count, 2 * len(items), "each name is made plain again for each rule")

    def test_a_customer_with_no_contract_rewrites_no_line(self):
        sales, sid = self.sale(self.items(6))
        cid = sales.create_customer(self.ctx, name="عميل بدون تعاقد")
        written = []
        self.db.conn.set_trace_callback(lambda q: written.append(q) if q.startswith("UPDATE sale_lines") else None)
        try:
            sales.set_details(self.ctx, sid, {"customer_id": cid})
        finally:
            self.db.conn.set_trace_callback(None)
        self.assertEqual(written, [])

    def test_a_purchase_line_adds_no_more_reads_than_today(self):
        each = self.per_line(self.purchase,
                             lambda p, inv, item: p.add_line(self.ctx, inv, self.paper(item), None, picked=True))
        self.assertLessEqual(each, 4, "each line on the invoice now costs more reads than on 22/12/2026")


class TestFiveHundredLines(LongInvoiceCase):
    def test_the_next_line_and_a_changed_quantity_do_not_keep_a_person_waiting(self):
        items = self.items(LINES + 1)
        sales, sid = self.sale(items[:LINES])
        after, _, took = self.reads(lambda: sales.add_line(self.ctx, sid, items[LINES], packs=1))
        self.assertEqual((len(after["lines"]), after["total"]), (LINES + 1, (LINES + 1) * 1000))
        self.assertLess(took, 4, "adding the 501st sale line")
        after, _, took = self.reads(lambda: sales.update_line(self.ctx, sid, after["lines"][250]["id"], qty_base=4))
        self.assertEqual(after["total"], (LINES + 2) * 1000)
        self.assertLess(took, 5, "changing a quantity on a sale of 501 lines")

        purchases, inv = self.purchase(items[:LINES])
        after, _, took = self.reads(
            lambda: purchases.add_line(self.ctx, inv, self.paper(items[LINES]), None, picked=True))
        self.assertEqual((len(after["lines"]), after["invoice"]["computed_total"]), (LINES + 1, (LINES + 1) * 800))
        self.assertLess(took, 2, "adding the 501st purchase line")


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const out = {};
  for (const [name, width, height] of [['counter', 1366, 768], ['phone', 390, 844]]) {
    await p.setViewportSize({ width, height });
    await p.goto(base + '/#/pos');
    await p.reload();
    await p.waitForSelector('#posCart tbody tr:nth-child(500)', { state: 'attached', timeout: 30000 });
    const before = await p.locator('#posCart tbody tr').count();
    await p.fill('#posQ', name === 'counter' ? 'Probe Item 500' : 'Probe Item 501');
    await p.waitForSelector('#posRes [data-add]');
    const start = Date.now();
    await p.locator('#posRes [data-add]').first().click();
    await p.waitForSelector(`#posCart tbody tr:nth-child(${before + 1})`, { state: 'attached', timeout: 30000 });
    out[name] = { ms: Date.now() - start, before, ...await p.evaluate(() => {
      const row = document.querySelector('#posCart tr.just-added').getBoundingClientRect();
      const pane = document.querySelector('#posCart .invoice-lines').getBoundingClientRect();
      return { shown: row.bottom > pane.top && row.top < pane.bottom, ready: document.activeElement.id,
               due: document.querySelector('.sum.due').innerText.replace(/[^\d.]/g, '') };
    }) };
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestFiveHundredLinesOnTheScreen(LongInvoiceCase):
    def test_an_item_reaches_a_long_invoice_on_the_counter_and_on_a_phone(self):
        items = self.items(LINES + 2)
        self.sale(items[:LINES])
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        for name, before in (("counter", LINES), ("phone", LINES + 1)):
            with self.subTest(screen=name):
                got = out[name]
                self.assertEqual(got["before"], before)
                self.assertTrue(got["shown"], "the line just added is not in view")
                self.assertEqual(got["due"], f"{(before + 1) * 10}.00")
                self.assertLess(got["ms"], 10000, "from the press to the line on the screen")
        self.assertEqual(out["counter"]["ready"], "posQ", "the next scan has nowhere to go")


REDRAW = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, look, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [], out = { steps: {} };
  p.on('pageerror', (e) => errors.push(String(e)));
  await p.evaluate(async (look) => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
    await fetch('/api/me/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ estock_preview: look }) });
  }, look);
  await p.setViewportSize({ width: 1600, height: 900 });
  const open = async () => { await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posCart tbody tr:nth-child(12)'); };
  // which line he is on belongs to this visit, not to the invoice: the line just scanned is the chosen one (chosen() below reads it)
  const table = () => p.evaluate(() => {
    const cart = document.querySelector('#posCart').cloneNode(true);
    cart.querySelectorAll('tbody tr').forEach((tr) => { tr.classList.remove('sel', 'in-strip'); if (!tr.className) tr.removeAttribute('class'); });
    return cart.innerHTML.replace(/\s+/g, ' ');
  });
  const row = (n) => p.locator('#posCart tbody tr', { hasText: `PROBE ITEM ${n}` });
  // every row on the page is marked, and a row that is drawn again comes without the mark
  const step = async (name, act) => {
    await p.evaluate(() => document.querySelectorAll('#posCart tbody tr').forEach((tr) => { tr.stayed = true; }));
    const [answer] = await Promise.all([p.waitForResponse((r) => /\/lines|invoice-discount/.test(r.url())), act()]);
    await p.waitForTimeout(200);
    const made = await p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr')].filter((tr) => !tr.stayed)
      .map((tr) => tr.querySelector('.name-line b').innerText.match(/PROBE ITEM (\d+)/)[1]).sort());
    out.steps[name] = { status: answer.status(), made };
  };
  // the same table drawn whole, from nothing, says the same
  const whole = async (name) => { const now = await table(); await open(); out.steps[name].whole = now === await table(); };
  const chosen = () => p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr.sel')].map((tr) => tr.querySelector('.name-line b').innerText));
  await open();
  await step('scan', async () => { await p.fill('#posQ', code); await p.press('#posQ', 'Enter'); });
  out.view = await p.evaluate(() => { const r = document.querySelector('#posCart tr.just-added').getBoundingClientRect(),
    v = document.querySelector('#posCart .invoice-lines').getBoundingClientRect(); return r.top >= v.top - 1 && r.bottom <= v.bottom + 1; });
  await whole('scan');
  // rows that stayed: their handlers, their fields and what stands under them are the invoice's own
  await step('one more box', () => row('004').locator('[data-plus]').click());
  await step('one more of its neighbour', () => row('005').locator('[data-plus]').click());
  await step('typed quantity', async () => { await row('005').locator('[data-qty]').fill('7'); await row('005').locator('[data-qty]').press('Enter'); });
  await step('discount', async () => { await row('006').locator('[data-disc]').fill('10'); await row('006').locator('[data-disc]').press('Tab'); });
  await whole('discount');
  // refused: the box goes back to what is saved, though nothing in the line itself changed
  await step('refused', async () => { await row('007').locator('[data-damt]').fill('99999'); await row('007').locator('[data-damt]').press('Tab'); });
  out.refused = await row('007').locator('[data-damt]').inputValue();
  await step('removed', () => row('002').locator('[data-rm]').click());
  await whole('removed');
  // the chosen line stays chosen, and alone, when another line leaves the invoice (its last box taken off). The place used to
  // stay, so the mark went to the next item, and Delete took that one out (23/12/2026)
  await p.locator('#posQ').focus(); await p.keyboard.press('ArrowUp'); await p.keyboard.press('ArrowUp');
  out.chosen = await chosen();
  await step('last box', () => row('003').locator('[data-minus]').click());
  out.chosenAfter = await chosen();
  // the pane stays where he left it when a line out of sight changes
  await p.keyboard.press('Escape');
  await p.setViewportSize({ width: 1600, height: 660 });      // the rows are one text line each now: a lower window, so that there is something to scroll
  out.put = await p.evaluate(() => { const pane = document.querySelector('#posCart .invoice-lines'); pane.scrollTop = 40; return pane.scrollTop; });
  await step('out of sight', () => p.evaluate(() => document.querySelector('#posCart tbody tr [data-plus]').click()));
  out.place = await p.evaluate(() => document.querySelector('#posCart .invoice-lines').scrollTop);
  // a discount on the whole invoice is shared over all of its lines
  await step('shared', async () => { await p.fill('#posInvDisc', '5'); await p.press('#posInvDisc', 'Tab'); });
  await whole('shared');
  console.log(JSON.stringify({ ...out, errors }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnlyTheChangedLinesAreDrawn(LongInvoiceCase):
    def drawn(self, look):
        items = self.items(14)
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='2'")          # room for a discount
            self.db.execute("UPDATE items SET pack_size=1 WHERE id IN (?,?)", (items[5], items[9]))
            catalog.add_barcode(self.db, self.ctx, items[13], "6220000000013")
        self.sale(items[:13])
        out = run_node(self, REDRAW, "owner", OWNER_PW, look, "6220000000013")
        self.assertEqual(out["errors"], [])
        steps, ok = out["steps"], {"status": 200}
        self.assertEqual(steps["scan"], {**ok, "made": ["012", "013"], "whole": True})        # the new one, and the one the star left
        self.assertTrue(out["view"], "the line just added is not in view")
        self.assertEqual(steps["one more box"], {**ok, "made": ["004"]})
        self.assertEqual(steps["one more of its neighbour"], {**ok, "made": ["005"]})
        self.assertEqual(steps["typed quantity"], {**ok, "made": ["005"]})
        self.assertEqual(steps["discount"], {**ok, "made": ["006"], "whole": True})
        self.assertGreaterEqual(steps["refused"]["status"], 400)
        self.assertEqual((steps["refused"]["made"], out["refused"]), (["007"], ""))
        self.assertEqual(steps["removed"], {**ok, "made": [], "whole": True})
        self.assertEqual((len(out["chosen"]), out["chosenAfter"]), (1, out["chosen"]))
        self.assertEqual((out["put"], out["place"]), (40, 40))
        self.assertEqual((len(steps["shared"]["made"]), steps["shared"]["whole"]), (12, True))

    def test_a_change_draws_its_own_lines_only(self):
        self.drawn("off")

    def test_and_in_the_other_look(self):
        self.drawn("on")

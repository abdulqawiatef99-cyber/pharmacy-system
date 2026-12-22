"""Long invoices (500 lines) stay quick to work on, in the sale and in the purchase (owner's note 59 and 63).

Two kinds of proof. The number of database reads per line is counted: it is the same on every machine, so it catches a
change that makes each line dearer. The time is measured with a wide limit: it only fails when a person would really
stand waiting. Measured on 22/12/2026 (two busy cores): the 501st sale line 0.5 s, 18 reads for each line already on
the invoice, because one change reads the whole invoice three times; the 501st purchase line 0.04 s, 3 reads for each.
"""
import time
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.db import new_id
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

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

    def test_a_sale_line_adds_no_more_reads_than_today(self):
        each = self.per_line(self.sale, lambda s, sid, item: s.add_line(self.ctx, sid, item, packs=1))
        self.assertLessEqual(each, 18, "each line on the invoice now costs more reads than on 22/12/2026")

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

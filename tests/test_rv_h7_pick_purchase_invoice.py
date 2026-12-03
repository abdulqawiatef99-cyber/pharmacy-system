"""Review h7 (h-ux item 7): a return from a purchase invoice asked for the invoice number typed by hand, so a
pharmacist who has the item but not the number could not find the invoice. The screen now lists the supplier's
approved invoices (newest first, number, date, total, whether the item is on it) and a click loads one."""
from dataclasses import replace
from datetime import date, timedelta

from app import config
from app.catalog import service as cat
from app.core import people
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.test_api import APICase

FUT = (date.today() + timedelta(days=400)).isoformat()


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد الفواتير")
        self.other = cat.create_supplier(self.db, self.ctx, name="مورد تاني")
        self.cream = cat.create_item(self.db, self.ctx, {"name_en": "Pickme cream", "pack_size": 1, "public_price": 5000})
        self.tab = cat.create_item(self.db, self.ctx, {"name_en": "Plain tab", "pack_size": 1, "public_price": 3000})
        today = date.today()
        self.old = self.invoice(self.sup, "OLD-1", (today - timedelta(days=30)).isoformat(), self.cream, "C1")
        self.new = self.invoice(self.sup, "NEW-2", (today - timedelta(days=2)).isoformat(), self.tab, "T1")
        self.invoice(self.other, "OTH-3", today.isoformat(), self.cream, "C2")
        self.draft = self.p.create_manual(self.ctx, supplier_id=self.sup)       # a draft is never offered

    def invoice(self, sup, no, day, item, batch, approve=True):
        inv = self.p.create_manual(self.ctx, supplier_id=sup)
        v = self.p.get(self.ctx, inv)["invoice"]["version"]
        self.p.update_header(self.ctx, inv, {"invoice_no": no, "invoice_date": day}, v)
        v = self.p.get(self.ctx, inv)["invoice"]["version"]
        self.p.add_line(self.ctx, inv, {"item_id": item, "qty": 3, "bonus_qty": 0, "unit_net_price": 4000,
                                        "line_total": 12000, "batch_no": batch, "expiry_date": FUT}, v)
        if approve:
            self.p.approve(self.ctx, inv, self.p.get(self.ctx, inv)["invoice"]["version"])
        return inv


class TestInvoiceList(Base):
    def test_lists_the_suppliers_approved_invoices_newest_first_with_the_item_flag(self):
        self.http_login()
        r = self.c.get(f"/api/supplier-returns/invoices?supplier={self.sup}&item={self.cream}")
        self.assertEqual(r.status_code, 200, r.text)
        rows = r.json()
        self.assertEqual([(x["id"], x["invoice_no"], x["has_item"]) for x in rows],
                         [(self.new, "NEW-2", False), (self.old, "OLD-1", True)])
        self.assertEqual(rows[0]["total"], 12000)
        plain = self.c.get(f"/api/supplier-returns/invoices?supplier={self.sup}").json()
        self.assertEqual([x["has_item"] for x in plain], [None, None])

    def test_click_loads_the_invoice_by_its_id(self):
        self.http_login()
        d = self.c.get(f"/api/supplier-returns/invoice?supplier={self.sup}&id={self.old}").json()
        self.assertEqual((d["invoice_id"], d["invoice_no"]), (self.old, "OLD-1"))
        self.assertEqual([l["item_id"] for l in d["lines"]], [self.cream])
        r = self.c.get(f"/api/supplier-returns/invoice?supplier={self.other}&id={self.old}")   # not this supplier's
        self.assertEqual(r.status_code, 404)
        r = self.c.get(f"/api/supplier-returns/invoice?supplier={self.sup}&id={self.draft}")   # not approved
        self.assertEqual(r.status_code, 404)

    def test_needs_the_return_right(self):
        people.add_user(self.db, self.ctx, username="asst1", full_name="م", password="Staff-Pass-2026",
                        role_code="assistant")
        self.http_login("asst1", "Staff-Pass-2026")
        r = self.c.get(f"/api/supplier-returns/invoices?supplier={self.sup}")
        self.assertEqual(r.status_code, 403, r.text)


BROWSER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sup] = process.argv.slice(1);
""" + __import__("tests.pos_browser", fromlist=["LOGIN"]).LOGIN + r"""
  await p.goto(base + '/#/supplier-returns/invoice');
  await p.waitForSelector('#siF');
  await p.evaluate((s) => { const el = document.querySelector('#siF [name=sup]'); el.value = s;
    el.dispatchEvent(new Event('change', { bubbles: true })); }, sup);
  await p.waitForSelector('[data-si-pick]');
  const before = await p.$$eval('#siList tbody tr', (rs) => rs.map((r) => r.cells[0].textContent.trim()));
  await p.fill('#siQ', 'Pickme');
  await p.waitForSelector('[data-si-item]');
  await p.click('[data-si-item]');
  await p.waitForFunction(() => document.querySelectorAll('#siList tbody tr .chip').length === 1);
  const flagged = await p.$$eval('#siList tbody tr', (rs) => rs.filter((r) => r.querySelector('.chip')).map((r) => r.cells[0].textContent.trim()));
  await p.click('#siList tbody tr:has(.chip) [data-si-pick]');
  await p.waitForSelector('#siBox [data-pl]');
  const head = await p.$eval('#siBox p', (e) => e.textContent);
  const lines = await p.$$eval('#siBox [data-pl]', (rs) => rs.map((r) => r.cells[0].textContent.trim()));
  console.log(JSON.stringify({ before, flagged, head, lines }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestScreen(Base):
    def test_pick_an_invoice_from_the_list_and_its_lines_load(self):
        from tests.pos_browser import run_node
        out = run_node(self, BROWSER, "owner", OWNER_PW, self.sup)
        self.assertEqual(out["before"], ["NEW-2", "OLD-1"])
        self.assertEqual(out["flagged"], ["OLD-1"])
        self.assertIn("OLD-1", out["head"])
        self.assertEqual(len(out["lines"]), 1)
        self.assertIn("Pickme cream", out["lines"][0])

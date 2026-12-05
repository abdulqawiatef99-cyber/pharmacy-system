"""M-030 made /api/customers/<id>/usual need customers.manage, and the screen turns any 403 approval_required into
an owner-PIN approval dialog. An assistant has no customers.manage, so opening a customer page, or a customer
invoice in POS, opened a dialog nobody on that till could approve. The client now does not make that read without
the permission (the server, M-030, is untouched), the rest of the customer page still renders and POS still works.
Real browser, synthetic data."""
import json
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.inventory import service as inv
from app.sales import channels
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

STAFF_PW = "Fixture-Pass-2026"
CODE = "777123"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, cust, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const errs = [], usualCalls = [];
  p.on('request', (r) => { if (r.url().includes('/usual')) usualCalls.push(r.url()); });
  p.on('pageerror', (e) => errs.push('pageerror: ' + String(e)));
  p.on('console', (m) => {
    const t = m.text();
    if (m.type() === 'error' && /Uncaught|not defined|ReferenceError|TypeError/.test(t)) errs.push('console: ' + t);
  });
  const dialogOpen = () => p.evaluate(() => !!(document.querySelector('#approveDlg') && document.querySelector('#approveDlg').open));
  const closeDialog = () => p.evaluate(() => { const d = document.querySelector('#approveDlg'); if (d && d.open) d.close(); });

  // 1. the customer page: it must render, and no approval dialog may open on it
  await p.goto(base + '/#/customers/' + cust);
  await p.waitForSelector('#cName', { timeout: 8000 });
  const name = await p.inputValue('#cName');
  await p.waitForTimeout(1500);                    // the usual-items read answers (or asks for approval) by now
  const dialogOnPage = await dialogOpen();
  const usualText = await p.evaluate(() => (document.querySelector('#cUsual')?.innerText || '').trim());
  await closeDialog();

  // 2. POS with this customer's invoice: «فاتورة له» opens a draft for him, and the screen asks for his usual items
  await p.click('#cuSale');
  await p.waitForSelector('#posQ', { timeout: 10000 });
  await p.waitForTimeout(1500);
  const dialogInPos = await dialogOpen();
  await closeDialog();
  // the till still works: an item goes into the cart of that customer's invoice
  await p.locator('#posQ').fill(code);
  await p.locator('#posQ').press('Enter');
  await p.waitForFunction((c) => (document.querySelector('#posCart')?.innerText || '').includes(c), code,
                          { timeout: 8000 }).catch(() => {});
  const cart = await p.evaluate(() => (document.querySelector('#posCart')?.innerText || '').trim());
  const usualInPos = await p.evaluate(() => (document.querySelector('#posUsual')?.innerText || '').trim());
  console.log(JSON.stringify({ errs, usualCalls: usualCalls.length, name, dialogOnPage, dialogInPos,
                               usualText, usualInPos, cart }));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheUsualReadWithoutCustomersManage(APICase):
    def setUp(self):
        super().setUp()
        self.sales, self.cd = Sales(self.db), CashDrawer(self.db)
        channels.ensure_defaults(self.db)
        self.cd.open(self.ctx, 10000)
        people.set_pin(self.db, self.ctx, self.ctx.user_id, "9753")     # the owner can approve, so a 403 does ask
        self.cust = self.sales.create_customer(self.ctx, name="عميل أدوية معتادة", credit_limit=0)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic Guard 20TAB", "code": CODE,
                                                        "pack_size": 1, "public_price": 5000})
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.item, "G1",
                                            (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=10, batch_id=batch,
                              movement_type="purchase", unit_cost=Decimal("3"))
        self.staff = people.add_user(self.db, self.ctx, username="usualassistant", full_name="Fixture Assistant",
                                     password=STAFF_PW, role_code="assistant")

    def screen(self, user, password):
        return run_node(self, SCRIPT, user, password, self.cust, CODE)

    def test_an_assistant_gets_no_approval_dialog_on_the_customer_page_or_on_a_customer_invoice(self):
        got = self.screen("usualassistant", STAFF_PW)
        self.assertEqual(got["errs"], [], got)
        self.assertFalse(got["dialogOnPage"], "the customer page asked for an owner approval nobody on an "
                         "assistant's screen can give: " + json.dumps(got, ensure_ascii=False))
        self.assertFalse(got["dialogInPos"], "a customer invoice in POS asked for an owner approval nobody on an "
                         "assistant's screen can give: " + json.dumps(got, ensure_ascii=False))
        self.assertEqual(got["name"], "عميل أدوية معتادة", "the customer page did not render for the assistant")
        self.assertEqual(got["usualCalls"], 0, "the screen asked /api/customers/<id>/usual although the assistant "
                         "has no customers.manage: " + json.dumps(got, ensure_ascii=False))
        self.assertIn("SYNTHETIC GUARD 20TAB", got["cart"], "POS stopped working with a customer invoice for the assistant")
        self.assertEqual(got["usualText"], "", "the assistant still saw the usual-items panel")

    def test_the_owner_still_gets_the_usual_items(self):
        got = self.screen("owner", OWNER_PW)
        self.assertEqual(got["errs"], [], got)
        self.assertFalse(got["dialogOnPage"], got)
        self.assertIn("أدوية العميل", got["usualText"], "the usual-items panel no longer fills for the owner")
        self.assertEqual(got["usualCalls"], 2, "the owner's screen no longer reads the usual items")
        self.assertIn("SYNTHETIC GUARD 20TAB", got["cart"], "POS stopped working with a customer invoice for the owner")

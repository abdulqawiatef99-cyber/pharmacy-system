"""The customer page renders for a user without customers.manage, and still shows the account to the owner.

Regression guard for the Codex P2 on #625: the page did `c.ledger.map(...)` and the API leaves `ledger` out for
a user without customers.manage, so the view threw. route() turns a view exception into a red toast, so a
pageerror check alone never sees it. This test reads the line itself: the name field, the toast, the «الحساب»
rows and the invoice list, once as a real assistant login and once as the owner.
"""
import unittest
from datetime import date, timedelta
from decimal import Decimal

from app.core import people
from app.inventory import service as inv
from app.sales import channels
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

STAFF_PW = "Staff-Pass-2026"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, cid] = process.argv.slice(1);
""" + LOGIN + r"""
  const errs = [];
  p.on('pageerror', (e) => errs.push('pageerror: ' + String(e)));
  await p.goto(base + '/#/customers/' + cid);
  // either the page drew (#cName) or route() swallowed a throw into the toast
  await p.waitForFunction(() => document.querySelector('#cName') ||
                                (document.querySelector('#toast') && !document.querySelector('#toast').hidden),
                          null, { timeout: 8000 }).catch(() => {});
  await p.waitForTimeout(500);
  const out = await p.evaluate(() => {
    const t = document.querySelector('#toast');
    const acct = [...document.querySelectorAll('section.panel')].find((s) => s.querySelector('h2')?.textContent.trim() === 'الحساب');
    const rows = acct ? [...acct.querySelectorAll('table tbody tr')].map((r) => r.innerText.replace(/\s+/g, ' ').trim()) : null;
    const inv = acct ? [...acct.querySelectorAll('ul.plain li a')].map((a) => a.textContent.trim()) : [];
    return { name: document.querySelector('#cName')?.value ?? null,
             toast: t && !t.hidden ? t.textContent : '', dialog: !!document.querySelector('dialog[open]'), rows, invoices: inv };
  });
  console.log(JSON.stringify({ errs, ...out }));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestCustomerPageWithoutManage(APICase):
    def setUp(self):
        super().setUp()
        self.sales, self.cd = Sales(self.db), CashDrawer(self.db)
        channels.ensure_defaults(self.db)
        self.cd.open(self.ctx, 10000)
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1",
                                            (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=batch,
                              movement_type="purchase", unit_cost=Decimal("15"))
        self.cust = self.sales.create_customer(self.ctx, name="أم يوسف", phone="01112223334", credit_limit=100000)
        sid = self.sales.create(self.ctx, self.cust)
        draft = self.sales.add_line(self.ctx, sid, self.pan, units=2)
        findings = self.sales.safety_check(self.ctx, sid)
        self.sales.complete(self.ctx, sid, payments=[{"method": "credit", "amount": draft["total"]}],
                                   safety_decisions={i: "ok" for i in range(len(findings))})
        self.sales.customer_payment(self.ctx, self.cust, 1500)       # a second real ledger row: «دفعة»
        people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password=STAFF_PW,
                        role_code="assistant")
        asst = self.login("asst", STAFF_PW)
        self.assertFalse(asst.can("customers.manage"))
        # an assistant lists only invoices they made themselves, so give them one on this customer
        sid = self.sales.create(asst, self.cust)
        draft = self.sales.add_line(asst, sid, self.pan, units=1)
        findings = self.sales.safety_check(asst, sid)
        self.sales.complete(asst, sid, payments=[{"method": "cash", "amount": draft["total"]}],
                            safety_decisions={i: "ok" for i in range(len(findings))})

    def test_assistant_gets_the_page_and_the_explanation_not_the_ledger(self):
        out = run_node(self, SCRIPT, "asst", STAFF_PW, self.cust)
        self.assertEqual(out["errs"], [], out["errs"])
        self.assertEqual(out["name"], "أم يوسف", f"the page did not draw (toast: {out['toast']!r})")
        # the assistant has no customers.manage, so the screen must not ask /usual (M-030): no toast and no dialog
        self.assertEqual(out["toast"], "", f"error toast showing: {out['toast']!r}")
        self.assertFalse(out["dialog"], "an approval dialog is open on the assistant's customer page")
        rows = out["rows"]
        self.assertIsNotNone(rows, "no «الحساب» section on the page")
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("حساب العميل بيظهر لمسؤول العملاء بس", rows[0])
        self.assertFalse(any("دفعة" in r for r in rows), f"the assistant saw ledger entries: {rows}")
        self.assertGreaterEqual(len(out["invoices"]), 1, "the invoice list is gone")

    def test_owner_gets_the_page_and_the_ledger_rows(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, self.cust)
        self.assertEqual(out["errs"], [], out["errs"])
        self.assertEqual(out["name"], "أم يوسف", f"the page did not draw (toast: {out['toast']!r})")
        self.assertEqual(out["toast"], "", f"error toast showing: {out['toast']!r}")
        rows = out["rows"]
        self.assertIsNotNone(rows)
        self.assertTrue(any("دفعة" in r for r in rows), rows)
        self.assertFalse(any("حساب العميل بيظهر لمسؤول العملاء بس" in r for r in rows), rows)
        self.assertGreaterEqual(len(out["invoices"]), 1)

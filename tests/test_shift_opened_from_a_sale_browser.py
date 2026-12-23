"""A sale with no open shift, at the counter: he is taken to the shift, the cursor stands on the opening cash with its figure
selected, and opening it brings him back to the invoice that waited. A shift opened on its own screen stays there."""
from datetime import timedelta
from decimal import Decimal

from app.inventory import service as inv
from app.sales.service import Sales, local_today
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = {}, at = () => p.evaluate(() => { const a = document.activeElement; return [location.hash, a.form?.id || a.id, a.name || '', a.type === 'number' ? 'number' : getSelection().toString()]; });
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posCart tbody tr');
  await p.keyboard.press('F9'); await p.waitForSelector('#shOpen');
  out.sent = await at();
  await p.keyboard.type('250'); out.typed = await p.locator('#shOpen [name=v]').inputValue();
  await p.keyboard.press('Enter'); await p.waitForSelector('#posCart tbody tr', { timeout: 8000 }).catch(() => {});
  out.back = [await p.evaluate(() => location.hash), await p.locator('#posCart tbody tr').count()];
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestAShiftOpenedFromASale(APICase):
    def test_the_cursor_on_the_cash_and_back_to_the_invoice(self):
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=batch, movement_type="purchase", unit_cost=Decimal("15"))
        sales = Sales(self.db)
        sales.add_line(self.ctx, sales.create(self.ctx), self.pan, units=2)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["sent"][:3], ["#/shift", "shOpen", "v"])
        self.assertEqual(out["typed"], "250")                          # typed over the figure that stood there
        self.assertEqual(out["back"], ["#/pos", 1])
        self.assertEqual(self.db.one("SELECT opening_cash FROM cash_shifts WHERE status='open'")["opening_cash"], 25000)


if __name__ == "__main__":
    import unittest
    unittest.main()

"""«حط ضريبة السطر» on a line's problem, pressed after «ضريبة الأصناف», goes with «تراجع» (independent review of 919).
Nobody typed a tax: the net was corrected, the program offered 84.00 and wrote it, and the undo left it on the invoice.
In a real browser, because the screen decides whether that figure is the button's or his. Synthetic data only."""
from app.catalog import service as catalog
from app.purchasing import entry_settings
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice, line, press] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const m = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${m.organization.id}:${m.user.id}`, JSON.stringify({ all: 1 })); });
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/purchases/' + invoice);
  const box = (field) => p.locator(`tr[data-purchase-line="${line}"] [data-field="${field}"]`);
  await box('unit_net_price').waitFor();
  const saved = async (act) => { await Promise.all([p.waitForResponse((r) => r.request().method() !== 'GET' && r.url().includes('/api/purchases/')), act()]);
    await p.waitForTimeout(400); return [await box('tax_amount').inputValue(), await p.locator('#vatUndo').count()]; };
  const out = {};
  if (press === '1') {
    await p.click('#vatApply');
    out.pressed = await saved(() => p.locator('dialog button[value=ok]').click());
  } else out.typed = await saved(async () => { await box('tax_amount').fill('31.35'); await box('tax_amount').press('Tab'); });
  out.net = await saved(async () => { await box('unit_net_price').fill('300'); await box('unit_net_price').press('Tab'); });
  out.line = await saved(() => p.locator(`[data-vat="${line}"]`).click());
  if (press === '1') out.undone = await saved(() => p.click('#vatUndo'));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheLineButton(APICase):
    def run_it(self, press):
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier", supplier_type="distributor")
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Probe Item 01", "pack_size": 1, "public_price": 55000, "vat_bp": 1400})
        service = Purchasing(self.db, self.s)
        inv = service.create_manual(self.ctx, supplier_id=supplier)
        for net in (22389, 10000):
            got = service.add_line(self.ctx, inv, {"item_id": item, "raw_name": "Probe", "qty": 2, "unit_net_price": net,
                                                   "expiry_date": "2029-12-31"}, None, picked=True)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, inv, got["lines"][0]["id"], press)
        return out, service.get(self.ctx, inv)

    def test_after_the_invoice_button_the_undo_takes_it_off_too(self):
        out, got = self.run_it("1")
        self.assertEqual(out, {"pressed": ["62.69", 1], "net": ["62.69", 1], "line": ["84.00", 1], "undone": ["", 0]})
        self.assertEqual(([line["tax_amount"] for line in got["lines"]], got["invoice"]["computed_total"]), ([None, None], 80000))

    def test_without_it_the_figure_is_his_as_before(self):
        out, got = self.run_it("0")
        self.assertEqual(out, {"typed": ["31.35", 0], "net": ["31.35", 0], "line": ["84.00", 0]})
        self.assertEqual((got["lines"][0]["tax_amount"], got["invoice"]["vat_applied_at"]), (8400, None))

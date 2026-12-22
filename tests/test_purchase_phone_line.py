"""A purchase line on a phone (390px), in a real browser: five boxes show (quantity, public price, discount, total and
expiry), and the rest opens under them with «باقي الخانات». A wrong expiry on a line that is already there is corrected
and saved. The rest opens by itself on a problem on one of its boxes and stays open after a save. The counter keeps
every cell in its column. «قرار المدير والنماذج، المالك لسه ماجربوش».
"""
from app.catalog import service as catalog
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

MAIN = ["qty", "public_price", "discount_bp", "line_total", "expiry_date"]
REST = ["bonus_qty", "distributor_margin", "unit_net_price", "tax_amount", "batch_no"]

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice, plain, odd] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const row = (id) => p.locator(`tr[data-purchase-line="${id}"]`);
  const box = (id, field) => row(id).locator(`input[data-field="${field}"]`);
  const drawn = (id) => row(id).evaluate((tr) => [...tr.querySelectorAll('input[data-field]')]
    .filter((i) => i.getClientRects().length).map((i) => i.dataset.field));
  const state = (id) => row(id).evaluate((tr) => { const k = tr.querySelector('[data-pu-rest]');
    return { button: !!k.getClientRects().length, text: k.innerText.trim(), said: k.getAttribute('aria-expanded') }; });
  const saved = (act) => Promise.all([
    p.waitForResponse((r) => r.request().method() === 'PATCH' && r.url().includes('/lines/')), act()])
    .then(async ([r]) => { await p.waitForTimeout(400); return r.status(); });
  const open = async (width, height) => {
    await p.setViewportSize({ width, height });
    await p.goto(base + '/#/purchases/' + invoice);
    await p.reload();
    await p.waitForSelector(`tr[data-purchase-line="${plain}"]`);
  };
  const out = {};
  await open(390, 844);
  out.closed = { ...await state(plain), boxes: await drawn(plain) };
  out.odd = { ...await state(odd), boxes: await drawn(odd) };
  out.page = await p.evaluate(() => {
    const lines = document.querySelector('.purchase-workspace .lines');
    const small = [...document.querySelectorAll('.purchase-workspace :is(input, select, button, .btn)')]
      .filter((el) => el.getClientRects().length && !el.matches('.spHide, [type=checkbox], [type=radio]'))
      .map((el) => ({ el, b: el.getBoundingClientRect() })).filter(({ b }) => b.height < 43.5)
      .map(({ el, b }) => `${el.tagName}#${el.id}.${el.className} ${Math.round(b.width)}x${Math.round(b.height)}`);
    const cut = [...lines.querySelectorAll('input')].filter((el) => el.getClientRects().length && el.scrollWidth > el.clientWidth + 1)
      .map((el) => `${el.dataset.field}: ${el.value}`);
    return { width: document.documentElement.scrollWidth, small, cut,
             outside: [...lines.querySelectorAll('td')].filter((td) => td.getClientRects().length)
               .filter((td) => { const r = td.getBoundingClientRect(); return r.left < -0.5 || r.right > innerWidth + 0.5; }).length };
  });
  if (process.env.SHOT_DIR) { await row(plain).scrollIntoViewIfNeeded(); await p.screenshot({ path: `${process.env.SHOT_DIR}/purchase-closed.png` }); }
  // the wrong expiry of a line that is already on the invoice
  out.expiry = await saved(async () => { await box(plain, 'expiry_date').fill('1229'); await box(plain, 'expiry_date').press('Tab'); });
  out.expiryShown = await box(plain, 'expiry_date').inputValue();
  out.stillClosed = (await state(plain)).said;
  // Enter steps over what is not drawn
  await box(plain, 'discount_bp').focus();
  await p.keyboard.press('Enter');
  await p.waitForTimeout(300);
  out.enter = await p.evaluate(() => document.activeElement.dataset.field);
  // the rest: opened, one box changed, and still open when the save has redrawn the invoice
  await row(plain).locator('[data-pu-rest]').click();
  out.opened = { ...await state(plain), boxes: await drawn(plain) };
  if (process.env.SHOT_DIR) await p.screenshot({ path: `${process.env.SHOT_DIR}/purchase-open.png` });
  out.batch = await saved(async () => { await box(plain, 'batch_no').fill('B77'); await box(plain, 'batch_no').press('Tab'); });
  out.afterSave = { ...await state(plain), boxes: await drawn(plain) };
  await row(plain).locator('[data-pu-rest]').click();
  out.closedAgain = await drawn(plain);
  // the problem is corrected in the box that opened by itself: the line does not close under his hand
  out.fixed = await saved(async () => { await box(odd, 'unit_net_price').fill('8'); await box(odd, 'unit_net_price').press('Tab'); });
  out.oddAfter = (await drawn(odd)).length;
  await open(1366, 768);
  out.counter = { ...await state(plain), boxes: await drawn(plain),
    hidden: await row(plain).evaluate((tr) => [...tr.children].filter((td) => !td.hidden && !td.getClientRects().length).length) };
  await box(plain, 'qty').focus();
  await p.keyboard.press('Enter');
  await p.waitForTimeout(300);
  out.counterEnter = await p.evaluate(() => document.activeElement.dataset.field);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestAPurchaseLineOnAPhone(APICase):
    def test_five_boxes_show_and_the_rest_is_one_press_away(self):
        service = Purchasing(self.db, self.s)
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        inv = service.create_manual(self.ctx, supplier_id=supplier)
        other = catalog.create_item(self.db, self.ctx, {"name_en": "Probe Item 01", "pack_size": 2, "public_price": 1000})
        for item, net in ((self.pan, 3200), (other, 1200)):          # the second one costs more than its public price
            public = 4000 if item == self.pan else 1000
            service.add_line(self.ctx, inv, {"item_id": item, "raw_name": "Probe", "qty": 2, "public_price": public,
                                             "unit_net_price": net, "expiry_date": "2027-12-31"}, None, picked=True)
        got = service.get(self.ctx, inv)
        plain, odd = (line["id"] for line in got["lines"])
        self.assertEqual({i["field"] for i in got["issues"] if i["line_id"] == odd} & set(REST), {"unit_net_price"})
        out = run_node(self, SCRIPT, "owner", OWNER_PW, inv, plain, odd)

        self.assertEqual(out["closed"]["boxes"], MAIN)
        self.assertEqual((out["closed"]["button"], out["closed"]["said"]), (True, "false"))
        self.assertIn("باقي الخانات", out["closed"]["text"])
        self.assertEqual(out["odd"]["said"], "true", "a problem on a hidden box did not open its line")
        self.assertEqual(set(out["odd"]["boxes"]), {*MAIN, *REST})
        self.assertEqual(out["page"], {"width": 390, "small": [], "cut": [], "outside": 0})

        self.assertEqual((out["expiry"], out["expiryShown"], out["stillClosed"]), (200, "12/2029", "false"))
        self.assertEqual(out["enter"], "line_total")
        self.assertEqual((out["opened"]["said"], set(out["opened"]["boxes"])), ("true", {*MAIN, *REST}))
        self.assertEqual((out["batch"], out["afterSave"]), (200, out["opened"]))
        self.assertEqual(out["closedAgain"], MAIN)
        self.assertEqual((out["fixed"], out["oddAfter"]), (200, len(MAIN + REST)))

        self.assertEqual((out["counter"]["button"], out["counter"]["hidden"]), (False, 0))
        self.assertEqual(set(out["counter"]["boxes"]), {*MAIN, *REST})
        self.assertEqual(out["counterEnter"], "bonus_qty")
        kept = {line["id"]: line for line in service.get(self.ctx, inv)["lines"]}
        self.assertEqual((kept[plain]["expiry_date"][:7], kept[plain]["batch_no"], kept[odd]["unit_net_price"]),
                         ("2029-12", "B77", 800))

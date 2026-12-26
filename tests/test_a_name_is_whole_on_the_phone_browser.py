"""On a phone the name of a medicine is whole on its line of the sale (a day walked with a thumb, 25/12/2026). The words of a discount stood before it in
the same narrow box and the name lost its beginning: «IBUPROFENAC 600 MG» was read «OFENAC 600 MG»; the third line of a long name was cut in its
middle, with dots before it. Every letter of both names is looked for at the two widths: with no discount, with one on each line, with one on the
whole invoice, and with the item in another open invoice. Synthetic names only."""
import json
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

NAMES = [("IBUPROFENAC 600 MG 30 TAB", "ايبوبروفيناك 600 مجم", "6223002000041"),
         ("PARACETAMOLIN PEDIATRIC SUSP 250 MG/5 ML 100 ML", "باراسيتامولين شراب للأطفال 250 مجم/5 مل", "6223002000058"),
         ("AMOXICLAVONICPOTASSIUMTRIHYDRATE 1000 MG 14 F.C. TABLETS", "اموكسيكلافونيك 1000", "6223002000034"),
         ("SYNTHETICOXYCARBOMETHYLAMINOBENZOTHIAZOLIDINEDIONEHYDROCHLORIDEMONOHYDRATE 500 MG 20 F.C. TABLETS", "اسم تجربة طويل", "6223002000065"),       # a word wider than the glass
         ("X 5 MG", "س 5", "6223002000010")]

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, codes] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [], cut: {}, shape: {} };
  // the letters that nobody reads: outside the glass, outside a box that cuts what stands in it, or under something else
  const unread = () => [...document.querySelectorAll('#posCart .name-line bdi')].filter((n) => n.closest('b')).flatMap((n) => {
    n.scrollIntoView({ block: 'center' }); const t = n.firstChild, lost = [...t.data].map((c, i) => { if (c === ' ') return c;
      const r = document.createRange(); r.setStart(t, i); r.setEnd(t, i + 1); const q = r.getBoundingClientRect(), x = (q.left + q.right) / 2, y = (q.top + q.bottom) / 2, top = document.elementFromPoint(x, y);
      let ok = q.left >= 0 && q.right <= innerWidth && !!top?.closest('.name-line')?.contains(n);
      for (let a = n; ok && !a.matches('.invoice-lines'); a = a.parentElement) if (getComputedStyle(a).overflow !== 'visible') { const c2 = a.getBoundingClientRect(); ok = q.top >= c2.top - 3 && q.bottom <= c2.bottom + 3 && q.left >= c2.left - 1 && q.right <= c2.right + 1; }      // a letter's box is a little higher than its line
      return ok ? '' : c; }).join('').trim();
    return lost ? [`${t.data}: ${lost}`] : []; });
  for (const width of [390, 360]) {
    const p = await (await b.newContext({ viewport: { width, height: 844 }, hasTouch: true, isMobile: true })).newPage(); p.on('pageerror', (e) => out.errors.push(e.message));
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
      const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
    await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posQ'); await p.waitForLoadState('networkidle').catch(() => {});
    const look = async (what) => { const lost = await p.evaluate(unread); if (lost.length) out.cut[`${width} ${what}`] = lost; };
    let n = 0; for (const code of JSON.parse(codes)) { await p.tap('#posQ'); await p.keyboard.type(code); await p.keyboard.press('Enter'); n++; await p.waitForFunction((n) => document.querySelectorAll('#posCart [data-rm]').length === n, n); }
    await p.waitForTimeout(200); await look('plain');
    const saved = (path) => p.waitForResponse((r) => r.request().method() !== 'GET' && r.url().includes(path)), rows = p.locator('#posCart tbody tr');
    for (let i = 0; i < n; i++) { const f = rows.nth(i).locator('[data-disc]'); await f.fill('5'); await Promise.all([saved('/lines/'), f.press('Enter')]); await p.waitForTimeout(150); }
    // the words of the discount are out of the name, a thumb has 44 px of it whatever its height, and the balance stands under it
    out.shape[width] = await rows.evaluateAll((all) => all.map((r) => { const n = r.querySelector('.name-line'), had = r.querySelector('.line-more > .muted.small'); return [/خصم/.test(n.innerText), parseFloat(getComputedStyle(n, '::after').blockSize) >= 44, had.getBoundingClientRect().top >= n.getBoundingClientRect().bottom - 2]; }));
    await look('a discount on each line'); out.boxes = await rows.locator('[data-disc]').evaluateAll((all) => all.map((i) => +i.value));
    await p.tap('#posDetailsToggle'); await p.fill('#posInvDisc', '10'); await Promise.all([saved('/invoice-discount'), p.press('#posInvDisc', 'Enter')]); await p.waitForTimeout(200); await p.tap('#posDetailsToggle'); await p.waitForTimeout(150);
    await look('and one on the whole invoice'); out.shares = await rows.locator('.c-disc').evaluateAll((all) => all.map((c) => /\+ \d/.test(c.innerText)));
    await p.context().close();
  }
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestANameIsWholeOnThePhone(APICase):
    def test_every_letter_of_every_name_is_read(self):
        far = (date.today() + timedelta(days=700)).isoformat()
        items = [catalog.create_item(self.db, self.ctx, {"name_en": en, "name_ar": ar, "pack_size": 3, "public_price": 9000}, barcodes=[code]) for en, ar, code in NAMES]
        with self.db.transaction():
            for item in items:
                lot = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", far)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=62, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        sales = Sales(self.db)
        sales.add_line(self.ctx, sales.create(self.ctx), items[0], units=1)       # the first item waits in another open invoice too: its note stands on the line
        out = run_node(self, SCRIPT, "owner", OWNER_PW, json.dumps([code for *_, code in NAMES]))
        self.assertEqual(out["errors"], [])
        self.maxDiff = None
        self.assertEqual(out["cut"], {}, "letters of a medicine's name that nobody reads")
        self.assertEqual(out["shape"], {width: [[False, True, True]] * len(NAMES) for width in ("390", "360")}, "[the discount's words in the name, 44 px for a thumb, the balance under it]")
        self.assertEqual(out["boxes"], [5] * len(NAMES), "the discount is not in the card's own boxes")
        self.assertEqual(out["shares"], [True] * len(NAMES), "the line's part of the invoice's discount is said nowhere on the card")

"""A line of a supplier's file whose item is a guess is linked by one press of «✓ هو ده», and by nothing else (24/12/2026). The list linked by
itself: choosing the right guess again changed nothing, so it could not be taken, and one ↓ linked the medicine under it with no question; at the
approval the supplier's name was remembered with it, and his next file came with that medicine by itself. Synthetic items."""
from app.catalog import service as catalog
from app.purchasing.service import Purchasing
from tests.fixtures.make_invoices import excel_invoice
from tests.helpers import DBTestCase, OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

NAMES = ("Zanflex 100mg/5ml susp", "Zanflor syrup", "Zanvix 20 mg 20 tab", "Zanpril cream 30 g", "Zanprol gel 15 g")
FILE = [("ZANFLEX SYRUP 100ML", "Zanflex 100mg/5ml susp"), ("Zanvix 20mg tab", "Zanvix 20 mg 20 tab"), ("Zanprel cream 30g", "Zanpril cream 30 g"), ("ZANFLEX SYRUP 60ML", "Zanflex 100mg/5ml susp")]

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  const out = {}; let sent = [];
  p.on('request', (r) => { if (r.method() === 'PATCH') sent.push(JSON.parse(r.postData()).changes); });
  await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('[data-link]');
  const row = (n) => p.locator('[data-purchase-line]').nth(n);
  const line = async (n) => ({ chosen: await row(n).locator('[data-pick]').count() ? await row(n).locator('[data-pick]').evaluate((s) => s.selectedOptions[0].text) : null, item: await row(n).locator('[data-line-item]').count() ? await row(n).locator('[data-line-item]').innerText() : null });
  const cursor = () => p.evaluate(() => { const a = document.activeElement, tr = a.closest('[data-purchase-line]'); return [tr ? tr.rowIndex : null, a.dataset.link ? 'link' : a.dataset.pick ? 'list' : a.id]; });
  const linked = (n) => p.waitForFunction((i) => document.querySelectorAll('[data-purchase-line]')[i].querySelector('[data-line-item]'), n);
  if (shot) await p.screenshot({ path: shot + '-1366.png' });
  out.wide = await row(0).evaluate((tr) => { const s = tr.querySelector('[data-pick]').getBoundingClientRect(), b = tr.querySelector('[data-link]').getBoundingClientRect(), td = tr.querySelector('.name').getBoundingClientRect(); return [b.left >= td.left - 1, s.right <= td.right + 1, Math.abs(s.top - b.top) < 12, tr.getBoundingClientRect().height < 75]; });
  out.first = await line(0);
  // the arrows walk through the list and link nothing; Enter links the one that stands in it
  await row(0).locator('[data-pick]').focus(); await p.keyboard.press('ArrowDown'); await p.waitForTimeout(400); out.walked = [await line(0), sent.length];
  await p.keyboard.press('ArrowUp'); await p.keyboard.press('Enter'); await linked(0); out.taken = [await line(0), await cursor()];
  // the next guess waits for the same press
  await p.keyboard.press('Enter'); await linked(1); out.second = [await line(1), await cursor()];
  // another medicine chosen by hand: the program says how near it is, and asks once
  const list = row(2).locator('[data-pick]'); await list.selectOption({ index: (await list.locator('option').count()) - 1 }); out.far = await line(2); sent = [];
  await row(2).locator('[data-link]').click(); await p.waitForTimeout(300); out.asked = [await row(2).locator('[data-link]').innerText(), await p.locator('#toast').innerText(), sent.length];
  await list.selectOption({ index: 1 }); out.back = await row(2).locator('[data-link]').innerText();
  await row(2).locator('[data-link]').click(); await linked(2); out.third = await line(2);
  await p.setViewportSize({ width: 390, height: 844 });
  await row(3).locator('[data-link]').scrollIntoViewIfNeeded(); if (shot) await p.screenshot({ path: shot + '-390.png' });
  out.phone = await row(3).evaluate((tr) => [...tr.querySelectorAll('[data-pick], [data-link]')].map((x) => { const r = x.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.height >= 32; }));
  await list.count(); await row(3).locator('[data-link]').click(); await linked(3); out.fourth = await line(3);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Items:
    def file(self, names=NAMES, lines=FILE, **row):
        for n in names:
            catalog.create_item(self.db, self.ctx, {"name_en": n, "public_price": 5000}, force=True)
        data = excel_invoice([(raw, 2, 0, 50, 20, 40, 80, "B1", "12/2030", row.get("barcode")) for raw, _ in lines])
        self.service = Purchasing(self.db, self.s) if hasattr(self, "s") else Purchasing(self.db)
        self.invoice = self.service.import_file(self.ctx, data, "invoice.xlsx", supplier_id=catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier"))
        return self.service.get(self.ctx, self.invoice)["lines"]


@needs_browser
class TestOnePress(Items, APICase):
    def test_a_guess_is_linked_by_its_own_press(self):
        import os
        self.assertEqual({l["match_status"] for l in self.file()}, {"suggested"})
        out = run_node(self, SCRIPT, "owner", OWNER_PW, self.invoice, os.environ.get("PHARM_SHOTS", ""))
        self.assertEqual(out["wide"], [True] * 4)
        self.assertRegex(out["first"]["chosen"], r"(?i)^zanflex 100mg/5ml susp \(88%\)$")
        self.assertNotIn("susp", out["walked"][0]["chosen"].lower())
        self.assertEqual((out["walked"][0]["item"], out["walked"][1]), (None, 0))                       # another stands in the list, and nothing is sent
        self.assertIn("ZANFLEX", out["taken"][0]["item"].upper())
        self.assertEqual((out["taken"][1], out["second"][1]), ([2, "link"], [3, "link"]))
        self.assertIn("ZANVIX", out["second"][0]["item"].upper())
        self.assertEqual((out["asked"][0], out["asked"][2]), ("متأكد؟ اضغط مرة أخرى", 0))
        self.assertRegex(out["asked"][1], r"شبه الاسم المكتوب \d+% بس")
        self.assertEqual(out["back"], "✓ هو ده")                                                        # another one chosen: the question belongs to the one before
        self.assertIn("ZANPRIL", out["third"]["item"].upper())
        self.assertEqual(out["phone"], [True, True])
        names = {r["id"]: r["name_en"] for r in self.db.all("SELECT id, name_en FROM items")}
        self.assertEqual([names[l["item_id"]] for l in self.service.get(self.ctx, self.invoice)["lines"]], [item for _, item in FILE])


HELD = SCRIPT.split("  if (shot) await")[0] + r"""
  const all = () => p.locator('[data-purchase-line]').evaluateAll((rs) => rs.map((tr) => tr.querySelector('[data-line-item]')?.innerText ?? null)), saves = () => sent.length;
  // Enter held down in the first list, then on its button: the keyboard repeats it
  for (const start of ['[data-pick]', '[data-link]']) {
    await row(0).locator(start).focus();
    for (let i = 0; i < 40; i++) { await p.keyboard.down('Enter'); await p.waitForTimeout(33); }
    await p.keyboard.up('Enter'); out['held ' + start] = saves(); await p.waitForTimeout(1100);
    await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('[data-link]');
  }
  // tapped again and again, faster than anybody reads the question
  await row(0).locator('[data-pick]').focus();
  for (let i = 0; i < 12; i++) { await p.keyboard.press('Enter'); await p.waitForTimeout(350); }
  out.tapped = [saves(), await row(0).locator('[data-link]').innerText()];
  // read, and then pressed: linked, and the next line is not
  await p.waitForTimeout(1100); await p.keyboard.press('Enter'); await linked(0); await p.waitForTimeout(300);
  out.answered = [saves(), (await all()).map((x) => x !== null)];
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestAFarOneIsAnsweredAfterAPause(Items, APICase):
    def test_enter_held_or_tapped_links_no_far_item(self):
        """Four lines that carry another medicine's barcode: the guess is far under 80% like the paper's name in each. The key that asked the
        question answered it too, and the cursor was already on the next one: Enter held for a second linked all four (REVIEW, 25/12/2026)."""
        catalog.create_item(self.db, self.ctx, {"name_en": "Qorbex 5 mg 30 tab", "public_price": 5000}, barcodes=["6221025012345"])
        lines = self.file(NAMES[:3], [(raw, "") for raw, _ in FILE], barcode="6221025012345")
        self.assertTrue(all(l["candidates"][0]["score"] < 0.8 for l in lines))
        out = run_node(self, HELD, "owner", OWNER_PW, self.invoice)
        self.assertEqual((out["held [data-pick]"], out["held [data-link]"]), (0, 0))
        self.assertEqual(out["tapped"], [0, "متأكد؟ اضغط مرة أخرى"])
        self.assertEqual(out["answered"], [1, [True, False, False, False]])


TWICE = SCRIPT.split("  if (shot) await")[0] + r"""
  await p.route('**/api/purchases/*/lines/*', async (r) => { await new Promise((ok) => setTimeout(ok, 800)); await r.continue(); });
  const all = () => p.locator('[data-purchase-line]').evaluateAll((rs) => rs.map((tr) => !!tr.querySelector('[data-line-item]')));
  await row(0).locator('[data-link]').click(); await row(1).locator('[data-link]').click(); await p.waitForTimeout(100); out.during = sent.length;
  await linked(0); await p.waitForTimeout(1200);
  out.after = [sent.length, await all(), await p.locator('#toast').innerText()];
  await row(1).locator('[data-link]').click(); await linked(1); out.then = await all();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOneSaveAtATime(Items, APICase):
    def test_a_press_on_the_next_guess_waits_for_the_save_before_it(self):
        """Sent while the first was on its way it carried the invoice's old version: refused, and the page drawn again under his hand."""
        self.file()
        out = run_node(self, TWICE, "owner", OWNER_PW, self.invoice)
        self.assertEqual((out["during"], out["after"]), (1, [1, [True, False, False, False], ""]))
        self.assertEqual(out["then"], [True, True, False, False])


class TestWhatTheListHolds(Items, DBTestCase):
    def test_the_item_found_by_its_barcode_is_in_the_list(self):
        """Its name is another one, so it is asked for, and the list was made of near names only: nobody could say yes to it."""
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Qorbex 5 mg 30 tab", "public_price": 5000}, barcodes=["6221025012345"])
        line = self.file(lines=[("ZANFLEX SYRUP 100ML", None)], barcode="6221025012345")[0]
        self.assertEqual((line["match_status"], line["item_id"]), ("suggested", item))
        first = line["candidates"][0]
        self.assertEqual((first["item_id"], first["label"], first["reasons"]), (item, "Qorbex 5 mg 30 tab", ["barcode"]))
        self.assertLess(first["score"], 0.8)
        self.assertEqual(sum(c["item_id"] == item for c in line["candidates"]), 1)
        self.assertGreater(len(line["candidates"]), 1)


if __name__ == "__main__":
    import unittest
    unittest.main()

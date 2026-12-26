"""A purchase line that is refused stays as he typed it (the assistant's second day, 24/12/2026). The refusal emptied the boxes, the item with them, and
its message named nothing: his eyes were on the paper, he scanned the next box, and of two boxes one line was in the invoice. Synthetic items."""
from app.catalog import service as catalog
from app.core.errors import ValidationFailed
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase, OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

FIRST, SECOND = "6221025012345", "6221033101238"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice, first, second] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('#qaQ');
  const out = {}, key = (k) => p.keyboard.press(k);
  const now = () => p.evaluate(() => ({ boxes: ['qaQ', 'qaQty', 'qaExp', 'qaDisc'].map((i) => document.getElementById(i).value), cursor: document.activeElement.id, red: [...document.querySelectorAll('#qa [aria-invalid=true]')].map((x) => x.id),
    said: document.querySelector('#qaErr').innerText, toast: document.querySelector('#toast').innerText, lines: document.querySelectorAll('[data-purchase-line]').length }));
  const scan = async (code) => { await p.waitForTimeout(150); await p.keyboard.type(code, { delay: 4 }); await key('Enter'); await p.waitForTimeout(500); };
  const box = async (id, text) => { await p.focus('#' + id); await key('Control+a'); await p.keyboard.type(text, { delay: 70 }); };
  const add = async () => { const answer = p.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/lines')); await key('Control+Enter'); await answer; await p.waitForTimeout(300); };
  await p.focus('#qaQ'); await scan(first); await box('qaQty', '3'); await box('qaDisc', '20'); await box('qaExp', '1328'); await add(); out.refused = await now();
  await scan(second); out.next = await now();                                           // the next box, his eyes on the paper
  // he corrects another box first, and then the one that was wrong, and scans before the line is in: it still stands in its boxes
  await box('qaQty', '4'); await scan(second); out.other = await now(); await box('qaExp', '1228'); await scan(second); out.ready = await now();
  await p.focus('#qaExp'); await add(); out.fixed = await now();
  await scan(second); await box('qaExp', '1229'); await box('qaDisc', '120'); await add(); out.again = await now();
  await p.click('#qaQ'); await scan(first);                                            // he leaves that line by his own press
  // the wrong box is not the one he stands in: the bonus, and then the price
  await box('qaBonus', '10000000'); await box('qaDisc', '15'); await box('qaExp', '1129'); await add(); out.bonus = await now();
  await box('qaBonus', '0'); await box('qaPrice', '99999999'); await p.focus('#qaExp'); await add(); out.price = await now();
  await p.click('#qaQ'); await scan(first); out.left = await now();
  // changed on another device meanwhile: the line still waits in its boxes, and goes in with the next press
  await box('qaQty', '5'); await box('qaExp', '1129'); await box('qaDisc', '15');
  await p.evaluate(async (id) => { const v = (await (await fetch('/api/purchases/' + id)).json()).invoice.version;
    await fetch('/api/purchases/' + id, { method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ version: v, changes: { invoice_no: 'A-1' } }) }); }, invoice);
  await p.focus('#qaDisc'); await add(); await p.waitForTimeout(300); out.stale = await now(); await p.focus('#qaDisc'); await add(); out.in = await now();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestARefusedLineStays(APICase):
    def test_the_line_waits_with_the_cursor_in_the_wrong_box(self):
        for name, code in (("Zanomep 20 mg 14 cap", FIRST), ("Zanvit C 500 mg 20 tab", SECOND)):
            catalog.create_item(self.db, self.ctx, {"name_en": name, "public_price": 5000}, barcodes=[code])
        service = Purchasing(self.db, self.s)
        invoice = service.create_manual(self.ctx)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, invoice, FIRST, SECOND)
        r = out["refused"]
        self.assertIn("ZANOMEP", r["boxes"][0].upper())
        self.assertEqual((r["boxes"][1:], r["cursor"], r["red"], r["lines"]), (["3", "1328", "20"], "qaExp", ["qaExp"], 0), r)
        self.assertRegex(r["said"].upper(), r"^لم يُضف: ZANOMEP 20 MG 14 CAP.*\. .*تاريخ صلاحية")
        self.assertEqual((out["next"]["boxes"], out["next"]["cursor"], out["next"]["lines"]), (r["boxes"], "qaExp", 0))
        self.assertIn("لم تُضف هذه العلبة", out["next"]["toast"])
        for step, boxes, red in (("other", ["4", "1328", "20"], ["qaExp"]), ("ready", ["4", "1228", "20"], [])):
            self.assertIn("ZANOMEP", out[step]["boxes"][0].upper(), step)
            self.assertEqual((out[step]["boxes"][1:], out[step]["red"], out[step]["lines"]), (boxes, red, 0), step)
            self.assertIn("لم يدخل الفاتورة بعد", out[step]["toast"], step)
        self.assertEqual((out["fixed"]["lines"], out["fixed"]["said"], out["fixed"]["red"], out["fixed"]["cursor"]), (1, "", [], "qaQ"))
        a = out["again"]
        self.assertIn("ZANVIT", a["boxes"][0].upper())
        self.assertEqual((a["cursor"], a["red"], a["lines"]), ("qaDisc", ["qaDisc"], 1), a)
        for step, wrong in (("bonus", "qaBonus"), ("price", "qaPrice")):
            self.assertEqual((out[step]["cursor"], out[step]["red"], out[step]["lines"]), (wrong, [wrong], 1), out[step])
        self.assertIn("ZANOMEP", out["left"]["boxes"][0].upper())
        self.assertEqual((out["left"]["red"], out["left"]["said"], out["left"]["cursor"]), ([], "", "qaQty"))
        self.assertEqual((out["stale"]["boxes"][1:], out["stale"]["lines"]), (["5", "1129", "15"], 1), out["stale"])
        self.assertEqual(out["in"]["lines"], 2)
        self.assertEqual([(x["qty"], x["expiry_date"], x["discount_bp"]) for x in service.get(self.ctx, invoice)["lines"]], [(4, "2028-12-31", 2000), (5, "2029-11-30", 1500)])


class TestARefusalNamesItsBox(DBTestCase):
    def test_each_refusal_says_which_box(self):
        item, service = catalog.create_item(self.db, self.ctx, {"name_en": "Zanomep 20 mg 14 cap", "public_price": 5000}), Purchasing(self.db)
        invoice = service.create_manual(self.ctx)
        good = {"item_id": item, "qty": 2, "public_price": 5000, "discount_bp": 2000, "expiry_date": "12-2030"}
        for field, value in (("expiry_date", "13-28"), ("expiry_date", "06-2020"), ("expiry_date", "06-2068"), ("discount_bp", 12000), ("qty", 2.5), ("qty", 10 ** 9), ("bonus_qty", -1),
                             ("bonus_qty", 10 ** 7), ("public_price", 0), ("public_price", -5), ("public_price", 10 ** 10), ("tax_amount", 1.5)):
            with self.subTest(field=field, value=value), self.assertRaises(ValidationFailed) as e:
                service.add_line(self.ctx, invoice, {**good, field: value}, None, picked=True)
            self.assertEqual(e.exception.details.get("field"), field, e.exception.message)
        self.assertEqual(service.get(self.ctx, invoice)["lines"], [])                                    # refused whole, never half

    def test_a_line_already_there_names_the_box_he_changed(self):
        item, service = catalog.create_item(self.db, self.ctx, {"name_en": "Zanomep 20 mg 14 cap", "public_price": 5000}), Purchasing(self.db)
        invoice = service.create_manual(self.ctx)
        service.add_line(self.ctx, invoice, {"item_id": item, "qty": 99_990, "public_price": 5000, "discount_bp": 2000, "expiry_date": "12-2030"}, None, picked=True)
        line = service.get(self.ctx, invoice)["lines"][0]["id"]
        for changes, field in (({"bonus_qty": 50}, "bonus_qty"), ({"qty": 100_050}, "qty"), ({"qty": 100_050, "bonus_qty": 5}, "qty")):
            with self.subTest(changes=changes), self.assertRaises(ValidationFailed) as e:
                service.update_line(self.ctx, invoice, line, changes, service.get(self.ctx, invoice)["invoice"]["version"])
            self.assertEqual((e.exception.code, e.exception.details.get("field")), ("qty_over_ceiling", field))


if __name__ == "__main__":
    import unittest
    unittest.main()

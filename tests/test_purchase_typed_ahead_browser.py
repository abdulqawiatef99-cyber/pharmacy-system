"""A quick hand has the next item's name while the line before it is still being saved (25/12/2026). Its first letters went into the discount of the line
that was leaving and were wiped with it: «zanvit» came out as «it». Synthetic items; the server's answer is made late here."""
from app.catalog import service as catalog
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  let late = 0, gone = false;
  await p.route('**/api/purchases/*/lines', async (r) => { if (gone) return r.abort(); await new Promise((ok) => setTimeout(ok, late)); return r.continue(); });
  await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('#qaQ');
  const out = {}, key = (k) => p.keyboard.press(k), wait = (ms) => p.waitForTimeout(ms);
  const now = () => p.evaluate(() => ({ name: document.querySelector('#qaQ').value.toLowerCase(), boxes: ['qaQty', 'qaExp', 'qaDisc'].map((i) => document.getElementById(i).value), cursor: document.activeElement.id,
    red: [...document.querySelectorAll('#qa [aria-invalid=true]')].map((x) => x.id), said: document.querySelector('#qaErr').innerText.toLowerCase(), found: document.querySelectorAll('#qaRes [data-qa]').length,
    lines: document.querySelectorAll('[data-purchase-line]').length, seen: [...document.querySelectorAll('#qa label.grow input')].filter((x) => x.offsetParent).length }));
  const box = async (id, text) => { await p.focus('#' + id); await key('Control+a'); await p.keyboard.type(text, { delay: 70 }); };
  const fill = async (qty, exp) => { await box('qaQty', qty); await box('qaDisc', '20'); await box('qaExp', exp); };
  const hand = (text) => p.keyboard.type(text, { delay: 80 });
  await p.focus('#qaQ'); await hand('zanomep'); await key('Enter'); await wait(500); await fill('3', '1228');
  // the name of the next item, begun at once
  late = 700; await key('Control+Enter'); await hand('zanvit'); out.typing = await now(); await wait(900); out.name = await now();
  await key('Enter'); await wait(400); await fill('4', '1229');
  // name and Enter, both before the answer: the item is taken when the boxes are there
  await key('Control+Enter'); await hand('zandrol'); await key('Enter'); await wait(1200); out.taken = await now();
  await fill('5', '1230');
  // a code by hand, its last digit just before the answer
  late = 420; await key('Control+Enter'); await hand('4521'); await wait(900); out.code = await now();
  // refused: the line stands in its boxes as he wrote it, and nothing of the next name is in them
  await fill('6', '1328'); late = 500; await key('Control+Enter'); await hand('zan'); await wait(900); out.refused = await now();
  // no network: the same, and the cursor is where it was
  await box('qaExp', '1231'); gone = true; await key('Control+Enter'); await hand('zan'); await wait(4200); out.lost = await now();
  gone = false; late = 300;
  // with the mouse, and his hands back on the keys
  await p.focus('#qaExp'); await p.click('#qaAdd'); await hand('zanv'); await wait(900); out.mouse = await now();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestWhatHeTypesAhead(APICase):
    def test_the_next_name_is_whole(self):
        for name, code in (("Zanomep 20 mg 14 cap", None), ("Zanvit C 500 mg 20 tab", None), ("Zandrol 10 mg 20 tab", None), ("Zanplex 30 cap", "4521")):
            catalog.create_item(self.db, self.ctx, {"name_en": name, "public_price": 5000, **({"code": code} if code else {})})
        service = Purchasing(self.db, self.s)
        invoice = service.create_manual(self.ctx)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, invoice)
        self.assertEqual((out["name"]["name"], out["name"]["cursor"], out["name"]["lines"]), ("zanvit", "qaQ", 1), out["name"])
        self.assertEqual((out["name"]["found"], out["typing"]["seen"], out["name"]["seen"]), (1, 1, 1))                      # the search has begun by itself, and one box is seen all the time
        self.assertEqual((out["typing"]["name"], out["typing"]["boxes"]), ("zanomep 20 mg 14 cap", ["3", "1228", "20"]))      # the line that leaves is as he wrote it
        self.assertEqual((out["taken"]["name"], out["taken"]["cursor"], out["taken"]["lines"]), ("zandrol 10 mg 20 tab", "qaQty", 2), out["taken"])
        self.assertEqual((out["code"]["name"], out["code"]["cursor"], out["code"]["lines"]), ("zanplex 30 cap", "qaQty", 3), out["code"])      # a whole code takes its item, as ever
        r = out["refused"]
        self.assertEqual((r["name"], r["boxes"], r["cursor"], r["red"], r["lines"], r["seen"]), ("zanplex 30 cap", ["6", "1328", "20"], "qaExp", ["qaExp"], 3, 1), r)
        self.assertIn("zanplex", r["said"])
        self.assertEqual((out["lost"]["name"], out["lost"]["boxes"], out["lost"]["cursor"], out["lost"]["lines"]), ("zanplex 30 cap", ["6", "1231", "20"], "qaExp", 3), out["lost"])
        self.assertEqual((out["mouse"]["name"], out["mouse"]["lines"]), ("zanv", 4), out["mouse"])
        self.assertEqual([(x["qty"], x["expiry_date"], x["discount_bp"]) for x in service.get(self.ctx, invoice)["lines"]],
                         [(3, "2028-12-31", 2000), (4, "2029-12-31", 2000), (5, "2030-12-31", 2000), (6, "2031-12-31", 2000)])


if __name__ == "__main__":
    import unittest
    unittest.main()

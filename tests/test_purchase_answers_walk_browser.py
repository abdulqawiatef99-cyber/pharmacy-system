"""The answers of a purchase line's search are taken as at the sale (24/12/2026): the first is marked ↵, ↑ and ↓ walk among them, Enter
takes the marked one. The arrows did nothing here, and the same keys that sold the 600 wrote the 400 in the invoice. And what is not there
by the name he typed is answered with near names, which no Enter takes: «voltaren» wrote another spray. Synthetic items."""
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
  await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('#qaQ');
  const out = {}, key = (k) => p.keyboard.press(k);
  const seen = () => p.evaluate(() => ({ names: [...document.querySelectorAll('#qaRes [data-qa]')].map((b) => b.innerText.replace(/\s+/g, ' ')), marked: [...document.querySelectorAll('#qaRes [data-qa]')].flatMap((b, i) => (b.querySelector('.enter') ? [i] : [])),
    lit: document.querySelectorAll('#qaRes .on').length, said: document.querySelector('#qaRes .search-hint')?.nextElementSibling?.innerText || '', cursor: document.activeElement.id, picked: document.querySelector('#qaPicked').innerText !== '', box: document.querySelector('#qaQ').value }));
  const type = async (text) => { await p.focus('#qaQ'); await key('Control+a'); await key('Delete'); await p.waitForFunction(() => !document.querySelector('#qaRes [data-qa]'));
    await p.keyboard.type(text); await p.waitForSelector('#qaRes [data-qa]'); };

  await type('ibuproxan'); out.first = await seen();
  await key('ArrowDown'); out.down = await seen(); await key('ArrowDown'); await key('ArrowDown'); await key('ArrowUp'); out.up = await seen();
  await key('Enter'); await p.waitForFunction(() => document.activeElement.id === 'qaQty'); out.second = await seen();
  await type('ibuproxan'); await key('Enter'); await p.waitForFunction(() => document.activeElement.id === 'qaQty'); out.enter = await seen();
  // near names: shown, none is marked, Enter takes none, ↓ and Enter take the one he chose
  await type('volterox'); out.near = await seen();
  await key('Enter'); await key('Enter'); await p.waitForTimeout(400); out.nearEnter = await seen();
  await key('ArrowDown'); out.nearDown = await seen(); await key('Enter'); await p.waitForFunction(() => document.activeElement.id === 'qaQty'); out.nearTaken = await seen();
  // Enter before the answers have come: the only item he named goes in, several are shown first, and so is a guess
  const fast = async (text) => { await p.focus('#qaQ'); await key('Control+a'); await p.keyboard.type(text); await key('Enter'); };
  await fast('ibuproxan 600'); await p.waitForFunction(() => document.activeElement.id === 'qaQty'); out.fast = await seen();
  await fast('ibuproxan'); await p.waitForSelector('#qaRes [data-qa]'); out.several = await seen(); await key('ArrowDown'); await key('Enter'); await p.waitForFunction(() => document.activeElement.id === 'qaQty'); out.chosen = await seen();
  await fast('ibuproxan 700'); await p.waitForSelector('#qaRes [data-qa]'); out.other = await seen();
  // an arrow never moves among the answers to other words
  await p.route('**/api/items?*', async (r) => { await new Promise((ok) => setTimeout(ok, 900)); await r.continue(); });
  await type('volex'); await p.keyboard.type('i'); await key('ArrowDown'); await key('ArrowDown'); out.late = await seen();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestPurchaseAnswersWalk(APICase):
    def test_the_marked_answer_is_taken_and_a_guess_never_by_enter_alone(self):
        for strength, price in ((400, 3000), (600, 4000), (800, 5000)):
            catalog.create_item(self.db, self.ctx, {"name_en": f"Ibuproxan {strength} mg 30 tab", "public_price": price}, force=True)
        catalog.create_item(self.db, self.ctx, {"name_en": "Volex 120mg spray", "public_price": 26000}, force=True)
        invoice = Purchasing(self.db, self.s).create_manual(self.ctx)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, invoice)
        self.assertEqual((len(out["first"]["names"]), out["first"]["marked"], out["first"]["lit"], out["first"]["said"]), (3, [0], 1, ""), out["first"])
        self.assertEqual((out["down"]["marked"], out["up"]["marked"], out["down"]["cursor"]), ([1], [1], "qaQ"))
        self.assertIn("600", out["second"]["box"])
        self.assertIn("400", out["enter"]["box"])
        self.assertEqual((out["near"]["marked"], out["near"]["lit"], out["near"]["said"]), ([], 0, "اختر الصنف بالسهم ↓ أو بالماوس"))
        self.assertIn("VOLEX", out["near"]["names"][0].upper())
        self.assertEqual((out["nearEnter"]["picked"], out["nearEnter"]["cursor"], out["nearEnter"]["names"]), (False, "qaQ", out["near"]["names"]))
        self.assertEqual(out["nearDown"]["marked"], [0])
        self.assertIn("VOLEX", out["nearTaken"]["box"].upper())
        self.assertIn("600", out["fast"]["box"])
        self.assertTrue(out["fast"]["picked"])
        self.assertEqual((len(out["several"]["names"]), out["several"]["marked"], out["several"]["picked"]), (3, [0], False), out["several"])
        self.assertIn("600", out["chosen"]["box"])
        self.assertEqual((len(out["other"]["names"]), out["other"]["marked"], out["other"]["picked"]), (3, [], False), out["other"])
        self.assertEqual((out["late"]["names"], out["late"]["picked"]), ([], False))


if __name__ == "__main__":
    import unittest
    unittest.main()

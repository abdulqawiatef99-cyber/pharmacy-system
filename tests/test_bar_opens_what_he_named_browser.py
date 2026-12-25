"""Enter in the bar's search opens what he named (REVIEW2 on 978 and the pharmacist's second day, 24/12/2026). «gli» typed for a medicine opened «الرسائل
والمهام», because its keys on the other keyboard stand inside that title; and a customer's own name opened a medicine that sounds like it. Invented names."""
from app.catalog import service as cat
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, texts] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = {};
  for (const [text, wait] of JSON.parse(texts).flatMap((t) => [[t, 0], [t, 700]])) {
    await p.goto('about:blank'); await p.goto(base + '/#/counts'); await p.waitForSelector('#gsQ'); await p.waitForTimeout(150);
    await p.click('#gsQ'); await p.keyboard.type(text, { delay: 15 }); if (wait) await p.waitForTimeout(wait);              // at once, as a quick hand does; and after the answers came
    await p.keyboard.press('Enter'); await p.waitForFunction(() => location.hash !== '#/counts', null, { timeout: 4000 }).catch(() => {});
    (out[text] ||= []).push(await p.evaluate(() => location.hash));
  }
  await p.goto('about:blank'); await p.goto(base + '/#/counts'); await p.click('#gsQ'); await p.keyboard.type('gli'); await p.waitForSelector('#gsBox [data-g=items]'); await p.keyboard.press('ArrowDown'); await p.keyboard.press('Enter');
  await p.waitForFunction(() => location.hash !== '#/counts'); out.arrow = await p.evaluate(() => location.hash);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestEnterOpensWhatHeNamed(APICase):
    def test_a_medicine_a_customer_and_a_screen(self):
        import json
        item = lambda en, ar=None: f"#/items/{cat.create_item(self.db, self.ctx, {'name_en': en, 'name_ar': ar, 'public_price': 1000})}"      # noqa: E731
        want = {"gli": item("Glizan 2 mg 30 tab"), "ant": item("Antzan 200 mg 24 cap"), "بارك": item("Barkzan 50 mg 10 tab", "باركزان 50 مجم 10 قرص"),
                "امبا": item("Ambazan 10 mg 20 tab", "امبازان 10 مجم 20 قرص")}
        item("Amlzan 5 mg 20 tab", "املزان 5 مجم 20 قرص"), item("Amelabd 5 mg 10 tab", "امل عابدين كريم")
        want["أمل عبد"] = f"#/customers/{Sales(self.db).create_customer(self.ctx, name='أمل عبد التجربة')}"
        want.update({"hglwv,thj": "#/expenses", "الشيفت": "#/shift", "عجز": None})                      # a screen by its title on the wrong keyboard, by its title, by its word
        out = run_node(self, SCRIPT, "owner", OWNER_PW, json.dumps(list(want), ensure_ascii=False))
        self.assertNotIn("#/items/", " ".join(out["عجز"]))
        want["عجز"] = out["عجز"][0]
        self.assertNotEqual(want["عجز"], "#/counts")
        self.assertEqual({k: out[k] for k in want}, {k: [v, v] for k, v in want.items()})
        self.assertNotEqual(out["arrow"], want["gli"])                                                    # the screen is there, one step below


if __name__ == "__main__":
    import unittest
    unittest.main()

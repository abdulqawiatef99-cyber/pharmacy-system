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

# The answers come late, each after its own time: which press opens what?
LATE = SCRIPT[:SCRIPT.index("  const out = {};")] + r"""
  const after = { gli: 500, ant: 1500 }, out = {}; let down = false, no = false;
  await p.route('**/api/search?*', async (r) => { if (down) return r.abort();
    if (no) return r.fulfill({ status: 403, contentType: 'application/json', body: '{"error":{"code":"forbidden","message":"no"}}' });
    await new Promise((ok) => setTimeout(ok, after[new URL(r.request().url()).searchParams.get('q')] || 0)); return r.continue(); });
  const fresh = async () => { await p.goto('about:blank'); await p.goto(base + '/#/counts'); await p.waitForSelector('#gsQ'); await p.waitForTimeout(150); await p.click('#gsQ'); };
  const at = () => p.evaluate(() => location.hash);
  // Enter for one text, and another text typed before its answer came
  await fresh(); await p.keyboard.type('gli', { delay: 15 }); await p.keyboard.press('Enter'); await p.waitForTimeout(100);
  await p.keyboard.press('Control+a'); await p.keyboard.type('ant', { delay: 15 }); await p.waitForTimeout(2600);
  out.other = await at(); await p.keyboard.press('Enter'); await p.waitForTimeout(400); out.then = await at();
  // Enter twice, before the answer
  await fresh(); await p.keyboard.type('gli', { delay: 15 }); await p.keyboard.press('Enter'); await p.waitForTimeout(150); await p.keyboard.press('Enter'); await p.waitForTimeout(1300);
  out.twice = await at();
  // no answer at all: a screen that only resembles what he typed is not opened in its place
  down = true; await fresh(); await p.keyboard.type('gli', { delay: 15 }); await p.keyboard.press('Enter'); await p.waitForTimeout(3200);
  out.none = await at(); down = false; await p.keyboard.press('Enter'); await p.waitForTimeout(1200);      // the network is back: the same Enter asks again
  out.back = await at();
  // whoever may not search the names finds his screens as before
  no = true; await fresh(); await p.keyboard.type('عجز', { delay: 15 }); await p.keyboard.press('Enter'); await p.waitForTimeout(500);
  out.mine = await at();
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
        # among three suppliers, the one he named; and a medicine by the keys of its name on the other keyboard, whose letters stand inside «المصروفات»
        cat.create_supplier(self.db, self.ctx, name="بندرزان التجربة"), cat.create_supplier(self.db, self.ctx, name="جندرزان التجربة")
        want["درزان"] = f"#/suppliers/{cat.create_supplier(self.db, self.ctx, name='شركة درزان التجربة')}"
        want["wv,t"] = item("Srofzan 5 mg 10 tab", "صروفزان 5 مجم 10 قرص")
        want.update({"hglwv,thj": "#/expenses", "الشيفت": "#/shift", "عجز": None})                      # a screen by its title on the wrong keyboard, by its title, by its word
        out = run_node(self, SCRIPT, "owner", OWNER_PW, json.dumps(list(want), ensure_ascii=False))
        self.assertNotIn("#/items/", " ".join(out["عجز"]))
        want["عجز"] = out["عجز"][0]
        self.assertNotEqual(want["عجز"], "#/counts")
        self.assertEqual({k: out[k] for k in want}, {k: [v, v] for k, v in want.items()})
        self.assertNotEqual(out["arrow"], want["gli"])                                                    # the screen is there, one step below

    def test_an_answer_opens_only_the_text_it_was_asked_for(self):
        """Enter belongs to the text that stood in the box: another text typed since is not opened by it, on nothing but the screens that are
        there at once (Codex on 1009), and a second press opens the medicine and not the screen that waits beside it."""
        item = lambda en: f"#/items/{cat.create_item(self.db, self.ctx, {'name_en': en, 'public_price': 1000})}"      # noqa: E731
        gli, ant = item("Glizan 2 mg 30 tab"), item("Antzan 200 mg 24 cap")
        out = run_node(self, LATE, "owner", OWNER_PW)
        self.assertEqual(out, {"other": "#/counts", "then": ant, "twice": gli, "none": "#/counts", "back": gli, "mine": "#/owner-reports/shifts"})


if __name__ == "__main__":
    import unittest
    unittest.main()

"""A return to a supplier is written once, and nobody is asked for a PIN he did not ask for (the pharmacist's second day, 24/12/2026).

After «✓ مرتجع رقم 2 تم التسجيل» the screen stayed as it was, for its own address is where it was sent: the line, the balance before it and the
cursor on the button. Enter again, four seconds later, was another return: two boxes and their money went out each time. And the price that the
page asks for by itself opened the owner's PIN box at every item, with the number of boxes typed into it as the PIN. Synthetic data."""
from app.catalog import service as cat
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_supplier_return_box_only import BOX, Base, PW

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sup] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { posts: 0, boxes: [] }; let late = 0;
  await p.route('**/api/supplier-returns', async (r) => { if (r.request().method() === 'POST') { out.posts++; await new Promise((ok) => setTimeout(ok, late)); } return r.continue(); });
  const boxes = async () => out.boxes.push(...await p.evaluate(() => [...document.querySelectorAll('dialog[open]')].map((d) => d.innerText.slice(0, 60))));
  await p.goto(base + '/#/supplier-returns'); await p.waitForSelector('#srQ');
  const fill = async (...names) => { await p.selectOption('#srSup', sup);
    for (const [i, n] of names.entries()) { await p.fill('#srQ', n); await p.locator('#srRes [data-pick]').first().click(); await p.waitForSelector(`#srLines [data-sq="${i}"]`); await p.waitForTimeout(250); await boxes(); } };
"""
TAIL = r"""
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""
ONCE = HEAD + r"""
  await fill('Strip');
  await p.focus('#srGo'); await p.keyboard.press('Enter');
  await p.waitForFunction(() => /مرتجع رقم 1/.test(document.querySelector('#toast').innerText) && /ابحث عن الصنف/.test(document.querySelector('#srLines')?.innerText || ''));
  await p.waitForFunction(() => document.querySelectorAll('#srBox tbody tr a').length === 1);      // it stands in the list under the empty form
  out.at = await p.evaluate(() => !!document.activeElement.closest('#srNew'));                      // the printer's card (there is none here) does not take the keyboard
  await p.waitForTimeout(4200);                                                                     // past the server's own guard against a double press
  await p.keyboard.press('Enter'); await p.waitForTimeout(300); await p.keyboard.press('Escape'); await p.focus('#srGo'); await p.keyboard.press('Enter'); await p.waitForTimeout(400);
  out.after = out.posts;
  // the next one, whose answer is slow, pressed three times
  late = 900; await fill('Strip'); await p.focus('#srGo'); for (let i = 0; i < 3; i++) { await p.keyboard.press('Enter'); await p.waitForTimeout(120); }
  await p.waitForFunction(() => document.querySelectorAll('#srBox tbody tr a').length === 2);
""" + TAIL
QUIET = HEAD + r"""
  await fill('Strip', 'Second');
  await p.locator('#srLines [data-sq="1"]').fill('2'); await p.locator('#srLines [data-sq="1"]').dispatchEvent('change'); await boxes();
  await p.click('#srGo'); await p.waitForFunction(() => document.querySelectorAll('#srBox tbody tr a').length === 1);
""" + TAIL


@needs_browser
class TestOnce(Base):
    def returned(self):
        return [r["n"] for r in self.db.all("SELECT sum(l.qty_base) n FROM supplier_return_lines l JOIN supplier_returns r ON r.id=l.return_id GROUP BY r.id ORDER BY r.return_no")]

    def test_a_saved_return_leaves_an_empty_form(self):
        before = self.balance()
        out = run_node(self, ONCE, "owner", OWNER_PW, self.sup)
        self.assertEqual((self.returned(), self.on_hand(), self.balance()), ([3, 3], 24, before - 2 * BOX))      # two he meant, a box each
        self.assertEqual((out["after"], out["posts"], out["at"]), (1, 2, True))

    def test_whoever_may_not_see_the_price_is_asked_nothing(self):
        second = cat.create_item(self.db, self.ctx, {"name_en": "Second cap", "pack_size": 2, "public_price": 9000})
        self.buy(self.sup, second, "INV-2", "S2", 5, 8000)
        self.assertFalse(self.pharm.can("suppliers.pay") or self.pharm.can("costs.read"))
        out = run_node(self, QUIET, "pharm1", PW, self.sup)
        self.assertEqual(out["boxes"], [])
        self.assertEqual((out["posts"], self.returned()), (1, [7]))                                  # and the return is saved: 3 strips and 2 boxes of 2
        self.assertEqual(self.total_of(self.db.one("SELECT id FROM supplier_returns")["id"]), BOX + 2 * 8000)      # priced by the server, from the supplier's own invoices


if __name__ == "__main__":
    import unittest
    unittest.main()

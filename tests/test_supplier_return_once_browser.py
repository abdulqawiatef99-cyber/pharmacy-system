"""A return to a supplier is written once, and nobody is asked for a PIN he did not ask for (the pharmacist's second day, 24/12/2026).

After «✓ مرتجع رقم 2 تم التسجيل» the screen stayed as it was, for its own address is where it was sent: the line, the balance before it and the
cursor on the button. Enter again, four seconds later, was another return: two boxes and their money went out each time. And the price that the
page asks for by itself opened the owner's PIN box at every item, with the number of boxes typed into it as the PIN. Synthetic data."""
from app.catalog import service as cat
from app.core import people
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
  await p.evaluate(() => { window.said = []; const t = document.querySelector('#toast'); new MutationObserver(() => window.said.push(t.innerText)).observe(t, { childList: true, subtree: true, characterData: true }); });
  const heard = async (rx) => (await p.evaluate(() => window.said)).filter((t) => rx.test(t));                     // every word the page said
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

# What is still on its way when a return is saved belongs to the saved one: the price of its line, the lot he changed, an item he picked.
LATE = HEAD + r"""
  const held = []; let hold = null;                                     // the answers that are kept back, and which
  for (const what of ['suggest', 'cap']) await p.route(`**/api/supplier-returns/${what}*`, async (r) => { if (hold === 'price') await new Promise((ok) => held.push(ok)); return r.continue(); });
  await p.route('**/api/items/*/card', async (r) => { if (hold === 'card') await new Promise((ok) => held.push(ok)); return r.continue(); });
  const free = async () => { hold = null; held.splice(0).forEach((ok) => ok()); await p.waitForTimeout(500); };
  const rows = () => p.evaluate(() => [...document.querySelectorAll('#srLines tr')].map((r) => r.innerText.split('\n')[0].trim().toLowerCase()));
  const pick = async (n) => { await p.fill('#srQ', n); await p.locator('#srRes [data-pick]').first().click(); };
  const said = (rx) => p.waitForFunction((t) => new RegExp(t).test(document.querySelector('#toast').innerText), rx);
  // one box of the first item is saved while its price is still on its way; then a box of the second is meant for the next return
  await p.selectOption('#srSup', sup); hold = 'price'; await pick('Strip'); await p.waitForSelector('#srLines [data-sq="0"]');
  await p.click('#srGo'); await said('مرتجع رقم 1'); await p.waitForFunction(() => /ابحث عن الصنف/.test(document.querySelector('#srLines')?.innerText || ''));
  const waiting = held.splice(0); hold = null;
  await p.selectOption('#srSup', sup); await pick('Second'); await p.waitForSelector('#srLines [data-sq="0"]'); await p.waitForTimeout(200);
  waiting.forEach((ok) => ok()); await p.waitForTimeout(500);
  out.late = await rows();
  // an item whose card has not come: the return is not saved without it, and when it comes it stands in it
  hold = 'card'; await pick('Strip'); await p.waitForTimeout(100); await p.click('#srGo'); await p.waitForTimeout(200);
  out.early = out.posts; out.word = await p.evaluate(() => document.querySelector('#toast').innerText);
  await free(); out.both = await rows();
  // and he goes to another screen while it is being saved: he is not taken back
  late = 600; await p.click('#srGo'); await p.waitForTimeout(100); await p.evaluate(() => { location.hash = '#/home'; }); await p.waitForTimeout(1300);
  out.hash = await p.evaluate(() => location.hash); out.broken = await heard(/[a-z]{4}/i);
""" + TAIL
# The return is saved and the page cannot be drawn again: the network dropped in between.
LOST = HEAD + r"""
  await fill('Strip'); await p.fill('#srNote', 'the first');
  let gone = true; await p.route('**/api/suppliers', (r) => (gone ? r.abort() : r.continue()));
  await p.focus('#srGo'); await p.keyboard.press('Enter'); await p.waitForTimeout(4700);      // past the second try of the read, and past the server's guard against a double press
  gone = false; await p.focus('#srGo'); await p.keyboard.press('Enter'); await p.waitForTimeout(700);
  out.after = out.posts; out.said = await heard(/اتصال/);
  await fill('Second'); await p.click('#srGo'); await p.waitForTimeout(700);
""" + TAIL
# While the return is being saved the form holds still: what he adds or corrects then was in no return and went away with the saved lines.
STILL = HEAD + r"""
  await fill('Strip', 'Second');
  const tries = async () => { await p.keyboard.type('9'); await p.locator('#srLines [data-sq="0"]').fill('5', { timeout: 250 }).catch(() => {}); await p.locator('#srLines [data-sx="1"]').click({ timeout: 250 }).catch(() => {});
    await p.locator('#srQ').fill('Second', { timeout: 250 }).catch(() => {}); return p.evaluate(() => ({ lines: [...document.querySelectorAll('#srLines [data-sq]')].map((x) => x.value), held: document.querySelector('#srNew').inert, q: document.querySelector('#srQ').value })); };
  late = 2500; await p.focus('#srGo'); await p.keyboard.press('Enter'); await p.waitForTimeout(100);
  out.during = await tries(); await p.waitForFunction(() => document.querySelectorAll('#srBox tbody tr a').length === 1); out.after = await p.evaluate(() => document.querySelector('#srNew').inert);
  // refused: he goes on where he was
  late = 0; await fill('Strip'); await p.locator('#srLines [data-sq="0"]').fill('99'); await p.locator('#srLines [data-sq="0"]').dispatchEvent('change');
  await p.route('**/api/supplier-returns/cap*', (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{}' }));
  await p.selectOption('#srSup', ''); await p.selectOption('#srSup', sup); await p.waitForFunction(() => !document.querySelector('#srGo').disabled); await p.waitForTimeout(200);
  await p.focus('#srGo'); await p.keyboard.press('Enter'); await p.waitForTimeout(500);
  out.refused = await p.evaluate(() => ({ held: document.querySelector('#srNew').inert, lines: document.querySelectorAll('#srLines [data-sq]').length, cursor: document.activeElement.id || document.activeElement.dataset.sv }));
""" + TAIL
# Begun from an item's own page: the address names the item, and the form that comes after the saved return must not take it again.
NAMED = HEAD + r"""
  await p.goto(base + '/#/supplier-returns?item=' + process.argv[5]); await p.waitForSelector('#srLines [data-sq="0"]');
  await p.selectOption('#srSup', sup); await p.waitForFunction(() => !document.querySelector('#srGo').disabled);
  await p.focus('#srGo'); await p.keyboard.press('Enter');
  await p.waitForFunction(() => document.querySelectorAll('#srBox tbody tr a').length === 1);
  await p.waitForTimeout(4200);
  out.hash = await p.evaluate(() => location.hash); out.lines = await p.locator('#srLines [data-sq]').count();
  await p.focus('#srGo'); await p.keyboard.press('Enter'); await p.waitForTimeout(400);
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
        self.second()
        self.assertFalse(self.pharm.can("suppliers.pay") or self.pharm.can("costs.read"))
        people.set_pin(self.db, self.ctx, self.ctx.user_id, "9753")           # with nobody's PIN no box ever opens, whatever the page asks
        out = run_node(self, QUIET, "pharm1", PW, self.sup)
        self.assertEqual(out["boxes"], [])
        self.assertEqual((out["posts"], self.returned()), (1, [7]))                                  # and the return is saved: 3 strips and 2 boxes of 2
        self.assertEqual(self.total_of(self.db.one("SELECT id FROM supplier_returns")["id"]), BOX + 2 * 8000)      # priced by the server, from the supplier's own invoices

    def second(self):
        second = cat.create_item(self.db, self.ctx, {"name_en": "Second cap", "pack_size": 2, "public_price": 9000})
        self.buy(self.sup, second, "INV-2", "S2", 5, 8000)
        return second

    def test_what_was_asked_for_a_saved_return_stays_out_of_the_next_one(self):
        self.second()
        out = run_node(self, LATE, "owner", OWNER_PW, self.sup)
        self.assertEqual(out["late"], ["second cap"])                       # the saved line came back over it, and a save would have sent what he does not see
        self.assertEqual((out["early"], out["word"]), (1, "انتظر لحظة: الصنف الذي اخترته لم يظهر في القائمة بعد"))
        self.assertEqual(out["both"], ["second cap", "strip tab"])
        self.assertEqual((out["posts"], self.returned(), out["hash"], out["broken"]), (2, [3, 5], "#/home", []))      # a box of three; then a box of two and a box of three

    def test_saved_is_saved_when_the_page_cannot_be_drawn_again(self):
        self.second()
        out = run_node(self, LOST, "owner", OWNER_PW, self.sup)
        self.assertEqual((out["after"], out["posts"], self.returned()), (1, 2, [3, 2]))
        self.assertEqual(out["said"], [])                                   # «saved» is not covered by the word of a read that failed after it
        self.assertEqual([r["note"] for r in self.db.all("SELECT note FROM supplier_returns ORDER BY return_no")], ["the first", None])

    def test_the_form_holds_still_while_it_is_being_saved(self):
        self.second()
        out = run_node(self, STILL, "owner", OWNER_PW, self.sup)
        self.assertEqual(out["during"], {"lines": ["1", "1"], "held": True, "q": ""})       # nothing was taken from him that he could think was in the return
        self.assertFalse(out["after"])
        self.assertEqual(self.returned(), [3 + 2])
        self.assertEqual({k: out["refused"][k] for k in ("held", "lines")}, {"held": False, "lines": 1})
        self.assertIn(out["refused"]["cursor"], ("srGo", "0"))                              # the cursor is in the form, not nowhere

    def test_a_return_begun_from_an_item_ends_on_the_empty_form(self):
        out = run_node(self, NAMED, "owner", OWNER_PW, self.sup, self.item)
        self.assertEqual((out["hash"], out["lines"], out["posts"], self.returned()), ("#/supplier-returns", 0, 1, [3]))


if __name__ == "__main__":
    import unittest
    unittest.main()

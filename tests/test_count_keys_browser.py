"""The drawer is counted down the column: a number, Enter, the next number. Enter used to begin the closing from the first box («8» of the 200s, Enter: «هيفضل في الخزينة 0.00 ج، ويتحوّل
للخزينة الرئيسية 1,600.00 ج. تكمّل التقفيل؟»), or answered in red and stayed in the box, where the next number was written after the one before (5 and 3 made 53 notes); and an arrow took one
note off the number just typed. The keys walk the boxes now, and only the button sends the count. Invented figures."""
from app.core import people
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

START = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}, asked = [], sent = [];
  p.on('pageerror', (e) => { out.error = e.message; });
  p.on('dialog', async (d) => { asked.push(d.message()); await d.accept(); });
  p.on('request', (r) => { if (r.method() === 'POST' && /\/api\/cash\/(close|change-count)$/.test(r.url())) sent.push(r.url().split('/api')[1]); });
  const at = () => p.evaluate(() => { const a = document.activeElement; return a.dataset.d || a.dataset.cc || a.name || a.tagName; });
  const red = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? t.innerText : ''; });
"""
END = r"""
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

CLOSE = START + r"""
  await p.goto(base + '/#/shift');
  await p.click('#shClose [data-d="20000"]');
  await p.keyboard.type('5'); await p.keyboard.press('Enter'); await p.waitForTimeout(700);
  out.second = await at();
  await p.keyboard.type('3'); await p.keyboard.press('NumpadEnter');
  out.third = await at();
  await p.keyboard.type('4'); await p.keyboard.press('ArrowDown');             // it goes down, and the four stays a four
  await p.keyboard.type('2'); await p.keyboard.press('ArrowUp');
  out.back = await at();
  await p.keyboard.type('6');                                                  // the box he came back to is written over, not added to
  out.numbers = await p.$$eval('#shClose [data-d]', (x) => x.map((i) => i.value));
  out.total = await p.locator('#dTotal').innerText();
  const way = [];
  for (let i = 0; i < 25; i++) { await p.keyboard.press('Enter'); way.push(await at()); }     // no coins: Enter, Enter, Enter, and far too many of them
  await p.waitForTimeout(700);
  out.way = way.filter((x, i) => x !== way[i - 1]);
  await p.click('#shClose [name=note]'); await p.keyboard.type('بعد العدّ'); await p.keyboard.press('Enter'); await p.waitForTimeout(700);
  out.untouched = { asked: [...asked], sent: [...sent], red: await red(), open: await p.locator('#shClose').count() };
  if (asked.length || sent.length) { console.log(JSON.stringify(out)); await b.close(); return; }          // a key began the closing
  await p.uncheck('#shClose [name=ho]');                                       // nobody is here to take the money over
  await p.locator('#shClose button.btn.big').focus(); await p.keyboard.press('Enter');         // the button itself, by the keyboard too
  await p.waitForSelector('#shNew, #floatWhy[open]', { timeout: 8000 });
  if (await p.locator('#floatWhy[open]').count()) { await p.fill('#floatWhy [name=why]', 'فكة ناقصة'); await p.click('#floatWhy button[value=ok]'); }
  await p.waitForSelector('#shNew', { timeout: 8000 });
  out.sent = sent;
""" + END

CHANGE = START + r"""
  await p.goto(base + '/#/change-count');
  await p.click('#ccForm [data-cc="10000"]');
  out.way = [];
  for (const n of ['3', '1', '0', '2', '5', '6', '0', '4']) { await p.keyboard.type(n); await p.keyboard.press('Enter'); await p.waitForTimeout(60); out.way.push(await at()); }
  out.untouched = { sent: [...sent], red: await red() };
  await p.click('#ccForm button'); await p.waitForSelector('#ccAdvice h3, #ccAdvice .badge');
  out.sent = sent;
""" + END


@needs_browser
class TestTheKeysOfTheCount(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        r = self.c.post("/api/cash/open", json={"opening_cash": 10000}, headers={"X-Requested-With": "pharm"})
        self.assertEqual(r.status_code, 201, r.text)

    def test_the_drawer_is_counted_box_after_box_and_closed_by_its_button_only(self):
        people.add_user(self.db, self.ctx, username="asst", full_name="مساعد تجربة", password="Assist-Pass-2026", role_code="assistant")
        for who, pw in (("asst", "Assist-Pass-2026"), ("owner", OWNER_PW)):              # the cashier who counts blind, then the owner: the same keys
            with self.subTest(who):
                if not self.db.one("SELECT 1 FROM cash_shifts WHERE status='open'"):
                    self.c.post("/api/cash/open", json={"opening_cash": 10000}, headers={"X-Requested-With": "pharm"})
                out = run_node(self, CLOSE, who, pw)
                self.assertNotIn("error", out)
                self.assertEqual(out["untouched"], {"asked": [], "sent": [], "red": "", "open": 1})
                self.assertEqual((out["second"], out["third"], out["back"]), ("10000", "5000", "5000"))
                self.assertEqual(out["numbers"], ["5", "3", "6", "2", "", "", "", "", ""])
                self.assertEqual(out["total"], "1,640.00")
                self.assertEqual(out["way"][:7], ["2000", "1000", "500", "100", "50", "25", "note"])
                self.assertNotIn("BUTTON", out["way"])                                   # Enter leaned on never reaches the closing
                self.assertEqual(out["sent"], ["/cash/close"])
                s = self.db.one("SELECT status, counted_cash, close_note FROM cash_shifts ORDER BY rowid DESC LIMIT 1")
                self.assertEqual((s["status"], s["counted_cash"]), ("closed", 164000))

    def test_the_count_of_the_change_too(self):
        out = run_node(self, CHANGE, "owner", OWNER_PW)
        self.assertNotIn("error", out)
        self.assertEqual(out["way"], ["5000", "2000", "1000", "500", "100", "50", "25", "note"])
        self.assertEqual(out["untouched"], {"sent": [], "red": ""})                      # nothing in red for a box he has not come to yet
        self.assertEqual(out["sent"], ["/cash/change-count"])
        self.assertEqual(self.db.one("SELECT total FROM change_counts")["total"], 30000 + 5000 + 2000 + 2500 + 600 + 100)

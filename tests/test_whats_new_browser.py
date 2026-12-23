"""The owner, 23/12/2026: «لما ينزل ابديت كان بيظهر لي في خانه المزيد ان في تحديث، دلوقتي مبقاش يظهر».

The badge was asked once for each opening of the page. A window that stayed open never learned of a release, and when a
colleague signed in first with his PIN, the owner after him in the same window lost the badge and the link to the page
that installs the update. After an update, what it brought is shown once, never over somebody's work."""
import unittest

from app.core import people
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase
from tests.test_whats_new import Pc

PIN, HELPER_PIN = "7391", "8264"

START = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  p.on('dialog', (d) => d.accept());
  let waits = false, asked = 0;
  await p.route('**/api/system/device-alert', async (r) => {
    asked++;
    const a = await (await r.fetch()).json();
    if ('update' in a) a.update = waits;                       // the channel's answer; who is told stays the server's
    return r.fulfill({ json: a });
  });
  await p.addInitScript(() => { const get = Storage.prototype.getItem;           // no guided tour over the screens
    Storage.prototype.getItem = function (k) { return String(k).startsWith('tour:') ? '{"all":1}' : get.call(this, k); }; });
  // what the bar and the card do is decided by one answer each: wait for that answer, then for the page to have used it
  const after = async (path, act) => {
    const answer = p.waitForResponse((r) => r.url().endsWith(path) && r.request().method() === 'GET');
    await act(); await (await answer).finished(); await p.evaluate(() => new Promise((ok) => setTimeout(ok, 60)));
  };
  const BADGE = '/api/system/device-alert', CARD = '/api/system/whats-new';
  const byPin = (name, pin) => after(BADGE, async () => {
    await p.click(`#quick [data-u]:has-text("${name}")`); await p.fill('#pinForm [name=pin]', pin); await p.click('#pinForm button');
    await p.waitForSelector('#posQ');
  });
  const owner = async (answer = BADGE) => after(answer, async () => {
    await p.fill('#loginForm [name=username]', 'owner'); await p.fill('#loginForm [name=password]', pw);
    await p.click('#loginForm button'); await p.waitForFunction(() => location.hash === '#/home');
  });
  const out = async () => { await p.click('#logout'); await p.waitForSelector('#loginForm'); };
  const front = () => p.evaluate(() => { window.dispatchEvent(new Event('focus')); });
  const bar = () => p.evaluate(() => ({ badge: !document.querySelector('#updBadge').hidden,
    link: !document.querySelector('#navSystem').hidden, told: !document.querySelector('#updByPassword').hidden }));
  const res = {};
"""
END = r"""
  res.errors = errors;
  console.log(JSON.stringify(res));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheUpdateSpeaks(APICase):
    def setUp(self):
        super().setUp()
        for name, full, pin in (("kash", "موظف الشيفت", PIN), ("helper", "مساعد المالك", HELPER_PIN)):
            uid = people.add_user(self.db, self.ctx, username=name, full_name=full, password="Kash-Pass-2026",
                                  role_code="assistant")
            people.set_pin(self.db, self.ctx, uid, pin)
            if name == "helper":
                people.set_exception(self.db, self.ctx, uid, "settings.manage", "grant")

    def test_the_badge_belongs_to_the_person_and_an_open_window_learns_by_itself(self):
        r = run_node(self, START + r"""
          waits = true;
          await p.goto(base + '/'); await p.waitForSelector('#quick');
          await byPin('موظف الشيفت', '7391'); res.colleague = await bar(); await out();
          await owner(); res.owner = await bar(); await out();
          await byPin('مساعد المالك', '8264'); res.helper = await bar();
          await p.click('#navMore summary'); res.words = await p.innerText('#updByPassword'); await out();
          // the window stays open: nothing waits, then a release comes
          waits = false;
          await p.clock.install(); await p.reload(); await p.waitForSelector('#loginForm'); await owner();
          res.before = await bar();
          waits = true; asked = 0;
          await front(); await p.waitForTimeout(200); res.tooSoon = asked;                  // he only looked away
          await p.clock.fastForward(61000);
          await after(BADGE, front); res.front = await bar();
          waits = false; await after(BADGE, () => p.clock.fastForward(300000)); res.gone = await bar();
          waits = true; await after(BADGE, () => p.clock.fastForward(300000)); res.byItself = await bar();
        """ + END, OWNER_PW)
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["colleague"], {"badge": False, "link": False, "told": False})
        self.assertEqual(r["owner"], {"badge": True, "link": True, "told": False})       # lost both before
        self.assertEqual(r["helper"], {"badge": True, "link": False, "told": True})      # and gained nothing
        self.assertEqual(r["words"], "يوجد تحديث للبرنامج: سجّل الدخول بكلمة المرور لتثبيته")
        self.assertEqual(r["tooSoon"], 0)
        self.assertEqual([r[k]["badge"] for k in ("before", "front", "gone", "byItself")], [False, True, False, True])

    def test_the_card_comes_once_and_keeps_away_from_the_counter_and_the_list_stays(self):
        pc = Pc(self.tmp, self.tmp / "installer")
        old = [f"تغيير قديم {n}" for n in range(3)]
        pc.update("a", old)
        pc.update("b", old + [f"تغيير جديد <{n}>" for n in range(1, 9)])
        r = run_node(self, START + r"""
          const card = () => p.evaluate(() => { const c = document.querySelector('#whatsNew');
            return c.hidden ? null : { shown: [...c.querySelectorAll('li')].filter((x) => x.checkVisibility()).map((x) => x.innerText),
              rest: c.querySelector('summary')?.innerText, over: c.getBoundingClientRect().bottom <= document.querySelector('#app').getBoundingClientRect().top }; });
          waits = true;
          await p.goto(base + '/'); await p.waitForSelector('#loginForm');
          const go = async (hash, hidden) => {
            await p.evaluate((h) => { location.hash = h; }, hash);
            await p.waitForFunction((x) => document.querySelector('#whatsNew').hidden === x, hidden);
          };
          await owner(CARD); res.home = await card();
          for (const h of ['#/pos', '#/exchange', '#/purchases', '#/counts', '#/shift', '#/messages', '#/items']) { await go(h, true); await go('#/reports', false); }
          await go('#/system', false); await p.waitForSelector('#sysBox details');
          res.system = await p.evaluate(() => ({ first: document.querySelector('#app > section').id,
            list: [...document.querySelectorAll('#sysBox details')].map((d) => [d.open, d.querySelector('summary').innerText, d.querySelectorAll('li').length]) }));
          const saved = p.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(CARD));
          await p.click('#whatsNewOk'); await saved; res.closed = await card();
          await after(CARD, () => p.reload()); res.again = await card();
          await out(); await owner(CARD); res.nextDay = await card();
        """ + END, OWNER_PW)
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["home"]["shown"], [f"تغيير جديد <{n}>" for n in range(1, 5)])
        self.assertEqual((r["home"]["rest"], r["home"]["over"]), ("باقي التغييرات (4)", True))
        self.assertEqual(r["system"]["first"], "sysPanel")                    # the badge brought him to the update itself
        self.assertEqual([(o, n) for o, _, n in r["system"]["list"]], [(True, 8), (False, 4)])      # with the made-up list's own first line
        self.assertRegex(r["system"]["list"][0][1], r"^\d\d/\d\d/\d{4} ")
        self.assertEqual([r["closed"], r["again"], r["nextDay"]], [None, None, None])


if __name__ == "__main__":
    unittest.main()

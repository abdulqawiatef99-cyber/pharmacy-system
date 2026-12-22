"""Messages and tasks in a real browser, with the two people signed in side by side (owner 22/12/2026).

The owner writes a task from a 1366 px screen; the assistant, on a 390 px phone, sees «رسائل» in the bar from the sale screen,
opens it and finishes it; the owner's open screen then says read and done without being touched. A message that
was not sent stays written and is sent once, and nothing typed is ever run as page code.
"""
from app.core import people
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

PW = "Staff-Pass-2026"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, ownerPw, pw, shots] = process.argv.slice(1);
  const out = {}; globalThis.__out = out;
  const b = await chromium.launch();
  const open = async (user, pass, width, height) => {
    const p = await (await b.newContext({ viewport: { width, height } })).newPage();
    p.on('pageerror', (e) => { out.errors = [...(out.errors || []), e.message]; });
    await p.goto(base + '/');
    await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => {
      await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
      const { organization, user } = await (await fetch('/api/me')).json();
      localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
    }, [user, pass]);
    return p;
  };
  const wide = (p) => p.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const shot = (p, name) => (shots ? p.screenshot({ path: `${shots}/${name}.png` }) : null);
  const send = async (p, text) => { await p.fill('#stmForm [name=text]', text); await p.click('#stmForm [type=submit]'); };

  const o = await open('owner', ownerPw, 1366, 768);
  await o.goto(base + '/#/messages');
  await o.waitForSelector('.stm-person');
  out.bellBefore = await o.locator('#msgBell').isVisible();
  await o.click('.stm-person');
  await o.waitForSelector('#stmForm');
  out.dueHidden = !(await o.locator('#stmDue').isVisible());
  await o.check('#stmForm [name=task]');
  await o.fill('#stmForm [name=due]', '01/01/2020');
  await send(o, 'عدّ الفكة');
  await o.waitForSelector('#stmUnsent:not([hidden])');
  out.pastDayKept = await o.inputValue('#stmForm [name=text]');
  await o.fill('#stmForm [name=due]', '');
  await o.click('#stmForm [type=submit]');
  await o.waitForSelector('#stmList .sbk-msg.own');
  await o.waitForFunction(() => document.querySelector('#stmForm [name=text]').value === '');
  out.taskReset = await o.isChecked('#stmForm [name=task]');
  await send(o, '<img src=x onerror="window.__pwned=1">');
  await o.waitForFunction(() => document.querySelectorAll('#stmList .sbk-msg').length === 2);
  out.notSeen = await o.locator('#stmList [data-stm-seen]').first().innerText();
  out.wideOwner = await wide(o);
  await shot(o, 'owner-1366');

  const a = await open('asst', pw, 390, 844);
  await a.goto(base + '/#/pos');
  await a.waitForSelector('#msgBell:not([hidden])');
  out.bell = await a.locator('#msgBellN').innerText();
  await a.click('#msgBell');
  await a.waitForSelector('#stmTasks li');
  out.stillUnread = await a.locator('.stm-person .badge').innerText();
  out.wideList = await wide(a);
  await shot(a, 'phone-list');
  await a.click('.stm-person');
  await a.waitForSelector('#stmList .sbk-msg');
  await a.waitForSelector('#msgBell', { state: 'hidden' });
  out.oneThingOnThePhone = !(await a.locator('.stm-people').isVisible());
  out.receiverHasCancel = await a.locator('[data-stm-state=cancelled]').count();
  await a.click('#stmList [data-stm-state=done]');
  await a.waitForSelector('#stmList [data-stm-state=open]');
  await a.locator('#stmList [data-stm-reply]').first().click();
  let cut = true;
  await a.route('**/api/staff-messages', (r) => (cut && r.request().method() === 'POST' ? r.abort() : r.continue()));
  await send(a, 'حاضر، خلصت');
  await a.waitForSelector('#stmUnsent:not([hidden])', { timeout: 20000 });
  out.kept = await a.locator('#stmUnsent span').innerText();
  cut = false;
  await a.click('#stmForm [type=submit]');
  await a.waitForSelector('#stmList .sbk-quote');
  out.sentOnce = await a.evaluate(() => [...document.querySelectorAll('#stmList .sbk-text')].filter((n) => n.textContent === 'حاضر، خلصت').length);
  // saved, and the reading after it is cut; meanwhile the owner's message arrived first: neither «not sent» nor out of order
  await o.evaluate(async () => {
    const { people } = await (await fetch('/api/staff-messages/people')).json();
    await fetch('/api/staff-messages', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ to: people[0].id, text: 'قبلك' }) });
  });
  let cutReads = true;
  await a.route('**/api/staff-messages?*', (r) => (cutReads ? r.abort() : r.continue()));
  await send(a, 'بعدك');
  await a.waitForFunction(() => [...document.querySelectorAll('#stmList .sbk-text')].some((n) => n.textContent === 'بعدك'));
  out.falseAlarm = await a.locator('#stmUnsent').isVisible();
  cutReads = false;
  await a.waitForFunction(() => [...document.querySelectorAll('#stmList .sbk-text')].some((n) => n.textContent === 'قبلك'), null, { timeout: 25000 });
  out.order = await a.evaluate(() => [...document.querySelectorAll('#stmList .sbk-text')].map((n) => n.textContent).slice(-2));
  out.widePhone = await wide(a);
  await shot(a, 'phone-talk');

  await o.waitForFunction(() => document.querySelectorAll('#stmList .sbk-msg').length >= 3, null, { timeout: 25000 });
  out.seen = await o.locator('#stmList [data-stm-seen]').first().innerText();
  out.done = await o.locator('#stmList .sbk-msg').first().locator('.badge.b-ok').innerText();
  out.pwned = await o.evaluate(() => window.__pwned === 1) || await a.evaluate(() => window.__pwned === 1);
  await shot(o, 'owner-after');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e.message, JSON.stringify(globalThis.__out)); process.exit(1); });
"""


@needs_browser
class TestTwoPeopleTalk(APICase):
    def test_a_task_from_the_owner_to_the_assistants_phone_and_back(self):
        import os
        people.add_user(self.db, self.ctx, username="asst", full_name="منى", password=PW, role_code="assistant")
        out = run_node(self, SCRIPT, OWNER_PW, PW, os.environ.get("STM_SHOT_DIR", ""))
        self.assertNotIn("errors", out)
        self.assertFalse(out["bellBefore"])
        self.assertTrue(out["dueHidden"])                        # the day belongs to a task only
        self.assertEqual(out["pastDayKept"], "عدّ الفكة")          # refused by the server, and nothing typed is lost
        self.assertFalse(out["taskReset"])
        self.assertIn("لم تُقرأ", out["notSeen"])
        self.assertEqual((out["bell"], out["stillUnread"]), ("2", "2"))   # the list alone reads nothing
        self.assertTrue(out["oneThingOnThePhone"])
        self.assertEqual(out["receiverHasCancel"], 0)
        self.assertEqual((out["kept"], out["sentOnce"]), ("(1) «حاضر، خلصت»", 1))
        self.assertFalse(out["falseAlarm"])
        self.assertEqual(out["order"], ["قبلك", "بعدك"])
        self.assertIn("قُرئت", out["seen"])
        self.assertEqual(out["done"], "تمّت")
        self.assertFalse(out["pwned"])
        self.assertEqual((out["wideOwner"], out["wideList"], out["widePhone"]), (0, 0, 0))   # no sideways scroll

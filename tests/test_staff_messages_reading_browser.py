"""A staff message is read when it was in front of the reader, in a real browser at 1366 and 390 px (three notes of
Codex on 897, and one more: what is written while a message is on its way is not wiped by its answer).

The ten-second refresh is made one second here, by the page's own clock: nothing in the program is changed for it.
"""
from app.core import people
from app.staff import messages
from tests import test_shortage_book_reading_browser as book
from tests.helpers import needs_browser
from tests.test_api import APICase

PW = "Staff-Pass-2026"

OPEN = book.HEAD + r"""
  const count = () => p.locator('#stmList .sbk-msg').count();
  const talk = async () => { await p.goto(base + '/#/messages'); await p.reload(); await p.locator('.stm-person').first().click(); await p.waitForSelector('#stmForm'); };
  const waiting = () => p.evaluate(async () => (await (await fetch('/api/staff-messages/summary')).json()).unread);
  const upTo = (n) => p.waitForFunction((n) => document.querySelectorAll('#stmList .sbk-msg').length >= n, n, { timeout: 20000 });
  const first = () => p.evaluate(() => document.querySelector('#stmList .sbk-msg').scrollIntoView({ block: 'center' }));
  const lastSeen = () => p.evaluate(() => { const r = [...document.querySelectorAll('#stmList .sbk-msg')].pop().getBoundingClientRect(),
    f = document.querySelector('#stmForm').getBoundingClientRect(); return r.top >= 0 && r.top < f.top; });
"""

READING = OPEN + r"""
  await talk();
  await upTo(50);
  await p.waitForTimeout(500);
  out.opened = [await waiting(), await lastSeen()];               // it opens at its end, and the end is read
  await first();
  await p.waitForTimeout(1500);
  await behind('one');
  await upTo(51);
  await p.waitForTimeout(500);
  out.whileAbove = [await waiting(), await p.locator('#stmNew').isVisible()];
  await p.locator('#stmNew').click();
  await p.waitForTimeout(600);
  out.after = [await waiting(), await p.locator('#stmNew').isVisible()];
  await behind('two');
  await upTo(52);
  await p.waitForTimeout(600);
  out.atTheEnd = [await waiting(), await lastSeen()];
  // the answer of a refresh that arrives after he has gone to another screen reads nothing
  await first();
  await p.route('**/api/staff-messages?with=*', async (r) => { const a = await r.fetch(); await new Promise((d) => setTimeout(d, 900)); await r.fulfill({ response: a }).catch(() => {}); });
  await behind('three');
  await p.waitForTimeout(1200);
  await p.evaluate(() => { location.hash = '#/items'; });
  await p.waitForTimeout(2500);
  out.left = await waiting();
""" + book.TAIL

LONG = OPEN + r"""
  const top = () => p.evaluate(() => [Math.round(document.querySelector('#stmList').scrollTop), Math.round(scrollY)]);
  await talk();
  await upTo(5);
  // up to the first line of a message longer than the screen: its end is below
  await p.evaluate(() => { const list = document.querySelector('#stmList'), last = list.lastElementChild;
    list.scrollTop = Math.max(0, last.offsetTop - list.offsetTop); last.scrollIntoView({ block: 'start' }); });
  await p.waitForTimeout(400);
  const at = await top();
  await behind('one');
  await upTo(6);
  await p.waitForTimeout(700);
  out.moved = JSON.stringify(at) !== JSON.stringify(await top());
  out.waiting = [await waiting(), await p.locator('#stmNew').isVisible()];
""" + book.TAIL

WRITING = OPEN + r"""
  await talk();
  await p.route('**/api/staff-messages', async (r) => { if (r.request().method() !== 'POST') return r.continue();
    await new Promise((d) => setTimeout(d, 1500)); await r.continue(); });
  await p.fill('#stmForm [name=text]', 'الأولى');
  await p.click('#stmForm [type=submit]');
  await p.fill('#stmForm [name=text]', 'التانية لسه بتتكتب');
  await upTo(1);
  await p.waitForTimeout(500);
  out.kept = await p.inputValue('#stmForm [name=text]');
  await p.click('#stmForm [type=submit]');
  await upTo(2);
  await p.waitForFunction(() => document.querySelector('#stmForm [name=text]').value === '');
  out.sent = await p.locator('#stmList .sbk-text').allInnerTexts();
""" + book.TAIL


@needs_browser
class TestReadingAMessage(APICase):
    run_steps = book.TestReadingTheBook.run_steps

    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="mona", full_name="Mona", password=PW, role_code="assistant")
        self.mona = self.login("mona", PW)
        self.flags = self.tmp / "flags"
        self.flags.mkdir()

    def write(self, n):
        messages.post(self.db, self.mona, self.ctx.user_id, f"رسالة {n}")

    def reading(self, width):
        for n in range(50):
            self.write(n)
        out = self.run_steps(READING, width, one=lambda: self.write(50), two=lambda: self.write(51), three=lambda: self.write(52))
        self.assertEqual(out["opened"], [0, True], out)
        self.assertEqual(out["whileAbove"], [1, True], "read before he saw it")
        self.assertEqual(out["after"], [0, False], out)
        self.assertEqual(out["atTheEnd"], [0, True], out)
        self.assertEqual(out["left"], 1, "read after he had left the conversation")

    def test_on_the_counter(self):
        self.reading(1366)

    def test_on_a_phone(self):
        self.reading(390)

    def test_a_long_last_message_is_not_taken_from_him_by_the_next_one(self):
        """Codex on 915: its first line in sight is not the end of the conversation."""
        for width in (390, 1366):
            with self.subTest(width=width):
                self.tearDown()
                self.setUp()
                for n in range(4):
                    self.write(n)
                messages.post(self.db, self.mona, self.ctx.user_id, "\n".join(f"سطر {n}" for n in range(60)))
                out = self.run_steps(LONG, width, one=lambda: self.write(9))
                self.assertFalse(out["moved"], "the screen moved while he was reading")
                self.assertEqual(out["waiting"], [1, True], out)

    def test_what_he_writes_while_a_message_is_on_its_way_stays(self):
        out = self.run_steps(WRITING, 1366)
        self.assertEqual(out["kept"], "التانية لسه بتتكتب")
        self.assertEqual(out["sent"], ["الأولى", "التانية لسه بتتكتب"])

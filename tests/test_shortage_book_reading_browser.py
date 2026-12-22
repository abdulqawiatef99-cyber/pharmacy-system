"""The shortage-book conversation while a person reads it, in a real browser (notes of Codex on 878 and of lane L2):
a message that arrives while he is up in the older ones stays unread until he reaches it, on the counter and on a
phone; a mark put on an old message reaches the person who has it on the screen, with more than 100 drawn; a book
that opened empty and got more than one page has a way to the first of them; and the window over the sale closes when
its link opens the full screen.

The ten-second refresh is made one second here, by the page's own clock: nothing in the program is changed for it.
"""
import time

from app.core import people
from app.procurement import shortage_book as book
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

PW = "Staff-Pass-2026"

HEAD = r"""
const fs = require('fs');
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, flags, width] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.addInitScript(() => {
    const real = window.setInterval;
    window.setInterval = (f, ms, ...a) => real(f, ms === 10000 ? 1000 : ms, ...a);
  });
  await p.setViewportSize({ width: +width, height: 800 });
  const out = {};
  const behind = async (step) => {                 // something happens on another device, then this one goes on
    fs.writeFileSync(`${flags}/${step}`, '1');
    for (let i = 0; i < 400 && !fs.existsSync(`${flags}/${step}-done`); i++) await p.waitForTimeout(50);
  };
  const shown = () => p.locator('.sbk-msg').count();
  const until = (n) => p.waitForFunction((n) => document.querySelectorAll('.sbk-msg').length >= n, n, { timeout: 20000 });
  const unread = () => p.evaluate(async () => (await (await fetch('/api/shortage-book/settings')).json()).unread);
  const open = async () => { await p.goto(base + '/#/shortage-book'); await p.reload(); await p.waitForSelector('[data-sbk-text]'); };
"""

TAIL = r"""
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

READING = HEAD + r"""
  await open();
  await until(50);
  await p.locator('[data-sbk-older]').click(); await until(100);
  await p.locator('[data-sbk-older]').click(); await until(121);
  // up at the very first message: a new one arrives, and a colleague converts the first one
  await p.evaluate(() => document.querySelector('.sbk-msg').scrollIntoView({ block: 'center' }));
  await p.waitForTimeout(1500);
  out.unreadBefore = await unread();
  await behind('first');
  await until(122);
  await p.waitForTimeout(400);
  out.unreadWhileAbove = await unread();
  out.badge = await p.evaluate(() => { const b = document.querySelector('#sbkBadge'); return b ? [b.hidden, b.textContent] : null; });
  out.button = await p.locator('[data-sbk-new]').isVisible();
  out.marked = await p.waitForSelector('.sbk-msg:first-child .sbk-conv-row', { timeout: 8000 }).then(() => true, () => false);
  await p.locator('[data-sbk-new]').click();
  await p.waitForTimeout(600);
  out.unreadAfterReading = await unread();
  out.buttonAfter = await p.locator('[data-sbk-new]').isVisible();
  // at the end of the conversation the next one is followed and read at once
  await behind('second');
  await until(123);
  await p.waitForTimeout(600);
  out.unreadAtTheEnd = await unread();
  out.lastInView = await p.evaluate(() => { const r = [...document.querySelectorAll('.sbk-msg')].pop().getBoundingClientRect();
    return r.top >= 0 && r.top < innerHeight; });
  // his own message from up in the older ones: it is shown to him, and it is never «new» to him
  await p.evaluate(() => document.querySelector('.sbk-msg').scrollIntoView({ block: 'center' }));
  await p.locator('[data-sbk-text]').fill('ردي');
  await p.locator('[data-sbk-send]').click();
  await until(124);
  await p.waitForTimeout(1600);
  out.own = await p.evaluate(() => { const r = [...document.querySelectorAll('.sbk-msg')].pop().getBoundingClientRect();
    return { inView: r.top >= 0 && r.top < innerHeight, button: !document.querySelector('[data-sbk-new]').hidden }; });
""" + TAIL

EMPTY = HEAD + r"""
  await open();
  out.before = [await shown(), await p.locator('[data-sbk-older]').isVisible()];
  await behind('first');
  await until(50);
  out.after = [await shown(), await p.locator('[data-sbk-older]').isVisible()];
  await p.locator('[data-sbk-older]').click();
  await until(60);
  out.first = await p.locator('.sbk-msg .sbk-text').first().innerText();
""" + TAIL

LINK = HEAD + r"""
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForSelector('#posBook', { state: 'attached' });
  await p.locator('#posBook').click();
  await p.locator('dialog[data-sbk-dlg] a[href="#/shortage-book"]').click();
  await p.waitForSelector('#sbk');
  out.windows = await p.locator('dialog[open]').count();
  out.at = await p.evaluate(() => location.hash);
""" + TAIL


@needs_browser
class TestReadingTheBook(APICase):
    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="mona", full_name="Mona", password=PW, role_code="assistant")
        self.mona = self.login("mona", PW)
        self.flags = self.tmp / "flags"
        self.flags.mkdir()

    def write(self, count, start=1):
        return [book.post(self.db, self.s.upload_dir, self.mona, f"رسالة {n}", [])["id"]
                for n in range(start, start + count)]

    def run_steps(self, script, width, **steps):
        def behind():
            for name, act in steps.items():
                for _ in range(1200):
                    if (self.flags / name).exists():
                        act()
                        (self.flags / f"{name}-done").write_text("1")
                        break
                    time.sleep(0.05)
        return run_node(self, script, "owner", OWNER_PW, str(self.flags), str(width), behind=behind if steps else None)

    def reading(self, width):
        book.set_chat_enabled(self.db, self.ctx, True)
        ids = self.write(121)

        def first():
            self.write(1, 122)
            book.convert(self.db, self.ctx, ids[0], self.pan)

        out = self.run_steps(READING, width, first=first, second=lambda: self.write(1, 123))
        self.assertEqual(out["unreadBefore"], 0, out)
        self.assertEqual(out["unreadWhileAbove"], 1, "read before he saw it")
        self.assertTrue(out["button"], out)
        self.assertTrue(out["marked"], "the mark on the first of 122 messages never reached the screen")
        self.assertEqual((out["unreadAfterReading"], out["buttonAfter"]), (0, False), out)
        self.assertEqual((out["unreadAtTheEnd"], out["lastInView"]), (0, True), out)
        self.assertEqual(out["own"], {"inView": True, "button": False})

    def test_a_new_message_waits_for_the_reader_on_the_counter(self):
        self.reading(1366)

    def test_a_new_message_waits_for_the_reader_on_a_phone(self):
        self.reading(390)

    def test_a_book_that_opened_empty_can_reach_its_first_message(self):
        book.set_chat_enabled(self.db, self.ctx, True)
        out = self.run_steps(EMPTY, 1366, first=lambda: self.write(60))
        self.assertEqual(out["before"], [0, False])
        self.assertEqual(out["after"], [50, True])
        self.assertEqual(out["first"], "رسالة 1")

    def test_the_link_to_the_full_screen_closes_the_window_over_the_sale(self):
        Sales(self.db).create(self.ctx)
        self.write(1)
        out = self.run_steps(LINK, 1366)
        self.assertEqual((out["windows"], out["at"]), (0, "#/shortage-book"))

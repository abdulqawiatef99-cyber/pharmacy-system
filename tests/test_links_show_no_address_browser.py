"""The owner, 23/12/2026: «لما ايدي بتيجي على حتت معينة في الشاشة بيظهر لي تحت على الشمال رقم 127.0.1 هاشتاج».

The browser writes the address of the link under the pointer in the corner of the window. The program's own links are
without an address only while they are rested on; every way of using a link still finds it, and it looks the same."""
import unittest

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

# the middle button scrolls the page on Windows when it goes down on no link: on here too, so that it is seen
WINDOWS = LOGIN.replace("chromium.launch()", "chromium.launch({ args: ['--enable-blink-features=MiddleClickAutoscroll'] })")
JS = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + WINDOWS + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.addInitScript(() => { const get = Storage.prototype.getItem;           // no guided tour over the screens
    Storage.prototype.getItem = function (k) { return String(k).startsWith('tour:') ? '{"all":1}' : get.call(this, k); };
    window.SAW = []; for (const t of ['pointerover', 'mousedown', 'mouseup', 'click', 'auxclick', 'blur', 'focus']) addEventListener(t, (e) => { const a = e.target.closest?.('a');
      SAW.push([Math.round(performance.now()), t, e.button ?? '', !!e.ctrlKey, a?.dataset.nav || e.target.id || e.target.tagName || 'window', a?.getAttribute('href') ?? '', e.defaultPrevented].join(' ')); }); });
  const home = async () => { await p.goto('about:blank'); await p.goto(base + '/#/home'); await p.waitForSelector('#app a.tile'); };
  await home();
  const res = {};
  // the bar, a tile, a button that is a link, a plain link in a sentence: a handle, never a selector with an address in it
  const links = await p.evaluateHandle(() => { const at = (x) => document.querySelector(x);
    return { bar: at('#topbar a[data-nav="sales"]'), tile: at('#app a.tile'), button: at('#app a.btn'), plain: at('#app li a[href], #app p a[href]') }; });
  const look = (h) => h.evaluate((a) => { const c = getComputedStyle(a), r = a.getBoundingClientRect();
    return [c.color, c.textDecorationLine, c.cursor, c.display, c.fontWeight, r.width, r.height].join(' '); });
  const marks = (h) => h.evaluate((a) => [...a.attributes].map((x) => `${x.name}=${x.value}`).sort().join(' '));
  for (const name of ['bar', 'tile', 'button', 'plain']) {
    const h = await links.getProperty(name);
    await h.scrollIntoViewIfNeeded(); await p.mouse.move(3, 500);
    const was = await marks(h), looks = await look(h);
    const r = await h.boundingBox();
    await p.mouse.move(r.x + r.width / 2, r.y + r.height / 2, { steps: 3 });
    const rested = { address: await h.evaluate((a) => a.getAttribute('href')), role: await h.evaluate((a) => a.getAttribute('role')),
      same: (await look(h)) === looks || [looks, await look(h)] };
    await p.mouse.move(3, 500);
    res[name] = { ...rested, back: (await marks(h)) === was };
  }
  const over = async (name) => { const r = await (await links.getProperty(name)).boundingBox(); await p.mouse.move(r.x + 9, r.y + 9, { steps: 2 }); };
  const hash = () => p.evaluate(() => location.hash);
  // twice on GitHub's machine (24 and 26/12/2026) a press with Ctrl opened nothing, and nothing said why: it says now what it met
  const missed = async (e) => { throw new Error(`${e.message.split('\n')[0]} | pages: ${p.context().pages().map((x) => x.url()).join(' ')} | link: ${JSON.stringify(await (await links.getProperty('bar')).boundingBox())} | ${await p.evaluate(() => SAW.slice(-14).join('; '))}`); };
  const opened = async (press) => { const n = p.context().waitForEvent('page', { timeout: 8000 }); await press(); const q = await n.catch(missed); const u = q.url() === 'about:blank' ? await q.waitForURL(/#/).then(() => q.url()) : q.url(); await q.close(); return new URL(u).hash; };
  await over('bar');
  await p.evaluate(() => { document.querySelector('#app').insertAdjacentHTML('beforeend', '<div style="height:3000px"></div>'); });
  res.middle = await opened(() => p.mouse.down({ button: 'middle' }).then(() => p.mouse.up({ button: 'middle' })));
  await p.mouse.move(600, 740, { steps: 4 }); await p.waitForTimeout(400); res.scrolled = await p.evaluate(() => scrollY); await over('bar');
  res.ctrl = await opened(async () => { await p.keyboard.down('Control'); await p.mouse.down(); await p.mouse.up(); await p.keyboard.up('Control'); });
  res.stayed = await hash();
  res.menu = await p.evaluate(() => new Promise((ok) => { addEventListener('contextmenu', (e) => { e.preventDefault(); ok(e.target.closest('a').getAttribute('href')); }, { once: true });
    document.querySelector('#topbar a[data-nav="sales"]').dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, button: 2 })); }));
  // the pointer rests on one link while Tab stands on it: still there for Tab, still a link, and Enter opens it
  await p.evaluate(() => document.querySelector('#topbar a[data-nav="pos"]').focus());
  await p.keyboard.press('Tab');
  res.tab = await p.evaluate(() => { const a = document.activeElement; return [a.dataset.nav, a.getAttribute('href'), a.getAttribute('role')]; });
  await p.keyboard.press('Enter'); await p.waitForFunction(() => location.hash === '#/sales'); res.enter = await hash();
  // pressed by a screen reader (a click with no pointer behind it), with the pointer resting on it
  await home();
  const r = await p.locator('#topbar a[data-nav="sales"]').boundingBox(); await p.mouse.move(r.x + 9, r.y + 9, { steps: 2 });
  res.reader = await p.getByRole('link', { name: 'فواتير البيع' }).first().evaluate((a) => { const had = a.getAttribute('href'); a.click(); return had; });
  await p.waitForFunction(() => location.hash === '#/sales');
  // an ordinary press, and the pointer still there after it
  await home(); await p.mouse.move(3, 500); await p.mouse.move(r.x + 9, r.y + 9, { steps: 2 }); await p.mouse.down(); await p.mouse.up();
  await p.waitForFunction(() => location.hash === '#/sales'); await p.waitForTimeout(50);
  res.afterPress = await p.locator('#topbar a[data-nav="sales"]').getAttribute('href');
  // a result of the search box under the pointer, chosen with Enter; and a link to another site keeps its address
  await p.mouse.move(3, 500); await p.fill('#gsQ', 'الجرد'); await p.waitForSelector('#gsBox a');
  const g = await p.locator('#gsBox a').first().boundingBox(); await p.mouse.move(g.x + 20, g.y + 8, { steps: 2 });
  await p.keyboard.press('ArrowDown'); await p.keyboard.press('Enter');
  await p.waitForFunction(() => location.hash === '#/counts'); res.search = await hash();
  res.other = await p.evaluate(() => { const a = document.createElement('a'); a.href = 'https://example.org/x'; a.textContent = 'x'; document.querySelector('#app').prepend(a);
    a.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, pointerType: 'mouse' })); return a.getAttribute('href'); });
  console.log(JSON.stringify(res));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestLinksShowNoAddress(APICase):
    def test_no_address_while_rested_on_and_every_use_still_finds_it(self):
        r = run_node(self, JS, "owner", OWNER_PW)
        for name in ("bar", "tile", "button", "plain"):
            with self.subTest(name):
                self.assertEqual(r[name], {"address": None, "role": "link", "same": True, "back": True})
        self.assertEqual((r["middle"], r["ctrl"], r["stayed"], r["scrolled"]), ("#/sales", "#/sales", "#/home", 0))
        self.assertEqual(r["menu"], "#/sales")
        self.assertEqual((r["tab"], r["enter"]), (["sales", None, "link"], "#/sales"))
        self.assertIsNone(r["reader"])                 # it had no address, and the press opened the screen all the same
        self.assertIsNone(r["afterPress"])
        self.assertEqual((r["search"], r["other"]), ("#/counts", "https://example.org/x"))


if __name__ == "__main__":
    unittest.main()

"""On a phone (review of the screens, 22/12/2026): every button of every screen here is a finger's size, a dispensing note
can be read and typed in, and a wrong item is a few lines, not one word to a line. Synthetic data only."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const m = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${m.organization.id}:${m.user.id}`, JSON.stringify({ all: 1 })); });
  await p.route('**/api/reports/item-health?*', (r) => r.fulfill({ json: { total: 2, items_checked: 9, matching: 2, counts: { pack_vs_name: 2 },
    rows: ['a', 'b'].map((id) => ({ item_id: id, name: 'SYNTHETIC LONG NAME 25MG 30 TAB', code: '123456', key: 'pack_vs_name', status: 'warn', suggest: ['30'],
      text: 'العبوة المسجّلة 20 والاسم مكتوب فيه 30، راجع العلبة قبل ما تصحّح، وبعدها شوف الرصيد' })) } }));
  const open = async (s) => { await p.goto(base + '/#/' + s); await p.reload(); await p.waitForSelector('#app h1');
    await p.waitForLoadState('networkidle'); await p.waitForTimeout(200); };
  const out = { small: [], seen: 0, wider: [] };
  await p.setViewportSize({ width: 390, height: 844 });
  for (const s of ['home', 'purchases', 'categories', 'sales', 'reports', 'customers', 'suppliers', 'shortages', 'procurement', 'staff', 'users',
                   'system', 'money', 'expenses', 'shift', 'items', 'dispensing-notes', 'item-health']) {
    await open(s);
    const m = await p.evaluate(() => { const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
      const all = [...document.querySelectorAll('#app :is(button, .btn, summary)')].filter(shown);
      return { n: all.length, small: all.filter((e) => e.getBoundingClientRect().height < 39.5).map((e) => e.innerText.trim().slice(0, 30)),
        wider: document.documentElement.scrollWidth - document.documentElement.clientWidth }; });
    out.seen += m.n; if (m.small.length) out.small.push([s, m.small]); if (m.wider > 0) out.wider.push([s, m.wider]);
  }
  out.wrong = await p.evaluate(() => { const tr = document.querySelector('#ihOut tbody tr'), fix = tr.querySelector('[data-fix]').getBoundingClientRect();
    return { text: tr.children[2].getBoundingClientRect().width, fixIn: fix.left >= 0 && fix.right <= innerWidth }; });
  await open('dispensing-notes');
  out.box = await p.evaluate(() => document.querySelector('[data-rules]').getBoundingClientRect().width);
  await p.locator('[data-rules]').first().fill('سطر من الهاتف');
  await Promise.all([p.waitForResponse((r) => r.url().includes('/api/settings') && r.request().method() !== 'GET'), p.locator('[data-save]').first().click()]);
  await open('dispensing-notes'); out.kept = await p.locator('[data-rules]').first().inputValue();
  // and on the counter's screen it is as it was: the same width with the phone's class and without it
  await p.setViewportSize({ width: 1366, height: 768 }); await open('dispensing-notes');
  out.counter = await p.evaluate(() => { const w = () => document.querySelector('[data-rules]').getBoundingClientRect().width, was = w();
    document.querySelector('.phone-rows').classList.remove('phone-rows'); return [was, w()]; });
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestAFingerOnEveryButton(APICase):
    def test_every_button_is_a_fingers_size_and_the_two_tables_are_read(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertGreater(out["seen"], 150, "the screens did not open")
        self.assertEqual(out["small"], [], "a button is shorter than a finger")
        self.assertEqual(out["wider"], [], "a screen is wider than the phone")
        self.assertGreaterEqual(out["box"], 280, "a dispensing note is typed in a slit")
        self.assertEqual(out["kept"], "سطر من الهاتف")
        self.assertGreaterEqual(out["wrong"]["text"], 280, "what is wrong in an item is one word to a line")
        self.assertTrue(out["wrong"]["fixIn"], out["wrong"])
        self.assertEqual(out["counter"][0], out["counter"][1], "the counter's screen changed with the phone's")

"""Finding a screen (request 27: «يبقى سهل: تنقل وتصفح وبحث», and his tester's day of 23/12/2026). The bar's search is asked in the words a pharmacy uses
for a screen, not in the screen's own name; «المزيد» stands in groups and is seen whole on the pharmacy's screen. Invented data only."""
import json
import re
import unittest
from pathlib import Path

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_today
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
PW = "Staff-Pass-2026"
# what is typed → the screen that must stand among the answers; the first of them unless it says otherwise
WORDS = {
    "تحديث": "#/system", "النسخة الاحتياطية": "#/system", "طابعة": "#/system", "الاعدادات": "#/system", "باسورد": "#/me", "الدرج": "#/shift", "الخزنة": "#/shift",
    "اقفل الشيفت": "#/shift", "مديونية": "#/customers", "مبيعات": "#/sales", "فاتورة شراء": "#/purchases", "مرتبات": "#/staff", "مهمة": "#/messages",
    "صلاحية": "#/reports/expiry", "أسعار اتغيرت": "#/owner-reports/prices", "خصومات": "#/owner-reports/discounts", "راكد": "#/deadstock", "أقسام": "#/categories",
    "أوردر": "#/procurement", "باركود": "#/items", "كسبت كام": "#/profit", "المصروفات": "#/expenses", "hglwv,thj": "#/expenses",
}
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, pw, staff, words] = process.argv.slice(1), H = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, out = {};
  const b = await chromium.launch();
  const open = async (username, password, w, h, lang = 'ar') => {
    const c = await b.newContext({ viewport: { width: w, height: h }, hasTouch: w < 700, isMobile: w < 700 }), p = await c.newPage();
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([username, password, lang, H]) => {
      await fetch('/api/auth/login', { method: 'POST', headers: H, body: JSON.stringify({ username, password }) });
      await fetch('/api/me/prefs', { method: 'PUT', headers: H, body: JSON.stringify({ lang }) });
      const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
    }, [username, password, lang, H]);
    await p.goto(base + '/#/home'); await p.reload(); await p.waitForSelector('#navMore .menu-g a', { state: 'attached' });
    return p;
  };
  const say = async (p, word) => {                       // the answers of the group of screens, when the server has answered too
    const done = p.waitForResponse((r) => r.url().includes('/api/search?q=') && r.status() === 200);
    await p.fill('#gsQ', ''); await p.fill('#gsQ', word); await done;
    await p.waitForFunction(() => { const x = document.querySelector('#gsBox'); return !x.hidden && !/بدوّر/.test(x.innerText); });
    return p.$$eval('#gsBox [data-g=screens] a', (a) => a.map((x) => [x.getAttribute('href'), x.innerText.replace(/\s+/g, ' ').trim()]));
  };
  const menu = (p) => p.evaluate(() => {
    const m = document.querySelector('#navMore .menu'), r = m.getBoundingClientRect(), seen = (x) => x.offsetHeight > 0;
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, vw: innerWidth, vh: innerHeight, whole: m.scrollHeight <= m.clientHeight + 1, wide: m.scrollWidth <= m.clientWidth + 1,
      groups: [...m.querySelectorAll('.menu-g')].filter(seen).map((g) => [g.querySelector('h2').textContent, [...g.querySelectorAll('a')].filter(seen).map((a) => a.dataset.nav)]),
      loose: [...m.querySelectorAll('a[data-nav]')].filter((a) => !a.closest('.menu-g')).length, low: Math.min(...[...m.querySelectorAll('a')].filter(seen).map((a) => a.getBoundingClientRect().height)) };
  });
  const ui = (p, body) => p.evaluate(([body, H]) => fetch('/api/settings/ui', { method: 'PUT', headers: H, body: JSON.stringify(body) }).then((r) => r.status), [body, H]);

  let p = await open('owner', pw, 1366, 768);
  out.words = {};
  for (const w of JSON.parse(words)) out.words[w] = await say(p, w);
  out.short = await say(p, 'فلا');
  p.on('pageerror', (e) => (out.errors ||= []).push(e.message));
  await say(p, '٠١٠٠٠٠٠٠٠٠١'); out.number = await p.$$eval('#gsBox [data-g=customers] a', (a) => a.length);      // a phone number in Arabic digits: the same on both layouts
  await say(p, 'صلاحية'); await p.keyboard.press('Enter');
  await p.waitForSelector('#rExpBox h2');
  await p.waitForSelector('#rSalesBox .totals'); await p.waitForSelector('#lossBox .totals');              // the reports above it have come too, and it is still in sight
  await p.waitForTimeout(200);
  out.expiry = await p.evaluate(() => { const h = document.querySelector('#rExpBox h2').getBoundingClientRect(); return [location.hash, h.top > 0 && h.bottom < innerHeight, h.top, h.bottom, scrollY]; });
  out.late = await p.evaluate(async () => {                       // and a part above it that comes later still
    const x = document.createElement('div'); x.style.height = '900px'; document.querySelector('#rSales').prepend(x);
    await new Promise((r) => setTimeout(r, 300));
    const h = document.querySelector('#rExpBox h2').getBoundingClientRect(); return h.top > 0 && h.bottom < innerHeight;
  });
  // a report opened by its address: the discounts of this month, and the prices of today (the line of the first screen)
  out.period = {};
  for (const [k, word] of [['discounts', 'خصومات'], ['prices', 'أسعار اتغيرت']]) {
    const asked = p.waitForRequest((r) => new RegExp(`/api/reports/owner/${k}\\?`).test(r.url())); await say(p, word); await p.keyboard.press('Enter');
    const u = new URL((await asked).url()); await p.waitForSelector(`[data-or="${k}"].on`);
    out.period[k] = [u.searchParams.get('from'), u.searchParams.get('to'), await p.evaluate(() => document.querySelector('#orRange [data-rp].on').dataset.rp)];
  }
  await p.click('#navMore > summary'); await p.waitForSelector('#navMore[open] .menu');
  out.owner = await menu(p);
  await p.mouse.move(out.owner.left + 40, out.owner.top + 60); await p.evaluate(() => { document.body.style.minHeight = '3000px'; window.scrollTo(0, 0); });
  await p.mouse.wheel(0, 400); await p.waitForTimeout(250);
  out.wheel = await p.evaluate(() => scrollY);
  out.eight = await ui(p, { nav_main: ['pos', 'sales', 'purchases', 'items', 'counts', 'customers', 'shift', 'shortages'] });
  await p.reload(); await p.waitForSelector('#navMore .menu-g a', { state: 'attached' });
  await p.click('#navMore > summary'); await p.waitForFunction(() => document.querySelector('#navMore .menu').getBoundingClientRect().left >= 0);
  out.full = await menu(p);
  await ui(p, { nav_main: ['pos', 'sales', 'purchases', 'items', 'counts'], topbar: 'bottom' });
  await p.context().close();

  p = await open('owner', pw, 390, 844);                 // the bar at the foot of a phone
  await p.tap('#navMore > summary'); await p.waitForTimeout(200);
  out.foot = await menu(p);
  await ui(p, { topbar: 'top' });
  await p.context().close();

  p = await open('mai', staff, 1366, 768);               // an assistant: only what is his
  out.staff = { profit: await say(p, 'كسبت كام'), pay: await say(p, 'مرتبات'), prices: await say(p, 'أسعار اتغيرت'), items: await say(p, 'باركود') };
  await p.click('#navMore > summary'); await p.waitForSelector('#navMore[open] .menu');
  out.his = await menu(p);
  await p.context().close();

  p = await open('owner', pw, 1366, 768, 'en');
  await p.waitForFunction(() => document.documentElement.lang === 'en' && document.querySelector('#navG0').textContent === 'Sales');
  out.english = await say(p, 'تحديث');
  await p.click('#navMore > summary'); await p.waitForSelector('#navMore[open] .menu');
  out.en = (await menu(p)).groups.map(([name]) => name);
  await b.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TestTheTable(unittest.TestCase):
    """The words and the groups name screens that are there."""

    def table(self, name):
        block = JS[JS.index(f"const {name} = "):]
        return block[: block.index("\n};" if name == "SCREEN_WORDS" else "\nfunction navGroups")]

    def test_every_word_leads_to_a_screen_that_is_there(self):
        screens = set(re.findall(r'(?:^|[{,]\s*)"?([a-zA-Z-]+)"?: \["', JS[JS.index("const SCREENS = {"):JS.index("const canScreen = ")]))
        places = set(re.findall(r'\["([a-zA-Z]+)"', JS[JS.index("const SCREEN_PLACES = "):JS.index("OWNER_REPORTS.find((x) => x.key === key)")]))
        rows = re.findall(r'"?([a-zA-Z-]+)"?: \[([^\]]*)\]', self.table("SCREEN_WORDS"))
        self.assertGreater(len(rows), 40)
        for key, words in rows:
            self.assertIn(key, screens | places, key)
            said = re.findall(r'"([^"]+)"', words)
            self.assertEqual(len(said), len(set(said)), key)
            self.assertTrue(said, key)
        self.assertEqual(len(rows), len({k for k, _ in rows}))

        for key in re.findall(r"(\w+): \[", re.search(r"const SCREEN_OLD = \{(.*)\};", JS).group(1)):
            self.assertIn(key, screens, key)

    def test_a_group_names_links_of_the_bar(self):
        html = (ROOT / "app/web/index.html").read_text(encoding="utf-8")
        links = set(re.findall(r'data-nav="([a-z-]+)"', html)) | {"hikma-claim"}
        named = re.findall(r'"([a-z-]+)"', self.table("NAV_GROUPS"))
        self.assertEqual(len(named), len(set(named)))                  # a screen stands in one group
        self.assertLessEqual(set(named), links)


@needs_browser
class TestFindingTheWay(APICase):
    def setUp(self):
        super().setUp()
        cat.create_item(self.db, self.ctx, {"name_en": "Zan Flash 500mg tab", "name_ar": "فلازان", "public_price": 1000})
        people.add_user(self.db, self.ctx, username="mai", full_name="مي", password=PW, role_code="assistant")
        Sales(self.db).create_customer(self.ctx, name="عميل تجربة", phone="01000000001")

    def test_his_words_open_the_screen_and_the_menu_is_seen_whole(self):
        out = run_node(self, SCRIPT, OWNER_PW, PW, json.dumps(list(WORDS)))
        for word, where in WORDS.items():
            self.assertTrue(out["words"][word], word)
            self.assertEqual(out["words"][word][0][0], where, (word, out["words"][word]))
        self.assertEqual(out["words"]["تحديث"][0][1], "البرنامج والنسخ الاحتياطي تحديث البرنامج")      # his word stands beside the name
        self.assertEqual(out["words"]["الدرج"], [["#/shift", "الشيفت والخزينة"]])      # an old name leads there and is not shown
        self.assertEqual((out["number"], out.get("errors")), (1, None))        # Codex on 978: it asked itself again without end, and no customer was looked for
        self.assertEqual(out["short"], [])                              # three letters of a longer word are a medicine, not the flash disk
        self.assertEqual(out["expiry"][:2], ["#/reports/expiry", True], out["expiry"])     # the list itself, not the top of the page
        self.assertTrue(out["late"])
        today = local_today()
        self.assertEqual(out["period"], {"discounts": [today.replace(day=1).isoformat(), today.isoformat(), "month"], "prices": [today.isoformat(), today.isoformat(), "today"]})

        owner = out["owner"]
        self.assertEqual([n for n, _ in owner["groups"]], ["البيع", "الفلوس", "البضاعة", "الموردين", "الموظفين", "البرنامج"])
        self.assertEqual(owner["loose"], 0)
        html = (ROOT / "app/web/index.html").read_text(encoding="utf-8")
        block = html[html.index('<div class="menu">'):html.index("</details>")]
        self.assertEqual(sorted(k for _, keys in owner["groups"] for k in keys), sorted([*re.findall(r'data-nav="([a-z-]+)"', block), "hikma-claim"]))     # none was lost
        self.assertTrue(owner["whole"] and owner["wide"], owner)        # nothing is cut at the foot of the pharmacy's screen
        self.assertLessEqual(owner["bottom"], owner["vh"])
        self.assertEqual(out["wheel"], 0)                               # and the page stands still under it
        self.assertEqual(out["eight"], 200)
        for name in ("full", "foot"):                                   # eight screens in the bar; the bar at the foot of a phone
            m = out[name]
            self.assertTrue(m["left"] >= 0 and m["right"] <= m["vw"] and m["top"] >= 0 and m["bottom"] <= m["vh"], (name, m))
            self.assertTrue(m["wide"], (name, m))
        self.assertGreaterEqual(out["foot"]["low"], 44)                 # a finger

        for word in ("profit", "pay", "prices"):
            self.assertEqual(out["staff"][word], [], word)
        self.assertEqual(out["staff"]["items"][0][0], "#/items")
        self.assertTrue(all(keys for _, keys in out["his"]["groups"]), out["his"])       # no heading over nothing
        self.assertEqual([href for href, _ in out["english"]], ["#/system"])
        self.assertEqual(out["en"], ["Sales", "Money", "Stock", "Suppliers", "Staff", "Program"])
        self.assertFalse(re.search(r"[؀-ۿ]", out["english"][0][1]), out["english"])      # his Arabic word is not put beside an English name


if __name__ == "__main__":
    unittest.main()

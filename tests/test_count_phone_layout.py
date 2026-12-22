"""The stock-count screen on a phone: measured in a real browser at 390px and at 1280x1024.

«قرار المدير والنماذج، المالك لسه ماجربوش»: the count from the phone too. Measured on this base at 390x650 with a session of twelve items, the
list table was 332px inside a 390px screen (no sideways scroll) and its rows 52-66px, but five of the eight controls
were under 44x44: the help button 117x36, the more link 50x22, «إلغاء الجرد» 81x36, the back link 30x25 and «التالي الذي
لم يُجرد بعد» 149x36.

The desk screen is not pinned to a picture: no fixture carries a desk geometry, because a font that draws a word 2px
wider on another machine would fail a picture that has nothing to do with this change. The desk test reads behaviour:
at 1280x1024 the count list keeps its own layout, so the phone's fixed table never reaches the counter PC.
"""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  // THE FONT CHECK, and this is the method that works: CSP blocks addStyleTag and Chromium ignores FONTCONFIG_FILE,
  // so a stylesheet is built on document.adoptedStyleSheets and injected with addInitScript AND after every goto (the
  // SPA navigates by hash, so addInitScript alone never fires again). A different family, 115% of the default size and
  // a little letter spacing: the reference text grows by about a third, which proves the rendering really changed.
  const FONT = `(() => {
    const css = 'html { font-size: 18.4px !important; } ' +
      'body, button, input, select, textarea, table, td, th, span, b, div, a { font-family: system-ui, "Segoe UI", sans-serif !important; letter-spacing: 0.012em !important; }';
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(css);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  })();`;
  if (!process.env.NO_FONT) await p.addInitScript(FONT);      // NO_FONT=1 runs the same assertions at the default text size
  const look = () => p.evaluate(() => {
    const box = (el) => { const r = el.getBoundingClientRect();
      return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) }; };
    const ctrls = [...document.querySelectorAll('#app button, #app input, #app select, #app a, #app summary')]
      .filter((el) => el.getClientRects().length && el.getBoundingClientRect().width > 4);
    const small = ctrls.map((el) => ({ el, r: el.getBoundingClientRect() }))
      .filter(({ r }) => r.width < 44 || r.height < 44)
      .map(({ el, r }) => `${el.tagName}#${el.id}.${(el.className || '').toString().slice(0, 18)} `
                        + `${Math.round(r.width)}x${Math.round(r.height)}`);
    // reachability: scroll the page so the control sits below the fixed top bar, then hit its own centre
    const unreachable = [];
    for (const el of ctrls) {
      const r0 = el.getBoundingClientRect();
      const top = document.querySelector('.topbar');
      const safe = (top ? top.getBoundingClientRect().bottom : 0) + 24;
      window.scrollTo(0, Math.max(0, Math.round(r0.top + window.scrollY - safe)));
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        const st = getComputedStyle(a);
        if (st.overflowX === 'visible' && st.overflowY === 'visible') continue;
        const er = el.getBoundingClientRect(), ar = a.getBoundingClientRect();
        a.scrollLeft += (er.left + er.width / 2) - (ar.left + ar.width / 2);
        a.scrollTop += (er.top + er.height / 2) - (ar.top + ar.height / 2);
      }
      const b = el.getBoundingClientRect();
      if (!b.width || !b.height || b.top < 0 || b.bottom > innerHeight) {
        unreachable.push(`${el.tagName}#${el.id} (never on screen)`);
        continue;
      }
      const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
      if (hit && hit.closest && hit.closest('#toast')) continue;
      if (!hit || !(el === hit || el.contains(hit) || hit.contains(el)))
        unreachable.push(`${el.tagName}#${el.id}.${(el.className || '').toString().slice(0, 18)}`);
    }
    window.scrollTo(0, 0);
    const list = document.querySelector('.cnt-list');
    const cells = [...document.querySelectorAll('#cntList td')];
    return {
      vw: innerWidth, vh: innerHeight, docScrollW: document.documentElement.scrollWidth,
      listW: list ? Math.round(list.getBoundingClientRect().width) : null,
      listScrollW: list ? list.scrollWidth : null,
      rows: document.querySelectorAll('#cntList tr').length,
      small, unreachable, controls: ctrls.length,
      tableLayout: list ? getComputedStyle(list).tableLayout : null,
      cutCells: cells.filter((c) => c.scrollWidth > c.clientWidth + 1).map((c) => c.innerText.slice(0, 24)),
      emptyCells: cells.filter((c) => !c.innerText.trim()).length,
    };
  });
  const out = {};
  for (const [name, width, height] of [['phone', 390, 650], ['phoneTall', 390, 844], ['desk', 1280, 1024]]) {
    await p.setViewportSize({ width, height });
    await p.goto(base + '/#/counts/' + sid);
    if (!process.env.NO_FONT) await p.evaluate(FONT);
    await p.reload();                     // a fresh document per size, never the one the last size left behind
    await p.waitForSelector('#cntList tr');
    await p.waitForFunction(() => { const tr = document.querySelector('#cntList tr');
      return tr && !tr.querySelector('td.muted'); }, null, { timeout: 10000 }).catch(() => {});   // the list is drawn
    out[name] = await look();
  }
  // the entry panel: pick an item and read what the phone gives the cashier to type into
  await p.setViewportSize({ width: 390, height: 650 });
  await p.goto(base + '/#/counts/' + sid);
    if (!process.env.NO_FONT) await p.evaluate(FONT);
  await p.reload();
  await p.waitForSelector('#cntQ');
  await p.fill('#cntQ', 'Probe Item 03');
  await p.press('#cntQ', 'Enter');            // the count's search answers on Enter, not on every keystroke
  const pick = await p.waitForSelector('#cntPick button', { timeout: 5000 }).catch(() => null);
  if (pick) await pick.click();               // one match opens its panel directly; several are offered first
  await p.waitForSelector('#cntItem input', { timeout: 5000 }).catch(() => {});   // the panel's own field
  out.entry = await p.evaluate(() => {
    const item = document.querySelector('#cntItem');
    if (!item || !item.innerText.trim()) return { missing: true };
    const ctrls = [...item.querySelectorAll('button, input, select, a')].filter((el) => el.getClientRects().length);
    return {
      shown: item.innerText.replace(/\s+/g, ' ').slice(0, 60),
      small: ctrls.map((el) => ({ el, r: el.getBoundingClientRect() }))
        .filter(({ r }) => r.width > 4 && (r.width < 44 || r.height < 44))
        .map(({ el, r }) => `${el.tagName}#${el.id} ${Math.round(r.width)}x${Math.round(r.height)}`),
      controls: ctrls.length,
    };
  });
  // the report a count is approved from: it scrolls inside its own box, the page stays as wide as the phone
  await p.click('#cntVar');
  await p.waitForSelector('#cntVarBox table', { timeout: 10000 });
  await p.waitForSelector('#cntPre *', { timeout: 10000 });          // the report's own check is the last thing drawn
  out.report = await p.evaluate(() => { const box = document.querySelector('#cntVarBox');
    return { vw: innerWidth, page: document.documentElement.scrollWidth, box: box.scrollWidth, shown: box.clientWidth,
      wide: [...box.querySelectorAll('*')].filter((e) => e.getBoundingClientRect().width > innerWidth).map((e) => `${e.tagName}.${e.className}`).slice(0, 6) }; });
  await p.goto(base + '/#/counts');
  if (!process.env.NO_FONT) await p.evaluate(FONT);
  await p.reload();
  await p.waitForSelector('#cntDaily');
  out.first = await p.evaluate(() => ({ vw: innerWidth, page: document.documentElement.scrollWidth,
    small: [...document.querySelectorAll('#app button, #app .btn')].filter((el) => el.getClientRects().length)
      .map((el) => ({ el, r: el.getBoundingClientRect() })).filter(({ r }) => r.width < 44 || r.height < 44)
      .map(({ el, r }) => `${el.tagName}#${el.id} ${Math.round(r.width)}x${Math.round(r.height)}`) }));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheCountScreenOnAPhone(APICase):
    def setUp(self):
        super().setUp()
        expiry = (date.today() + timedelta(days=730)).isoformat()
        items = []
        for i in range(12):
            item = catalog.create_item(self.db, self.ctx, {
                "name_en": "X" * 70 if i == 2 else f"Probe Item {i:02}",      # one name with no space to wrap at
                "pack_size": 2, "public_price": 1000,
                "name_ar": "أموكسيسيلين ٥٠٠ مجم كبسولات — علبة ٢٠ كبسولة" if i == 0 else ""})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", expiry)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
            items.append(item)
        cnt = Counting(self.db)
        self.sid = cnt.create(self.ctx, title="جرد تجريبي")
        for it in items[:4]:
            cnt.record(self.ctx, self.sid, item_id=it, qty=18)
        self.out = run_node(self, SCRIPT, "owner", OWNER_PW, self.sid)

    def test_every_control_is_44_and_reachable(self):
        for name in ("phone", "phoneTall"):
            o = self.out[name]
            self.assertEqual(o["small"], [], f"{name}: controls under 44x44")
            self.assertEqual(o["unreachable"], [], f"{name}: controls a thumb cannot reach")

    def test_the_count_list_is_readable_without_sideways_scrolling(self):
        o = self.out["phone"]
        self.assertLessEqual(o["docScrollW"], o["vw"] + 6, o)
        self.assertLessEqual(o["listScrollW"], o["listW"] + 6, o)
        self.assertGreaterEqual(o["rows"], 12, o)
        self.assertEqual(o["cutCells"], [], "a cell whose text does not fit")
        self.assertEqual(o["emptyCells"], 0, "a cell drawn empty")

    def test_the_entry_panel_is_typed_at_44(self):
        o = self.out["entry"]
        self.assertFalse(o.get("missing"), "the item entry panel did not open")
        self.assertGreater(o["controls"], 0, o)
        self.assertEqual(o["small"], [], "a field in the entry panel under 44x44")

    def test_the_report_scrolls_inside_its_own_box(self):
        """Independent review of #905: 796px of page on a 390px phone, on the step a count is approved from."""
        r = self.out["report"]
        self.assertLessEqual(r["page"], r["vw"] + 1, r)

    def test_the_first_screen_of_the_count_is_under_the_thumb_too(self):
        r = self.out["first"]
        self.assertEqual((r["small"], r["page"] <= r["vw"] + 1), ([], True), r)

    def test_the_counter_screen_keeps_its_own_list_layout(self):
        """The phone's fixed table never reaches the counter PC: at 1280x1024 the list keeps its own layout."""
        o = self.out["desk"]
        self.assertNotEqual(o["tableLayout"], "fixed", "the phone's fixed table reached the counter screen")
        self.assertGreater(o["controls"], 0, o)


FIRST = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.setViewportSize({ width: 390, height: 844 });
  await p.goto(base + '/#/counts');
  await p.reload();
  await p.waitForSelector('.cnt-steps');
  console.log(JSON.stringify(await p.evaluate(() => ({ form: !!document.querySelector('#cntForm'),
    seen: [...document.querySelectorAll('#app button, #app .btn')].filter((el) => el.getClientRects().length).length,
    small: [...document.querySelectorAll('#app button, #app .btn')].filter((el) => el.getClientRects().length)
      .map((el) => ({ el, r: el.getBoundingClientRect() })).filter(({ r }) => r.width < 44 || r.height < 44)
      .map(({ el, r }) => `${el.tagName}#${el.id} ${Math.round(r.width)}x${Math.round(r.height)}`) }))));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheFirstScreenForWhoeverCounts(APICase):
    def test_the_assistant_has_the_same_buttons_under_the_thumb(self):
        """Independent review of #905: the rule looked for the form an assistant never sees, and he is the one who counts."""
        from app.core import people
        people.add_user(self.db, self.ctx, username="helper", full_name="helper", password="Helper-Pass-2026",
                        role_code="assistant")
        Counting(self.db).create(self.ctx, title="جرد تجريبي")
        out = run_node(self, FIRST, "helper", "Helper-Pass-2026")
        self.assertFalse(out["form"], "the assistant sees the form now: this test says nothing")
        self.assertGreater(out["seen"], 0, out)
        self.assertEqual(out["small"], [])

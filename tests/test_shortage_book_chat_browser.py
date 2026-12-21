"""كشكول النواقص كشاشة محادثة في متصفح حقيقي (21/12/2026): الرسالة والصورة والردّ، وتحويل صنفًا صنفًا،
وعلامة «مطلوب» ثم «وصل» مع تلميح فاتورة الشراء بجانبها (وليس علامة)، والنص كما كُتب لا يُنفَّذ، وسطر
«لم تُرسل» مع إعادة الإرسال، وزر شاشة البيع الذي يفتح الكشكول فوق الفاتورة دون أن يخرج البائع من بيعه.

Run with PHARM_REQUIRE_BROWSER=1 (the flag the suite uses): a real Chromium, no skipping.
"""
import time
from datetime import datetime, timedelta, timezone

from app.catalog import service as cat
from app.core import people
from app.db import new_id
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

PW = "Staff-Pass-2026"

SCRIPT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, flags] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; globalThis.__sbk = out;
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const settle = () => p.evaluate(() => new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok))));

  // 1) المفتاح مغلق من أول يوم: الشاشة القديمة كما هي، وفيها زر المالك لفتح الشكل الجديد
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbkOpen');
  out.classicHeading = await p.locator('#sbk h1').innerText();
  out.chatBeforeOpen = await p.locator('.sbk-chat-list').count();
  await p.locator('#sbkOpen').click();
  await p.waitForSelector('.sbk-chat-list');
  out.chatAfterOpen = await p.locator('.sbk-chat-list').count();

  // 2) رسالة بصورة: باسم صاحبها ووقتها، والصورة تُعرض بالمعرّف
  await p.locator('[data-sbk-text]').fill('اموكسيسيلين خلص من الرف');
  await p.locator('[data-sbk-file]').setInputFiles({ name: 'shelf.png', mimeType: 'image/png',
    buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64') });
  await p.locator('[data-sbk-send]').click();
  await p.waitForSelector('.sbk-msg .proofs img', { timeout: 10000 });
  out.text = await p.locator('.sbk-msg .sbk-text').first().innerText();
  out.author = await p.locator('.sbk-msg .sbk-head b').first().innerText();
  out.pictureDrawn = await p.evaluate(() => {
    const i = document.querySelector('.sbk-msg .proofs img');
    return !!i && i.complete && i.naturalWidth > 0 && i.getAttribute('src').startsWith('/api/shortage-book/images/');
  });

  // 3) كارت المساعد: القبول هو التحويل، ثم العلامة بيد صاحب الصلاحية
  await p.waitForSelector('.sbk-sugg .sbk-accept', { timeout: 10000 });
  out.cards = await p.locator('.sbk-sugg').count();
  await p.locator('.sbk-sugg .sbk-accept').first().click();
  await p.waitForSelector('.sbk-conv-row', { timeout: 10000 });
  out.converted = await p.locator('.sbk-conv-row .badge.b-ok').first().innerText();
  await p.locator('.sbk-conv-row .sbk-mark[data-mark="requested"]').first().click();
  await p.waitForSelector('.sbk-conv-row .badge.b-warn', { timeout: 10000 });
  out.requested = await p.locator('.sbk-conv-row .badge.b-warn').first().innerText();
  out.hintBefore = await p.locator('.sbk-hint').count();

  // 4) فاتورة شراء معتمدة بعد «مطلوب»: تلميح بجانب العلامة، وليس علامة
  const fs = require('fs');
  fs.writeFileSync(flags + '/ready', '1');
  for (let i = 0; i < 600 && !fs.existsSync(flags + '/go'); i++) await p.waitForTimeout(50);
  await p.waitForSelector('.sbk-hint', { timeout: 30000 });
  out.hint = await p.locator('.sbk-hint').first().innerText();
  out.hintIsNotABadge = await p.evaluate(() => {
    const h = document.querySelector('.sbk-hint');
    return !!h && !h.classList.contains('badge') && h.closest('.sbk-conv-row').querySelectorAll('.badge.b-warn').length === 1;
  });
  out.statusStillRequested = await p.locator('.sbk-conv-row .badge.b-warn').count();
  await p.locator('.sbk-conv-row .sbk-mark[data-mark="arrived"]').first().click();
  await p.waitForSelector('.sbk-conv-row .badge.b-ok.b-ok', { timeout: 10000 }).catch(() => {});
  await p.waitForTimeout(300);
  out.arrived = await p.locator('.sbk-conv-row .badge.b-ok').nth(1).innerText().catch(() => '');

  // 5) الردّ: الفقاعة الثانية تقتبس الأولى
  await p.locator('.sbk-msg .sbk-reply').first().click();
  await p.locator('[data-sbk-text]').fill('وصل من المخزن');
  await p.locator('[data-sbk-send]').click();
  await p.waitForSelector('.sbk-quote', { timeout: 10000 });
  out.quote = await p.locator('.sbk-quote').first().innerText();
  out.replyText = await p.evaluate(() => [...document.querySelectorAll('.sbk-text')].some((n) => n.textContent === 'وصل من المخزن'));

  // 6) النص كما كُتب: وسم في الرسالة يُعرض نصًا، ولا يُنفَّذ
  await p.locator('[data-sbk-text]').fill('<img src=x onerror="window.__pwned=1">');
  await p.locator('[data-sbk-send]').click();
  await p.waitForFunction(() => [...document.querySelectorAll('.sbk-text')].some((n) => n.textContent.includes('onerror')), { timeout: 10000 });
  out.pwned = await p.evaluate(() => window.__pwned === 1);
  out.shownRaw = await p.evaluate(() => [...document.querySelectorAll('.sbk-text')].some((n) => n.textContent.includes('<img src=x onerror=')));

  // 7) رسالة تصف صنفين: كرتان، وكل واحدة تُقبل وحدها
  await p.locator('[data-sbk-text]').fill('اموكسيسيلين وبنادول خلصوا');
  await p.locator('[data-sbk-send]').click();
  await p.waitForFunction(() => document.querySelectorAll('.sbk-msg').length >= 4, { timeout: 10000 });
  const last = p.locator('.sbk-msg').last();
  await last.locator('.sbk-sugg').first().waitFor({ timeout: 10000 });
  out.twoCards = await last.locator('.sbk-sugg').count();
  await last.locator('.sbk-sugg .sbk-accept').first().click();
  await p.waitForTimeout(800);
  out.oneLeftAfterAccept = await last.locator('.sbk-sugg').count();

  // 8) «لم تُرسل»: الرسالة تبقى، وسطر واضح، وإعادة الإرسال تكتبها مرة واحدة
  let fails = 3;
  await p.route('**/api/shortage-book', (route) => {
    if (route.request().method() === 'POST' && fails > 0) { fails--; return route.abort(); }
    return route.continue();
  });
  await p.locator('[data-sbk-text]').fill('رسالة الشبكة');
  await p.locator('[data-sbk-send]').click();
  await p.waitForSelector('[data-sbk-unsent]:not([hidden])', { timeout: 20000 });
  out.unsentShown = await p.locator('[data-sbk-unsent]').isVisible();
  out.textKept = await p.locator('[data-sbk-text]').inputValue();
  await p.locator('[data-sbk-retry]').click();
  await p.waitForFunction(() => [...document.querySelectorAll('.sbk-text')].filter((n) => n.textContent === 'رسالة الشبكة').length === 1, { timeout: 15000 });
  out.sentOnce = await p.evaluate(() => [...document.querySelectorAll('.sbk-text')].filter((n) => n.textContent === 'رسالة الشبكة').length);
  await p.unroute('**/api/shortage-book');

  // 9) زر شاشة البيع: الكشكول في ضغطة، والفاتورة تبقى كما هي
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type('6221043010373', { delay: 5 });
  await p.keyboard.press('Enter');
  await p.waitForFunction(() => document.querySelectorAll('table.cart [data-minus]').length === 1, { timeout: 10000 });
  await p.locator('#posBook').click();
  await p.waitForSelector('dialog[data-sbk-dlg] .sbk-chat-list', { timeout: 10000 });
  out.dialogBook = await p.locator('dialog[data-sbk-dlg] .sbk-msg').count();
  out.cartWhileOpen = await p.locator('table.cart [data-minus]').count();
  await p.locator('dialog[data-sbk-dlg] [data-sbk-close]').click();
  await p.waitForTimeout(400);
  out.dialogGone = await p.locator('dialog[data-sbk-dlg]').count();
  out.cartAfter = await p.locator('table.cart [data-minus]').count();
  out.stillOnPos = await p.evaluate(() => location.hash);
  await settle();
  if (process.env.SBK_SHOT_DIR) {
    await p.goto(base + '/#/shortage-book');
    await p.waitForSelector('.sbk-chat-list');
    await p.waitForTimeout(600);
    await p.screenshot({ path: process.env.SBK_SHOT_DIR + '/book-chat.png', fullPage: true });
    await p.goto(base + '/#/pos');
    await p.waitForSelector('#posQ');
    await p.waitForTimeout(600);
    await p.screenshot({ path: process.env.SBK_SHOT_DIR + '/pos-search.png' });
    await p.locator('#posBook').click();
    await p.waitForSelector('dialog[data-sbk-dlg] .sbk-chat-list');
    await p.waitForTimeout(600);
    await p.screenshot({ path: process.env.SBK_SHOT_DIR + '/pos-book-dialog.png' });
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => {
  console.error('STEP FAILED: ' + (e && e.message));
  console.error('PARTIAL: ' + JSON.stringify(globalThis.__sbk || {}));
  process.exit(1);
});
"""


@needs_browser
class TestTheBookInARealBrowser(APICase):
    def setUp(self):
        super().setUp()
        self.pan = cat.create_item(self.db, self.ctx, {"name_en": "Panadol Extra 500mg 24 tab",
                                                       "name_ar": "بنادول اكسترا ٥٠٠", "pack_size": 2,
                                                       "public_price": 4000})
        self.amox = cat.create_item(self.db, self.ctx, {"name_en": "Amoxicillin 500mg 20 cap",
                                                        "name_ar": "اموكسيسيلين ٥٠٠", "pack_size": 3,
                                                        "public_price": 9000})
        cat.add_barcode(self.db, self.ctx, self.pan, "6221043010373")
        from app.inventory import service as inv
        from decimal import Decimal
        from datetime import date
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1",
                                           (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=batch,
                              movement_type="purchase", unit_cost=Decimal("5"))

    def _invoice_after_the_mark(self):
        """فاتورة شراء معتمدة بعد العلامة، تُكتب من الخلف بينما الشاشة مفتوحة."""
        at = (datetime.now(timezone.utc) + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        iid, lid = new_id(), new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, invoice_no, invoice_date,"
                            " status, source_type, approved_by, approved_at) VALUES (?,?,?,?,?,?,?,?,?)",
                            (iid, self.ctx.org_id, self.ctx.branch_id, "INV-778", at[:10], "approved", "manual",
                             self.ctx.user_id, at))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name,"
                            " item_id, match_status, qty) VALUES (?,?,?,?,?,?,?,?)",
                            (lid, iid, self.ctx.org_id, 1, "صنف", self.amox, "confirmed", 6))

    def test_the_conversation_marks_and_the_sales_screen_button(self):
        flags = self.tmp / "flags"
        flags.mkdir()

        def behind():
            for _ in range(900):
                if (flags / "ready").exists():
                    self._invoice_after_the_mark()
                    (flags / "go").write_text("1")
                    return
                time.sleep(0.05)

        out = run_node(self, SCRIPT, "owner", OWNER_PW, str(flags), behind=behind)
        self.assertIn("كشكول النواقص", out["classicHeading"])
        self.assertEqual(out["chatBeforeOpen"], 0)                 # مغلق: لا محادثة قبل أن يفتحها المالك
        self.assertEqual(out["chatAfterOpen"], 1)
        self.assertEqual(out["text"], "اموكسيسيلين خلص من الرف")
        self.assertEqual(out["author"], "Owner")
        self.assertTrue(out["pictureDrawn"])                       # الصورة من مسارها بالمعرّف، وقد رُسمت فعلًا
        self.assertGreaterEqual(out["cards"], 1)
        self.assertIn("في النواقص", out["converted"])
        self.assertEqual(out["requested"], "مطلوب")
        self.assertEqual(out["hintBefore"], 0)
        self.assertIn("INV-778", out["hint"])
        self.assertTrue(out["hintIsNotABadge"])                    # التلميح نص، والعلامة «مطلوب» كما هي
        self.assertEqual(out["statusStillRequested"], 1)
        self.assertIn("وصل", out["arrived"])
        self.assertIn("اموكسيسيلين خلص من الرف", out["quote"])   # الردّ يقتبس الرسالة التي يردّ عليها
        self.assertTrue(out["replyText"])
        self.assertFalse(out["pwned"])                             # وسم في الرسالة لم يُنفَّذ
        self.assertTrue(out["shownRaw"])                           # ويُعرض كما كُتب
        self.assertEqual(out["twoCards"], 2)                       # صنفان في رسالة واحدة: كرتان
        self.assertEqual(out["oneLeftAfterAccept"], 1)             # كل واحدة تُقبل وحدها
        self.assertTrue(out["unsentShown"])
        self.assertEqual(out["textKept"], "رسالة الشبكة")
        self.assertEqual(out["sentOnce"], 1)
        self.assertGreaterEqual(out["dialogBook"], 1)
        self.assertEqual(out["cartWhileOpen"], 1)                  # النافذة فوق الفاتورة: السطر باقٍ
        self.assertEqual(out["dialogGone"], 0)
        self.assertEqual(out["cartAfter"], 1)                      # ولم يخرج من البيع
        self.assertEqual(out["stillOnPos"], "#/pos")

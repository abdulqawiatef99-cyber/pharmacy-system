"""كشكول النواقص: الأربعة التي وجدها كودكس والمراجع على الرأس 2caba349 (21/12/2026).

1) P1 في المساعد (shortage_assist.quantity): «اموكسيسيلين 1.5 علبة» و«١٫٥ علبة» كانا يُقرآن 15، لأن علامات
   الترقيم تُشال قبل قراءة الرقم، وقبول الاقتراح يحفظ 15 علبة على الفاتورة. الكسر لا يصير كمية أبدًا: لا نصف
   علبة في كارت الصنف، فالكارت يعرض الصنف وحده بلا كمية. والرقم الصحيح يبقى يُقرأ كما هو.
2) P2 (shortage_book._COLUMNS): والمفتاح مقفول، الشاشة القديمة لم تعد تعرض اسم الصنف المحوَّل، لأن
   item_name_ar وitem_name_en سقطا من الاستعلام المشترك الذي تقرأ منه.
3) P2 (app.js، زر «وصل»): الضغط على «وصل» المشتعلة كان يبعت حالة فاضية، والسيرفر يرفضها («arrived» إلى
   فارغ ليست في MARK_STEPS). الضغط عليها يرجع الصنف «مطلوب» — خطوة واحدة للوراء كما في التعليق نفسه.
4) P2 من المراجع: والمفتاح مقفول، convert لا يزال يرفض رسالة حُوِّلت قبل كده. الشاشة القديمة عقدها: رسالة
   واحدة = صنف واحد، وهو ما كان يضمنه العمود converted_item_id قبل هذا التحديث؛ والتحويل صنفًا صنفًا يبقى
   للمفتاح المفتوح وحده.
"""
import json
from datetime import datetime, timedelta, timezone

from app.catalog import service as cat
from app.core.errors import Conflict, ValidationFailed
from app.core.messages import MESSAGES
from app.procurement import shortage_assist as assist
from app.procurement import shortage_book as book
from app.db import new_id
from app.procurement import suppliers as sup
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H
from tests.test_shortage_book_chat import Base


class TestTheFractionalQuantity(Base):
    """P1: كسر في الرسالة ليس كمية، والرقم الصحيح يبقى كمية."""

    def test_an_ascii_decimal_is_not_a_quantity(self):
        self.assertIsNone(assist.quantity("اموكسيسيلين 1.5 علبة"))
        self.assertIsNone(assist.quantity("1.5 علبة"))
        self.assertIsNone(assist.quantity("محتاجين 2.5 علب"))

    def test_an_arabic_decimal_is_not_a_quantity(self):
        self.assertIsNone(assist.quantity("اموكسيسيلين ١٫٥ علبة"))
        self.assertIsNone(assist.quantity("١٫٥ علبة"))
        self.assertIsNone(assist.quantity("محتاجين ٢٫٥ علب"))

    def test_a_whole_number_still_parses(self):
        self.assertEqual(assist.quantity("اموكسيسيلين 2 علبة"), 2)
        self.assertEqual(assist.quantity("اموكسيسيلين ٢ علبة"), 2)
        self.assertEqual(assist.quantity("محتاجين ٣ علب"), 3)
        self.assertEqual(assist.quantity("اطلب 12 علبة"), 12)
        self.assertEqual(assist.quantity("علبتين اوجمنتين"), 2)
        self.assertIsNone(assist.quantity("اموكسيسيلين ٥٠٠"))      # تركيز، مش كمية

    def test_no_card_is_offered_at_all(self):
        """المساعد مفصول بقرار 22/12: الرسالة التي كانت تُنتج كارتًا لم تعد تُنتج شيئًا."""
        self.open_chat()
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين 1.5 علبة")
        self.assertEqual(m["suggestions"], [])
        row = book.listing(self.db, self.ctx, 50, chat=True)[0]
        self.assertEqual(row["suggestions"], [])
        self.assertEqual(self.db.one("SELECT count(*) c FROM shortage_assist_suggestions")["c"], 0)

    def test_the_suggestion_route_is_gone(self):
        self.http_login()
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين خلص")
        r = self.c.post(f"/api/shortage-book/{m['id']}/suggestion/anything",
                        json={"decision": "accepted"}, headers={**H, "Idempotency-Key": "sug-1"})
        self.assertIn(r.status_code, (404, 405), r.text)

    def test_the_assistant_module_is_not_imported_by_the_book(self):
        import app.procurement.shortage_book as sb
        self.assertFalse(hasattr(sb, "shortage_assist"),
                         "shortage_assist must stay unimported while the assistant is off")


class TestTheNameOnTheOldScreen(Base):
    """P2: والمفتاح مقفول، الشاشة القديمة تقرأ اسم الصنف المحوَّل من جديد."""

    def setUp(self):
        super().setUp()
        self.m = book.post(self.db, self.up, self.a, "بنادول خلص من الرف")
        book.convert(self.db, self.ctx, self.m["id"], self.pan)

    def test_the_classic_listing_reads_the_converted_item_name(self):
        self.assertFalse(book.chat_enabled(self.db, self.ctx.org_id))
        row = book.listing(self.db, self.ctx, 200)[0]
        self.assertEqual(row["converted_item_id"], self.pan)
        self.assertEqual(row["item_name_ar"], "بنادول اكسترا ٥٠٠")
        self.assertEqual(row["item_name_en"], "Panadol Extra 500mg 24 tab")

    def test_the_route_the_old_screen_calls_answers_with_the_name(self):
        self.http_login()
        r = self.c.get("/api/shortage-book?limit=500", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        row = r.json()["items"][0]
        self.assertEqual(row["item_name_ar"], "بنادول اكسترا ٥٠٠")
        self.assertEqual(row["item_name_en"], "Panadol Extra 500mg 24 tab")


class TestConvertWhileTheKeyIsLocked(Base):
    """P2 من المراجع: والمفتاح مقفول، الرسالة المحوَّلة تُرفض مرة أخرى؛ والمفتاح مفتوح، صنف صنف."""

    def test_a_converted_message_is_refused_again_while_locked(self):
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا")
        book.convert(self.db, self.ctx, m["id"], self.pan)
        self.assertFalse(book.chat_enabled(self.db, self.ctx.org_id))
        # صنف آخر: الرفض عن الرسالة لا عن الصنف — والنص يقول السبب الحقيقي ويدل على شاشة المحادثة
        with self.assertRaises(Conflict) as other:
            book.convert(self.db, self.ctx, m["id"], self.amox)
        self.assertEqual(str(other.exception), MESSAGES["shortage_chat.message_converted"]["ar"])
        self.assertNotEqual(str(other.exception), MESSAGES["shortage_chat.converted_already"]["ar"])
        # والصنف المحوَّل نفسه: نصه هو، لأن هذا الصنف بعينه حُوِّل فعلًا
        with self.assertRaises(Conflict) as same:
            book.convert(self.db, self.ctx, m["id"], self.pan)
        self.assertEqual(str(same.exception), MESSAGES["shortage_chat.converted_already"]["ar"])
        self.assertEqual(self.db.one("SELECT count(*) c FROM shortage_book_conversions WHERE message_id=?",
                                     (m["id"],))["c"], 1)

    def test_the_new_screen_still_converts_two_items_of_one_message(self):
        self.open_chat()
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا")
        book.convert(self.db, self.ctx, m["id"], self.pan)
        self.assertEqual(book.convert(self.db, self.ctx, m["id"], self.amox)["item_id"], self.amox)
        with self.assertRaises(Conflict):                          # والصنف نفسه مرة واحدة
            book.convert(self.db, self.ctx, m["id"], self.pan)

    def test_closing_the_key_again_refuses_the_rest_of_the_message(self):
        self.open_chat()
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا")
        book.convert(self.db, self.ctx, m["id"], self.pan)
        book.set_chat_enabled(self.db, self.ctx, False)
        with self.assertRaises(Conflict) as caught:
            book.convert(self.db, self.ctx, m["id"], self.amox)
        self.assertEqual(str(caught.exception), MESSAGES["shortage_chat.message_converted"]["ar"])


class TestTheOrderOfTheConversions(Base):
    """ترتيب السطور على الشاشة: ترتيب الإدخال (rowid)، لا ساعة قد ترجع خطوة ولا معرّف لا يتبع الإدخال."""

    def test_the_screen_lists_conversions_in_insertion_order_even_when_the_clock_steps_back(self):
        self.open_chat()
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا")
        book.convert(self.db, self.ctx, m["id"], self.pan)
        book.convert(self.db, self.ctx, m["id"], self.amox)
        with self.db.transaction():          # الساعة رجعت خطوة بين التحويلين: وقت الثاني أقدم من الأول
            self.db.execute("UPDATE shortage_book_conversions SET created_at='2026-12-21T10:00:00.001Z'"
                            " WHERE message_id=? AND item_id=?", (m["id"], self.pan))
            self.db.execute("UPDATE shortage_book_conversions SET created_at='2026-12-21T10:00:00.000Z'"
                            " WHERE message_id=? AND item_id=?", (m["id"], self.amox))
        row = book.listing(self.db, self.ctx, 50, chat=True)[0]
        self.assertEqual([c["item_id"] for c in row["conversions"]], [self.pan, self.amox])


MARK_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; globalThis.__sbk = out;
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const state = () => p.evaluate(() => {
    const row = document.querySelector('.sbk-conv-row');
    if (!row) return null;
    return {
      badges: [...row.querySelectorAll('.badge')].map((b) => b.textContent.trim()),
      marks: [...row.querySelectorAll('.sbk-mark')].map((b) => ({ mark: b.dataset.mark, on: b.classList.contains('on') })),
      toast: (document.querySelector('#toast') && !document.querySelector('#toast').hidden)
        ? { text: document.querySelector('#toast').textContent, error: document.querySelector('#toast').classList.contains('error') } : null,
    };
  });
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbkOpen');
  await p.locator('#sbkOpen').click();
  await p.waitForSelector('.sbk-chat-list');
  await p.locator('[data-sbk-text]').fill('اموكسيسيلين خلص من الرف');
  await p.locator('[data-sbk-send]').click();
  await p.locator('.sbk-msg .sbk-conv').first().click();
  await p.locator('#sbkQ').fill('اموكسيسيلين');
  await p.waitForSelector('.sbk-pick', { timeout: 15000 });
  await p.locator('.sbk-pick').first().click();
  await p.locator('#sbkGo').click();
  await p.waitForSelector('.sbk-conv-row', { timeout: 15000 });

  // «مطلوب» ثم «وصل»
  await p.locator('.sbk-conv-row .sbk-mark[data-mark="requested"]').first().click();
  await p.waitForFunction(() => {
    const r = document.querySelector('.sbk-conv-row');
    return !!r && [...r.querySelectorAll('.badge')].some((b) => b.textContent.trim() === 'مطلوب');
  }, { timeout: 10000 });
  await p.locator('.sbk-conv-row .sbk-mark[data-mark="arrived"]').first().click();
  await p.waitForFunction(() => {
    const r = document.querySelector('.sbk-conv-row');
    return !!r && [...r.querySelectorAll('.badge')].some((b) => b.textContent.trim() === 'وصل');
  }, { timeout: 10000 });
  out.arrived = await state();

  // الضغط على «وصل» المشتعلة: ترجع «مطلوب»، وبلا رفض من السيرفر
  await p.locator('.sbk-conv-row .sbk-mark[data-mark="arrived"]').first().click();
  out.back = await p.waitForFunction(() => {
    const r = document.querySelector('.sbk-conv-row');
    return !!r && [...r.querySelectorAll('.badge')].some((b) => b.textContent.trim() === 'مطلوب');
  }, { timeout: 8000 }).then(() => true).catch(() => false);
  await p.waitForTimeout(400);
  out.afterBack = await state();

  // وبعد إعادة تحميل الشاشة: العلامة محفوظة على السيرفر، لا في الصفحة وحدها
  await p.reload();
  await p.waitForSelector('.sbk-chat-list', { timeout: 15000 });
  await p.waitForSelector('.sbk-conv-row', { timeout: 15000 });
  out.reloaded = await state();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => {
  console.error('STEP FAILED: ' + (e && e.message));
  console.error('PARTIAL: ' + JSON.stringify(globalThis.__sbk || {}));
  process.exit(1);
});
"""


@needs_browser
class TestTheArrivedButtonInABrowser(APICase):
    """P2: زر «وصل» المشتعل يرجع «مطلوب»، في متصفح حقيقي وعلى السيرفر."""

    def setUp(self):
        super().setUp()
        cat.create_item(self.db, self.ctx, {"name_en": "Amoxicillin 500mg 20 cap",
                                            "name_ar": "اموكسيسيلين ٥٠٠", "pack_size": 3,
                                            "public_price": 9000})

    def test_pressing_arrived_again_goes_back_to_requested(self):
        out = run_node(self, MARK_SCRIPT, "owner", OWNER_PW)
        self.assertIn("وصل", out["arrived"]["badges"])
        self.assertIn({"mark": "arrived", "on": True}, out["arrived"]["marks"])
        self.assertTrue(out["back"], json.dumps(out, ensure_ascii=False))
        self.assertIn("مطلوب", out["afterBack"]["badges"])
        self.assertNotIn("وصل", out["afterBack"]["badges"])
        self.assertIn({"mark": "requested", "on": True}, out["afterBack"]["marks"])
        self.assertFalse((out["afterBack"]["toast"] or {}).get("error"),
                         json.dumps(out["afterBack"]["toast"], ensure_ascii=False))
        self.assertIn("مطلوب", out["reloaded"]["badges"])           # محفوظة على السيرفر
        self.assertNotIn("وصل", out["reloaded"]["badges"])


class TestTheFractionalWording(Base):
    """الجولة التانية من كودكس (21/12): الكسر بالكلام («ونص»، «وربع»، «إلا ربع»، «وثلاثة أرباع») يلغي الكمية
    كلها، ويُقرأ على الرسالة كاملة قبل تقسيمها."""

    def test_the_owners_own_sentence_has_no_quantity(self):
        self.assertIsNone(assist.quantity("اموكسيسيلين علبتين ونص", 3, "شريط"))   # علبتين ونص ليست ٢

    def test_every_fractional_wording_gives_no_quantity(self):
        for text in ("اموكسيسيلين علبتين ونص", "اموكسيسيلين ونص علبة", "اموكسيسيلين نص علبة",
                     "اموكسيسيلين ربع علبة", "اموكسيسيلين وربع علبة", "اموكسيسيلين إلا ربع علبة",
                     "اموكسيسيلين وثلاثة أرباع علبة", "اموكسيسيلين ثلاثة أرباع علبة"):
            self.assertIsNone(assist.quantity(text), text)

    def test_the_fraction_is_read_before_the_message_is_split(self):
        # الكسر في أول الرسالة يلغي الكمية عن الجزء الثاني أيضًا (القراءة على الرسالة كاملة قبل التقسيم)
        self.assertTrue(assist._has_fraction("بنادول ونص، اموكسيسيلين علبتين"))
        self.assertIsNone(assist.quantity("بنادول ونص", 3, "شريط"))

    def test_a_whole_quantity_without_a_fraction_still_parses(self):
        self.assertEqual(assist.quantity("اموكسيسيلين علبتين", 3, "شريط"), 2)
        self.assertEqual(assist.quantity("اموكسيسيلين ٢ علبة", 3, "شريط"), 2)


NAME_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; globalThis.__sbk = out;
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbkOpen');
  await p.locator('#sbkOpen').click();
  await p.waitForSelector('.sbk-chat-list');
  await p.locator('[data-sbk-text]').fill('اموكسيسيلين خلص من الرف');
  await p.locator('[data-sbk-send]').click();
  await p.locator('.sbk-msg .sbk-conv').first().click();
  await p.locator('#sbkQ').fill('اموكسيسيلين');
  await p.waitForSelector('.sbk-pick', { timeout: 15000 });
  await p.locator('.sbk-pick').first().click();
  await p.locator('#sbkGo').click();
  await p.waitForSelector('.sbk-conv-row', { timeout: 15000 });
  out.chatName = await p.locator('.sbk-conv-row .badge.b-ok').first().innerText();
  // والشاشة القديمة: نفس الدالة تقرأ الشكل الآخر من الاسم (item_name_ar)
  await p.locator('#sbkClose').click();
  await p.waitForSelector('.sbk-list', { timeout: 15000 });
  out.classicName = await p.locator('.sbk-list .badge.b-ok').first().innerText();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => {
  console.error('STEP FAILED: ' + (e && e.message));
  console.error('PARTIAL: ' + JSON.stringify(globalThis.__sbk || {}));
  process.exit(1);
});
"""


@needs_browser
class TestTheConvertedNameInABrowser(APICase):
    """P2: اسم الصنف المحوَّل يظهر في المحادثة (name_ar) وفي الشاشة القديمة (item_name_ar) — الاثنان."""

    def setUp(self):
        super().setUp()
        cat.create_item(self.db, self.ctx, {"name_en": "Amoxicillin 500mg 20 cap",
                                            "name_ar": "اموكسيسيلين ٥٠٠", "pack_size": 3,
                                            "public_price": 9000})

    def test_the_converted_item_name_is_drawn_on_both_screens(self):
        out = run_node(self, NAME_SCRIPT, "owner", OWNER_PW)
        self.assertIn("اموكسيسيلين", out["chatName"], json.dumps(out, ensure_ascii=False))
        self.assertIn("اموكسيسيلين", out["classicName"], json.dumps(out, ensure_ascii=False))


POINTER_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; globalThis.__sbk = out;
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbkOpen');
  await p.locator('#sbkOpen').click();
  await p.waitForSelector('.sbk-chat-list');
  await p.waitForTimeout(400);
  // رسالة زميل تصل بعد آخر جلب وقبل إرسالي — من نفس الكشكول، عبر الواجهة نفسها
  out.colleaguePosted = await p.evaluate(async () => {
    const r = await fetch('/api/shortage-book', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm',
                 'Idempotency-Key': 'colleague-before-my-send' },
      body: JSON.stringify({ text: 'رسالة الزميل قبل رسالتي' }),
    });
    return r.status;
  });
  await p.locator('[data-sbk-text]').fill('رسالتي أنا');
  await p.locator('[data-sbk-send]').click();
  await p.waitForFunction(() => [...document.querySelectorAll('.sbk-text')].some((n) => n.textContent === 'رسالتي أنا'),
    { timeout: 15000 });
  out.mine = true;
  // دورة التحديث القادمة (١٠ ثوانٍ): رسالة الزميل لازم تظهر، ولا تكون سبقت واتقفلت
  out.colleague = await p.waitForFunction(() => [...document.querySelectorAll('.sbk-text')].some((n) => n.textContent.includes('رسالة الزميل')),
    { timeout: 14000 }).then(() => true).catch(() => false);
  out.apiItems = await p.evaluate(async () => {
    const r = await (await fetch('/api/shortage-book?limit=50')).json();
    return (r.items || []).map((m) => m.body);
  });
  out.shown = await p.evaluate(() => [...document.querySelectorAll('.sbk-text')].map((n) => n.textContent));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => {
  console.error('STEP FAILED: ' + (e && e.message));
  console.error('PARTIAL: ' + JSON.stringify(globalThis.__sbk || {}));
  process.exit(1);
});
"""


FIFTY_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; globalThis.__sbk = out;
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbkOpen');
  await p.locator('#sbkOpen').click();
  await p.waitForSelector('.sbk-chat-list');
  await p.waitForTimeout(300);
  const shown = (t) => [...document.querySelectorAll('.sbk-text')].filter((n) => n.textContent === t).length;
  // خمسون رسالة من يدي، كل واحدة تظهر في الشاشة قبل التالية
  for (let i = 0; i < 50; i++) {
    const t = 'رسالتي ' + i;
    await p.locator('[data-sbk-text]').fill(t);
    await p.locator('[data-sbk-send]').click();
    await p.waitForFunction((x) => [...document.querySelectorAll('.sbk-text')].some((n) => n.textContent === x), t,
      { timeout: 15000 });
  }
  out.sent = await p.evaluate(() => [...document.querySelectorAll('.sbk-text')].filter((n) => n.textContent.startsWith('رسالتي ')).length);
  // ورسالة الزميل تصل بعدها، عبر الواجهة نفسها
  out.colleaguePosted = await p.evaluate(async () => {
    const r = await fetch('/api/shortage-book', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm',
                 'Idempotency-Key': 'colleague-after-fifty' },
      body: JSON.stringify({ text: 'رسالة الزميل بعد الخمسين' }),
    });
    return r.status;
  });
  out.colleague = await p.waitForFunction(() => [...document.querySelectorAll('.sbk-text')].some((n) => n.textContent.includes('رسالة الزميل بعد الخمسين')),
    { timeout: 16000 }).then(() => true).catch(() => false);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => {
  console.error('STEP FAILED: ' + (e && e.message));
  console.error('PARTIAL: ' + JSON.stringify(globalThis.__sbk || {}));
  process.exit(1);
});
"""


@needs_browser
class TestThePointerAfterFifty(APICase):
    """P2 (كودكس، الجولة الرابعة): بعد ٥٠ رسالة في الجلسة، المؤشر يتحرك بآخر ما ردّ به السيرفر،
    فرسالة الزميل التي تصل بعدها تظهر في التحديث القادم ولا تُقفز."""

    def test_a_colleagues_message_after_fifty_sends_still_arrives(self):
        # رسالة واحدة قبل فتح الشاشة: بها يبدأ المؤشر عند آخر ما جُلب، وهو شرط الخطأ (مؤشر واقف على رسالة)
        book.post(self.db, self.s.upload_dir, self.ctx, "رسالة قبل الفتح")
        out = run_node(self, FIFTY_SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["sent"], 50, json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["colleaguePosted"], 200, json.dumps(out, ensure_ascii=False))
        self.assertTrue(out["colleague"], json.dumps(out, ensure_ascii=False))


@needs_browser
class TestThePointerAfterSending(APICase):
    """P2: المؤشر يتحرك من نتيجة الجلب وحدها — رسالة الزميل التي وصلت قبل رسالتي لا تُقفز ولا تُعلَّم مقروءة."""

    def setUp(self):
        super().setUp()
        cat.create_item(self.db, self.ctx, {"name_en": "Amoxicillin 500mg 20 cap",
                                            "name_ar": "اموكسيسيلين ٥٠٠", "pack_size": 3,
                                            "public_price": 9000})

    def test_a_colleagues_message_that_arrived_before_my_send_is_not_skipped(self):
        out = run_node(self, POINTER_SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["colleaguePosted"], 200, json.dumps(out, ensure_ascii=False))
        self.assertTrue(out["mine"])
        self.assertTrue(out["colleague"], json.dumps(out, ensure_ascii=False))
        self.assertIn("رسالة الزميل قبل رسالتي", out["apiItems"])      # السيرفر يحملها، والواجهة هي التي أسقطتها
        # and in the server's own order: his came first, so it is drawn above mine, not under it
        self.assertEqual(out["shown"], out["apiItems"], json.dumps(out, ensure_ascii=False))


class TestTheQuantityInBoxes(Base):
    """الجولة الرابعة (كودكس، 21/12): الكارت يسأل بالعلبة. ما كُتب بغير العلبة يُحوَّل بعدد الوحدات في العلبة،
    ولا كمية إن لم يخرج التحويل صحيحًا أو لم تكن الوحدة وحدة العلبة نفسها."""

    # (ما كُتب في الرسالة، عدد الوحدات في العلبة، وحدة العلبة، الكمية المتوقعة)
    CASES = [
        ("اموكسيسيلين ٣", 3, "شريط", None),             # رقم بلا وحدة داخل الاسم: ليس كمية
        ("محتاجين عدد ٣", 3, "شريط", 3),                # «عدد ٣» بلا وحدة: علب
        ("اموكسيسيلين ٣ علب", 3, "شريط", 3),            # علبة
        ("اموكسيسيلين علبتين", 3, "شريط", 2),           # علبتين
        ("اموكسيسيلين ٣ علب", 20, "قرص", 3),            # العلبة نفسها: لا قسمة
        ("اموكسيسيلين ٣ شرايط", 3, "شريط", 1),          # P1: ثلاث شرايط وعلبتها ثلاث شرايط = علبة
        ("اموكسيسيلين ٦ شرايط", 3, "شريط", 2),          # ست شرايط = علبتان
        ("اموكسيسيلين ٣ شرايط", 2, "شريط", None),       # ٣ ÷ ٢ ليست صحيحة
        ("اموكسيسيلين ٣ شرايط", 20, "قرص", None),       # الوحدة ليست وحدة العلبة: لا نعرف كم شريطًا فيها
        ("اموكسيسيلين ٤٠ قرص", 20, "قرص", 2),           # تحويل صحيح
        ("اموكسيسيلين ١٢ كيس", 12, "كيس", 1),
        ("اموكسيسيلين ١٢ كيس", 10, "كيس", None),
        ("اموكسيسيلين ١٠ أمبول", 5, "أمبول", 2),
        ("اموكسيسيلين ٣ أمبول", 5, "أمبول", None),
        ("اموكسيسيلين شريط", 3, "شريط", None),          # بلا رقم: لا كمية
        ("اموكسيسيلين نص علبة", 3, "شريط", None),       # كسر
        ("اموكسيسيلين ونص", 3, "شريط", None),
        ("اموكسيسيلين إلا ربع", 3, "شريط", None),
        ("اموكسيسيلين 1.5 علبة", 3, "شريط", None),
        ("اموكسيسيلين ١٫٥ علبة", 3, "شريط", None),
        ("اموكسيسيلين ٢ علبة", None, "unit", 2),        # بلا مقاس: العلبة كما هي
        # الكرتونة والدستة أكبر من العلبة، وعدد العلب فيها مش مسجّل: لا كمية بدل كمية ×١٢ غلط
        ("اموكسيسيلين ٣ كراتين", 12, "كيس", None),
        ("اموكسيسيلين كرتونتين", 12, "كيس", None),
        ("اموكسيسيلين دستة", 12, "كيس", None),
        ("اموكسيسيلين ٢ دستة", 12, "كيس", None),
        # أرقام بالكلام: ثلاث كانت ناقصة من القائمة
        ("اموكسيسيلين ثلاث شرايط", 3, "شريط", 1),
        ("اموكسيسيلين ثلاثة علب", 3, "شريط", 3),
        ("اموكسيسيلين تلات علب", 3, "شريط", 3),
        ("اموكسيسيلين اربعين قرص", 20, "قرص", 2),
        ("اموكسيسيلين ستين قرص", 20, "قرص", 3),
        ("اموكسيسيلين مية علبة", 20, "قرص", 100),
        ("اموكسيسيلين ميتين قرص", 20, "قرص", 10),
    ]

    def test_the_quantity_table(self):
        for text, pack, unit, want in self.CASES:
            with self.subTest(text=text, pack=pack, unit=unit):
                self.assertEqual(assist.quantity(text, pack, unit), want)

    def test_every_number_word_reads_as_its_number(self):
        """كل كلمة عدد في الجدول تُقرأ رقمها: الجدول كله مثبّت، فالفقرة الجاية تبان من الاختبار مش من الشارع."""
        for word, n in sorted(assist._NUMBER_WORDS.items(), key=lambda kv: (kv[1], kv[0])):
            with self.subTest(word=word):
                self.assertEqual(assist.quantity(f"اموكسيسيلين {word} علبة", 3, "شريط"), n)

    def test_the_box_of_the_item_is_what_converts(self):
        # نفس الرسالة على علبتين مختلفتين: ٣ شرايط = علبة واحدة حين العلبة ٣ شرايط، ولا كمية حين العلبة ٢٠ قرصًا
        self.assertEqual(assist.quantity("كلافوكس ٣ شرايط", 3, "شريط"), 1)
        self.assertIsNone(assist.quantity("كلافوكس ٣ شرايط", 20, "قرص"))

    def test_a_box_that_does_not_divide_gives_no_quantity(self):
        self.assertIsNone(assist.quantity("اوجمنتين ٣ شرايط", 20, "قرص"))   # شريط في علبة أقراص: لا نعرف كم فيه
        self.assertIsNone(assist.quantity("اوجمنتين ٣ شرايط", 2, "شريط"))   # ٣ ÷ ٢ ليست علبة كاملة


class TestTheRefreshCursor(Base):
    """P2: مع `after` تُقرأ الرسائل تصاعديًا من المؤشر، فما زاد عن الصفحة ينتظر الدورة القادمة ولا يُقفز فوقه."""

    def _messages(self, n: int) -> list[str]:
        ids = []
        base = datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc)
        with self.db.transaction():
            for i in range(n):
                mid = new_id()
                self.db.execute("INSERT INTO shortage_book_messages (id, org_id, user_id, body, created_at)"
                                " VALUES (?,?,?,?,?)",
                                (mid, self.ctx.org_id, self.aid, f"رسالة {i}",
                                 (base + timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")))
                ids.append(mid)
        return ids

    def test_more_than_a_page_between_polls_skips_nothing(self):
        ids = self._messages(60)
        seen, cursor = [ids[0]], ids[0]
        for _ in range(5):                                        # نفس ما تفعله الشاشة: صفحة كل دورة من المؤشر
            rows = book.listing(self.db, self.ctx, 50, cursor, chat=False)
            if not rows:
                break
            seen += [r["id"] for r in rows]
            cursor = rows[-1]["id"]
        self.assertEqual(seen, ids)                               # ٦٠ رسالة، كلها بالترتيب، ولا واحدة سقطت

    def test_the_first_page_after_a_cursor_is_the_oldest_of_what_arrived(self):
        ids = self._messages(60)
        rows = book.listing(self.db, self.ctx, 50, ids[0])
        self.assertEqual([r["id"] for r in rows], ids[1:51])       # الأقدم بعد المؤشر، لا الأحدث


class TestTwoMessagesInOneMillisecond(Base):
    """P1: رسالتان في نفس المللي ثانية، ومعرّف المكتوبة ثانيًا يسبق معرّف الأولى في الترتيب. الترتيب
    بـrowid (ترتيب الإدخال)، فقراءة الأولى لا تُقرئ الثانية، ولو أن المعرّف يوحي بغير ذلك."""

    def setUp(self):
        super().setUp()
        self.open_chat()
        self.ts = "2026-12-21T10:00:00.000000Z"
        small, big = sorted([new_id(), new_id()])
        self.first, self.second = big, small     # المكتوبة أولًا معرّفها الأكبر: (created_at, id) يقرأها كالأحدث
        with self.db.transaction():
            for mid in (self.first, self.second):
                self.db.execute("INSERT INTO shortage_book_messages (id, org_id, user_id, body, created_at)"
                                " VALUES (?,?,?,?,?)", (mid, self.ctx.org_id, self.aid, mid, self.ts))

    def test_the_second_message_is_still_unread_after_opening_the_first(self):
        self.assertEqual(book.unread(self.db, self.ctx), 2)
        book.seen(self.db, self.ctx, self.first)
        # بالترتيب (created_at, id) كان العدّاد يقرأ صفرًا هنا: معرّف الأولى أكبر، فالثانية تبدو مقروءة
        self.assertEqual(book.unread(self.db, self.ctx), 1)
        book.seen(self.db, self.ctx, self.second)
        self.assertEqual(book.unread(self.db, self.ctx), 0)

    def test_a_last_seen_message_that_is_gone_leaves_everything_unread(self):
        book.seen(self.db, self.ctx, self.second)
        with self.db.transaction():
            self.db.execute("DELETE FROM shortage_book_messages WHERE id=?", (self.second,))
        self.assertEqual(book.unread(self.db, self.ctx), 1)


OLDER_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; globalThis.__sbk = out;
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbkOpen');
  await p.locator('#sbkOpen').click();
  await p.waitForSelector('.sbk-chat-list');
  await p.waitForTimeout(400);
  out.first = await p.evaluate(() => document.querySelectorAll('[data-sbk-list] [data-id]').length);  // أحدث ٥٠
  out.anchor = await p.evaluate(() => {
    const list = document.querySelector('[data-sbk-list]');
    list.scrollTop = 0;
    const a = list.querySelector('[data-id]');
    return { id: a.dataset.id, top: a.getBoundingClientRect().top - list.getBoundingClientRect().top };
  });
  await p.locator('[data-sbk-older]').click();
  out.grew = await p.waitForFunction(() => document.querySelectorAll('[data-sbk-list] [data-id]').length === 60)
    .then(() => true).catch(() => false);
  Object.assign(out, await p.evaluate((id) => {
    const list = document.querySelector('[data-sbk-list]');
    const rows = [...list.querySelectorAll('[data-id]')];
    const n = list.querySelector(`[data-id="${CSS.escape(id)}"]`);
    const firstText = rows[0].querySelector('.sbk-text');
    return { topAfter: n ? n.getBoundingClientRect().top - list.getBoundingClientRect().top : null,
             total: rows.length, unique: new Set(rows.map((r) => r.dataset.id)).size,
             oldest: firstText ? firstText.textContent : '' };
  }, out.anchor.id));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => {
  console.error('STEP FAILED: ' + (e && e.message));
  console.error('PARTIAL: ' + JSON.stringify(globalThis.__sbk || {}));
  process.exit(1);
});
"""


@needs_browser
class TestTheOlderMessagesInABrowser(Base):
    """P2: زر «رسايل أقدم» يجلب ما قبل أول رسالة على الشاشة، يضيفه فوقها، ولا يكرّر ما هو مرسوم،
    والقارئ يبقى مكانه."""

    def test_the_older_page_arrives_above_without_duplicates(self):
        base = datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc)
        with self.db.transaction():
            for i in range(60):
                self.db.execute("INSERT INTO shortage_book_messages (id, org_id, user_id, body, created_at)"
                                " VALUES (?,?,?,?,?)",
                                (new_id(), self.ctx.org_id, self.aid, f"رسالة {i}",
                                 (base + timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")))
        out = run_node(self, OLDER_SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["first"], 50, json.dumps(out, ensure_ascii=False))
        self.assertTrue(out["grew"], json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["total"], 60, json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["unique"], 60, json.dumps(out, ensure_ascii=False))   # ولا واحدة مرسومة مرتين
        self.assertEqual(out["oldest"], "رسالة 0", json.dumps(out, ensure_ascii=False))
        self.assertLessEqual(abs(out["topAfter"] - out["anchor"]["top"]), 2, json.dumps(out, ensure_ascii=False))


DOUBLE_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; globalThis.__sbk = out;
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbkOpen');
  await p.locator('#sbkOpen').click();
  await p.waitForSelector('.sbk-chat-list');
  await p.waitForTimeout(300);
  // ردّ الإرسال يتأخر ١٣ ثانية، والرسالة تُكتب على السيرفر فورًا: دورة الجلب (١٠ ثوانٍ) ترسمها أولًا،
  // ثم يصل ردّ الإرسال — فقاعة واحدة لا اثنتان
  await p.route('**/api/shortage-book', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const res = await route.fetch();
    const body = await res.text();
    await new Promise((r) => setTimeout(r, 13000));
    await route.fulfill({ response: res, body });
  });
  const text = 'رسالة جت مرتين؟';
  const t0 = Date.now();
  await p.locator('[data-sbk-text]').fill(text);
  await p.locator('[data-sbk-send]').click();
  out.drawn = await p.waitForFunction((t) => [...document.querySelectorAll('.sbk-text')].some((n) => n.textContent === t), text)
    .then(() => true).catch(() => false);
  await p.locator('[data-sbk-text]').fill('مسودة اتكتبت والردّ لسه في الطريق');   // before the first answer is back
  await p.waitForTimeout(Math.max(0, 16000 - (Date.now() - t0)));    // ردّ الإرسال يصل بعد الجلب
  out.draft = await p.evaluate(() => document.querySelector('[data-sbk-text]').value);
  out.bubbles = await p.evaluate((t) => [...document.querySelectorAll('.sbk-text')].filter((n) => n.textContent === t).length, text);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => {
  console.error('STEP FAILED: ' + (e && e.message));
  console.error('PARTIAL: ' + JSON.stringify(globalThis.__sbk || {}));
  process.exit(1);
});
"""


@needs_browser
class TestTheSecondBubbleInABrowser(APICase):
    """P2: الجلب الدوري قد يرسم الرسالة قبل وصول ردّ الإرسال — تُستبدل فقاعتها، ولا تُضاف فقاعة ثانية."""

    def test_a_message_the_poll_drew_first_is_not_drawn_twice(self):
        out = run_node(self, DOUBLE_SCRIPT, "owner", OWNER_PW)
        self.assertTrue(out["drawn"], json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["bubbles"], 1, json.dumps(out, ensure_ascii=False))
        # what he typed while the answer was on its way was never sent: the answer must not wipe it
        self.assertEqual(out["draft"], "مسودة اتكتبت والردّ لسه في الطريق", json.dumps(out, ensure_ascii=False))


class TestOneCursorOnly(Base):
    """P3: بعد وقبل معًا مؤشران متناقضان. الطلب يُرفض، ولا يصمت `before` فيظن المُنادي أنه قرأ صفحة للوراء."""

    def test_a_call_with_both_cursors_is_refused(self):
        first = book.post(self.db, self.up, self.a, "اول رسالة")
        second = book.post(self.db, self.up, self.a, "تاني رسالة")
        with self.assertRaises(ValidationFailed) as err:
            book.listing(self.db, self.ctx, 50, after=first["id"], before=second["id"])
        self.assertIn("المؤشر واحد", str(err.exception))
        self.assertEqual(book.listing(self.db, self.ctx, 50, after=first["id"])[0]["id"], second["id"])
        self.assertEqual(book.listing(self.db, self.ctx, 50, before=second["id"])[0]["id"], first["id"])


LOST_RESPONSE_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, mode] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; globalThis.__sbk = out;
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbkOpen');
  await p.locator('#sbkOpen').click();
  await p.waitForSelector('.sbk-chat-list');
  await p.waitForTimeout(300);
  // أول إرسال: يصل السيرفر وتُكتب الرسالة، والردّ يضيع في الطريق (الشبكة قطعت)
  let dropped = false;
  await p.route('**/api/shortage-book', async (route) => {
    if (route.request().method() !== 'POST' || dropped) return route.continue();
    dropped = true;
    await route.fetch();                    // الرسالة تُكتب على السيرفر
    return route.fulfill({ status: 503, contentType: 'text/plain', body: 'gateway timeout' });   // والردّ يضيع
  });
  await p.locator('[data-sbk-text]').fill('نص اول ضاع ردّه');
  await p.locator('[data-sbk-send]').click();
  out.unsent = await p.waitForFunction(() => !document.querySelector('[data-sbk-unsent]').hidden)
    .then(() => true).catch(() => false);
  if (mode === 'retry') {
    // إعادة الإرسال بلا تعديل: نفس المفتاح، فلا تُكتب الرسالة مرتين
    await p.locator('[data-sbk-retry]').click();
    out.second = await p.waitForFunction(() => [...document.querySelectorAll('.sbk-text')]
      .some((n) => n.textContent === 'نص اول ضاع ردّه'), null, { timeout: 15000 }).then(() => true).catch(() => false);
    out.bubbles = await p.evaluate(() => [...document.querySelectorAll('.sbk-text')]
      .filter((n) => n.textContent === 'نص اول ضاع ردّه').length);
  } else {
    // الكاشير عدّل النص: دي رسالة تانية، ولازم تتبعت بمفتاح جديد
    await p.locator('[data-sbk-text]').fill('نص معدّل بعد الانقطاع');
    await p.locator('[data-sbk-send]').click();
    out.second = await p.waitForFunction(() => [...document.querySelectorAll('.sbk-text')]
      .some((n) => n.textContent === 'نص معدّل بعد الانقطاع'), null, { timeout: 15000 }).then(() => true).catch(() => false);
  }
  out.toast = await p.evaluate(() => {
    const t = document.querySelector('#toast');
    return t && !t.hidden ? t.textContent : '';
  });
  out.stored = await p.evaluate(async () => {
    const r = await (await fetch('/api/shortage-book?limit=50')).json();
    return (r.items || []).map((m) => m.body);
  });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => {
  console.error('STEP FAILED: ' + (e && e.message));
  console.error('PARTIAL: ' + JSON.stringify(globalThis.__sbk || {}));
  process.exit(1);
});
"""


@needs_browser
class TestTheLostSendResponseInABrowser(APICase):
    """P2: ردّ الإرسال يضيع والكاشير يعدّل النص. الرسالة الجديدة تُرسل مرة واحدة بمفتاح جديد، ولا يقفلها
    المفتاح القديم (السيرفر يرفض المفتاح الواحد بمحتوى مختلف). وإعادة الإرسال بلا تعديل تبقى بنفس المفتاح."""

    def test_an_edited_message_after_a_lost_response_is_sent_once(self):
        out = run_node(self, LOST_RESPONSE_SCRIPT, "owner", OWNER_PW, "edit")
        self.assertTrue(out["unsent"], json.dumps(out, ensure_ascii=False))
        self.assertTrue(out["second"], json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["stored"].count("نص اول ضاع ردّه"), 1, json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["stored"].count("نص معدّل بعد الانقطاع"), 1, json.dumps(out, ensure_ascii=False))

    def test_the_retry_without_editing_keeps_the_key_and_does_not_double(self):
        """الحرس: إعادة الإرسال بنفس النص تُعيد المفتاح نفسه، فالرسالة تبقى واحدة (ردّ ضائع لا يكتب مرتين)."""
        out = run_node(self, LOST_RESPONSE_SCRIPT, "owner", OWNER_PW, "retry")
        self.assertTrue(out["unsent"], json.dumps(out, ensure_ascii=False))
        self.assertTrue(out["second"], json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["bubbles"], 1, json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["stored"].count("نص اول ضاع ردّه"), 1, json.dumps(out, ensure_ascii=False))

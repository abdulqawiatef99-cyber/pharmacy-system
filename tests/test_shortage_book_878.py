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

from app.catalog import service as cat
from app.core.errors import Conflict
from app.core.messages import MESSAGES
from app.procurement import shortage_assist as assist
from app.procurement import shortage_book as book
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
        self.assertEqual(assist.quantity("اطلب 12 كيس"), 12)
        self.assertEqual(assist.quantity("علبتين اوجمنتين"), 2)
        self.assertIsNone(assist.quantity("اموكسيسيلين ٥٠٠"))      # تركيز، مش كمية

    def test_the_card_offers_the_item_with_no_quantity(self):
        self.open_chat()
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين 1.5 علبة")
        self.assertEqual(len(m["suggestions"]), 1)
        self.assertEqual(m["suggestions"][0]["item_id"], self.amox)
        self.assertIsNone(m["suggestions"][0]["qty"])

    def test_accepting_the_card_saves_no_quantity(self):
        self.open_chat()
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين ١٫٥ علبة")
        book.suggestion_decide(self.db, self.ctx, m["id"], m["suggestions"][0]["id"], "accepted")
        row = [x for x in sup.shortages(self.db, self.ctx) if x["id"] == self.amox][0]
        self.assertIsNone(row["asked_qty"])                       # لا ١٥ ولا ١٫٥: بلا كمية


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
  await p.waitForSelector('.sbk-sugg .sbk-accept', { timeout: 15000 });
  await p.locator('.sbk-sugg .sbk-accept').first().click();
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

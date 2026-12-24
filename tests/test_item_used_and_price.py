"""بند 22 و23 من كلام المالك 06/12/2026 الساعة 22:23، على أساس c1ca8145:

- «في الأصناف والمشتريات، الأكواد المستخدمة المفروض تظهر بلون أخضر، والمفروض يكون في تمييز للأكواد المستخدمة.»
  «مستخدم» = له رصيد، أو له حركة بيع، أو حركة شراء (تعريف المالك، لأن شاشات إي ستوك ووثائقها في المستودع ما
  فيها تعريف مكتوب للأكواد الملوّنة). الحركة الوحيدة في دفتر المخزون هي اللي بتعلّم الصنف (items.ever_used).
- «إنشاء صنف جديد: إزاي كارت الصنف يتحفظ من غير مثلًا إضافة سعر الجمهور؟» — السعر إجباري عند الإنشاء،
  والاستثناء صريح: خدمة، أو علامة «الصنف بدون سعر» بيد الشخص، أو مصدر سعره جاي مع مستنده.
"""
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from app.catalog import service as cat
from app.core import people
from app.core.errors import Forbidden, ValidationFailed
from app.core.permissions import DEFAULT_ROLES, PERMISSIONS
from app.inventory import service as inv
from app.purchasing.service import Purchasing
from app.reports.item_health import item_health
from tests.fixtures.make_invoices import excel_invoice
from tests.helpers import DBTestCase, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase

ROOT = Path(__file__).resolve().parents[1]


class NewItemPrice(DBTestCase):
    """The rule at its one place: catalog.create_item(price_required=True) — what the person's screen sends."""

    def make(self, **item):
        return cat.create_item(self.db, self.ctx, item, price_required=True)

    def test_an_item_with_no_price_is_refused(self):
        # v7: a name that is not a look-alike of a seeded item, so the refusal measured here is the price's —
        # the duplicate answer now comes first (it is a permission, and permissions precede the price rule)
        with self.assertRaises(ValidationFailed) as e:
            self.make(name_en="Synthomol 500mg 24 tab", pack_size=2)
        self.assertEqual(e.exception.code, "price_required")
        self.assertIn("سعر الجمهور", str(e.exception))
        self.assertEqual(self.db.one("SELECT count(*) n FROM items WHERE org_id=?",
                                     (self.ctx.org_id,))["n"], 0)      # nothing half saved

    def test_a_zero_price_is_a_price_the_person_typed(self):
        # owner 14:35 (before this request): an item sold free is saved with zero and the screen warns. Untouched.
        item = cat.get_item(self.db, self.ctx, self.make(name_en="Sample 500mg 1 tab", public_price=0))
        self.assertEqual(item["public_price"], 0)
        self.assertEqual(item["no_price"], 0)

    def test_a_service_may_be_saved_with_no_price(self):
        item = cat.get_item(self.db, self.ctx, self.make(name_en="Delivery", is_service=1))
        self.assertIsNone(item["public_price"])
        self.assertTrue(item["is_service"])

    def test_the_persons_own_no_price_choice_is_saved_and_kept(self):
        item = cat.get_item(self.db, self.ctx, self.make(name_en="Gift bag", no_price=1))
        self.assertIsNone(item["public_price"])
        self.assertEqual(item["no_price"], 1)

    def test_no_price_together_with_a_price_is_refused(self):
        with self.assertRaises(ValidationFailed) as e:
            self.make(name_en="Panadol 500mg 24 tab", public_price=4000, no_price=1)
        self.assertEqual(e.exception.code, "no_price_with_price")

    def test_the_e_stock_import_is_not_stopped_by_the_rule(self):
        item = cat.get_item(self.db, self.ctx,
                            cat.create_item(self.db, self.ctx, {"name_en": "Imported 500mg 20 tab"},
                                            source="import"))
        self.assertIsNone(item["public_price"])

    def test_an_item_whose_price_comes_with_its_invoice_is_not_stopped(self):
        item = cat.get_item(self.db, self.ctx,
                            cat.create_item(self.db, self.ctx, {"name_en": "From invoice 500mg 20 tab"},
                                            source="purchase_invoice"))
        self.assertIsNone(item["public_price"])

    def test_an_edit_cannot_set_a_price_and_the_no_price_tick_together(self):
        # review of 0059: the edit used to drop one of them in silence; it is refused, like a new item
        iid = self.make(name_en="Panadol 500mg 24 tab", public_price=4000)
        with self.assertRaises(ValidationFailed) as e:
            cat.update_item(self.db, self.ctx, iid, {"no_price": 1})
        self.assertEqual(e.exception.code, "no_price_with_price")
        self.assertEqual(cat.get_item(self.db, self.ctx, iid)["public_price"], 4000)

    def test_a_price_given_later_clears_the_no_price_mark(self):
        iid = self.make(name_en="Gift bag", no_price=1)
        cat.update_item(self.db, self.ctx, iid, {"public_price": 1500})
        item = cat.get_item(self.db, self.ctx, iid)
        self.assertEqual((item["public_price"], item["no_price"]), (1500, 0))


class NewItemPriceApi(APICase):
    """The person's door: POST /api/items — both screens in the program go through it."""

    def post(self, **body):
        self.http_login()
        return self.c.post("/api/items", json=body, headers=H)

    def test_the_items_screen_is_refused_without_a_price(self):
        r = self.post(item={"name_en": "Synthomol 500mg 24 tab", "pack_size": 2})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "price_required")
        self.assertIn("سعر الجمهور", r.json()["error"]["message"])

    def test_a_priced_item_is_saved(self):
        r = self.post(item={"name_en": "Synthomol 500mg 24 tab", "pack_size": 2, "public_price": 5500})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["public_price"], 5500)

    def test_the_card_inside_a_purchase_invoice_needs_a_price_too(self):
        # main agent 06/12/2026 22:39: the walk found the same defect from inside the invoice. The same door, the
        # same rule: no exception just because the card was opened on a purchase invoice.
        self.http_login()
        inv = self.c.post("/api/purchases", json={"invoice_no": "B-59"}, headers=H)
        self.assertEqual(inv.status_code, 201, inv.text)
        inv_id = inv.json().get("id") or inv.json()["invoice"]["id"]
        r = self.c.post("/api/items", json={"item": {"name_en": "Synthomol 500mg 24 tab", "pack_size": 2},
                                            "from_invoice": inv_id}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "price_required")
        # the way out is the same tick, and it is still one screen and one save
        r = self.c.post("/api/items", json={"item": {"name_en": "Synthomol 500mg 24 tab", "pack_size": 2,
                                                     "no_price": True}, "from_invoice": inv_id}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        self.assertIsNone(r.json()["public_price"])
        self.assertEqual(r.json()["no_price"], 1)


class MarkReachesTheScreen(APICase):
    """Review of 0059 v3, claim 1: «search_items لازم ترجّع ever_used، وإلا المؤشر الأخضر عمره ما يوصل الشاشة».
    The mark has to survive the whole way to the browser — the search row, then the answer of /api/items, which
    is what the items list and the card inside a purchase invoice read. Checked here over HTTP, not on the
    service alone."""

    def test_the_items_list_answer_carries_the_mark(self):
        self.http_login()
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "M1", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=2, batch_id=batch,
                              movement_type="purchase")
        fresh = cat.create_item(self.db, self.ctx, {"name_en": "Fresh 500mg 24 tab", "public_price": 1000},
                                price_required=True)
        # the items screen: an empty box, 100 rows
        r = self.c.get("/api/items", params={"q": "", "limit": 100, "meta": 1}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        rows = {row["id"]: row for row in r.json()["items"]}
        self.assertEqual(rows[self.pan]["ever_used"], 1)
        self.assertEqual(rows[fresh]["ever_used"], 0)

    def test_the_item_search_inside_a_purchase_invoice_carries_it_too(self):
        self.http_login()
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "M2", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=1, batch_id=batch,
                              movement_type="purchase")
        r = self.c.get("/api/items", params={"q": "Panadol", "limit": 8}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        rows = {row["id"]: row for row in r.json()}       # without meta the answer is the rows themselves
        self.assertEqual(rows[self.pan]["ever_used"], 1)


class CreateCardSendsNoZeroPrice(APICase):
    """Review of 0059 v3, claim 2: «علامة no_price عند الإنشاء ممكن تبعت سعر 0 ويترفض». The card reads a field
    only when it is not disabled, and an empty box becomes null, not zero — so the ticked path sends no price at
    all, and the empty path is refused by name. Checked on the card's own code and at the door it posts to."""

    def js(self):
        return (ROOT / "app/web/app.js").read_text(encoding="utf-8")

    def test_the_card_does_not_read_a_disabled_box(self):
        src = self.js()
        self.assertIn('const f = form, v = (n) => f[n] && !f[n].disabled ? f[n].value.trim() : undefined;', src)
        self.assertIn('const toPiasters = (v) => (v === "" || v == null ? null : ', src)   # empty is null, not 0
        self.assertIn('if (v("public_price") !== undefined) data.public_price = toPiasters(v("public_price"));', src)

    def test_the_ticked_path_saves_no_price_at_all(self):
        self.http_login()
        r = self.c.post("/api/items", json={"item": {"name_en": "Ticked 500mg 24 tab", "pack_size": 2,
                                                     "no_price": True}}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        self.assertIsNone(r.json()["public_price"])
        self.assertEqual(r.json()["no_price"], 1)

    def test_an_empty_box_is_refused_and_never_saved_as_zero(self):
        self.http_login()
        r = self.c.post("/api/items", json={"item": {"name_en": "Empty 500mg 24 tab", "pack_size": 2,
                                                     "public_price": None}}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "price_required")
        self.assertEqual(self.db.one("SELECT count(*) n FROM items WHERE org_id=? AND public_price=0",
                                     (self.ctx.org_id,))["n"], 0)


class UsedMark(DBTestCase):
    """items.ever_used: set by the first stock movement, read back with the search, shown green."""

    def item(self, name="Panadol 500mg 24 tab"):
        return cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 2, "public_price": 4000})

    def used(self, iid):
        return cat.get_item(self.db, self.ctx, iid)["ever_used"]

    def stock(self, iid, qty=10, kind="purchase"):
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, iid, "B1", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=iid, qty_delta=qty, batch_id=batch, movement_type=kind)

    def test_a_new_item_is_not_used(self):
        self.assertEqual(self.used(self.item()), 0)

    def test_a_purchase_marks_it_used(self):
        iid = self.item()
        self.stock(iid, 10, "purchase")
        self.assertEqual(self.used(iid), 1)

    def test_a_sale_marks_it_used(self):
        iid = self.item()
        self.stock(iid, 10, "purchase")
        self.stock(iid, -2, "sale")
        self.assertEqual(self.used(iid), 1)

    def test_it_stays_used_when_the_balance_goes_back_to_zero(self):
        iid = self.item()
        self.stock(iid, 10, "purchase")
        self.stock(iid, -10, "sale")
        self.assertEqual(self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE org_id=? AND item_id=?",
                                     (self.ctx.org_id, iid))["q"], 0)
        self.assertEqual(self.used(iid), 1)

    def test_the_search_answers_the_mark_with_the_item(self):
        used, fresh = self.item("Panadol 500mg 24 tab"), self.item("Panadol 500mg 12 tab")
        self.stock(used, 10)
        rows = {r["id"]: r for r in cat.search_items(self.db, self.ctx, "panadol", 20)}
        self.assertEqual(rows[used]["ever_used"], 1)
        self.assertEqual(rows[fresh]["ever_used"], 0)


class MigrationBackfill(DBTestCase):
    """0059 fills the mark for what the pharmacy already has: an item with movements or with a balance."""

    def test_the_backfill_marks_what_was_already_used(self):
        sold = cat.create_item(self.db, self.ctx, {"name_en": "Sold 500mg 24 tab", "public_price": 1000})
        untouched = cat.create_item(self.db, self.ctx, {"name_en": "Untouched 500mg 24 tab", "public_price": 1000})
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, sold, "B9", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=sold, qty_delta=6, batch_id=batch, movement_type="purchase")
        with self.db.transaction():
            self.db.execute("UPDATE items SET ever_used=0 WHERE org_id=?", (self.ctx.org_id,))  # as before 0059
        sql = (ROOT / "app/migrations/0059_item_used_and_price.sql").read_text(encoding="utf-8")
        for stmt in [s for s in sql.split(";") if s.strip() and not s.strip().startswith("--")]:
            if stmt.strip().upper().startswith("UPDATE"):
                with self.db.transaction():
                    self.db.execute(stmt)
        self.assertEqual(cat.get_item(self.db, self.ctx, sold)["ever_used"], 1)
        self.assertEqual(cat.get_item(self.db, self.ctx, untouched)["ever_used"], 0)


class PriceItLater(DBTestCase):
    """The repair path the third review of 0059 found blocked: an item saved with «بدون سعر» must be priceable
    from its card. The card sent the tick back on every edit, and the tick also locked the price box, so the item
    could never be priced again. Both are the card's own code, so both are checked here on the source."""

    def js(self):
        return (ROOT / "app/web/app.js").read_text(encoding="utf-8")

    def test_the_tick_does_not_lock_the_price_box_on_an_existing_item(self):
        src = self.js()
        # the card's own copy of it (the purchase dialog has a second one, and that one is always a new item)
        start = src.index('const priceIn = $("#priceIn"), noPriceIn = $("#noPriceIn");')
        start = src.index("const syncNoPrice = () => {", start)
        body = src[start:src.index("};", start)]
        self.assertIn("if (id) return;", body)          # creation only — fails on the v2 patch

    def test_the_edit_form_does_not_send_the_tick_back(self):
        src = self.js()
        self.assertIn("...(!id && f.no_price ? { no_price: f.no_price.checked } : {}),", src)   # fails on v2
        self.assertNotIn("no_price: f.no_price ? f.no_price.checked : false,", src)

    def test_a_ticked_item_takes_a_price_and_the_mark_clears(self):
        # the server side of the same path, end to end: create it the way the screen does, then price it the way
        # the card now does (a PATCH with the price and nothing else)
        iid = cat.create_item(self.db, self.ctx, {"name_en": "Gift bag", "no_price": True}, price_required=True)
        self.assertIsNone(cat.get_item(self.db, self.ctx, iid)["public_price"])
        cat.update_item(self.db, self.ctx, iid, {"public_price": 2500})
        item = cat.get_item(self.db, self.ctx, iid)
        self.assertEqual((item["public_price"], item["no_price"]), (2500, 0))

    def test_a_service_item_still_takes_a_price_the_same_way(self):
        iid = cat.create_item(self.db, self.ctx, {"name_en": "Blood pressure check", "is_service": 1},
                              price_required=True)
        cat.update_item(self.db, self.ctx, iid, {"public_price": 1500})
        self.assertEqual(cat.get_item(self.db, self.ctx, iid)["public_price"], 1500)


class Screens(DBTestCase):
    """The two screens the owner named, and the English key he asked for."""

    def test_the_items_list_shows_the_used_code_green_and_a_legend(self):
        js = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
        css = (ROOT / "app/web/app.css").read_text(encoding="utf-8")
        en = (ROOT / "app/web/i18n-en.js").read_text(encoding="utf-8")
        self.assertIn("it.ever_used", js)
        self.assertIn('class="icode${it.ever_used ? " used" : ""}"', js)
        self.assertIn(".icode.used { color: var(--ok);", css)
        # review of 0059: the key line says the unused codes are muted, so they are — the green has to differ
        self.assertIn(".icode { font-variant-numeric: tabular-nums; color: var(--muted); }", css)
        self.assertIn("الأكواد الخضراء", js)
        self.assertIn("Green codes are used items", en)

    def test_the_cashier_is_told_what_to_do_with_a_priceless_item(self):
        from app.core.messages import msg
        self.assertIn("بطاقة الصنف", msg("sale.lines_no_price"))
        sales = (ROOT / "app/sales/service.py").read_text(encoding="utf-8")
        # v6: the key is written out at its call site, never built at run time (test_rejection_messages).
        self.assertIn('raise Conflict(msg("sale.lines_no_price")', sales)
        self.assertIn('raise Conflict(msg("sale.lines_unavailable", names=', sales)          # and it names them (the testers' day, 23/12/2026)

    def test_the_purchase_item_search_shows_the_code(self):
        js = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
        self.assertIn("const resultLabel = (r) => `${r.code ? codeHtml(r)", js)


FUT = (date.today() + timedelta(days=700)).strftime("%m/%Y")

BROWSER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice, shotItems, shotPurchase] = process.argv.slice(1);
""" + LOGIN + r"""
  // a second page at twice the pixels, with the same login: the pictures in the report are for a person to read
  const page = await b.newContext({ storageState: await p.context().storageState(),
                                    deviceScaleFactor: 2, viewport: { width: 1440, height: 900 } });
  const v = await page.newPage();
  // the program page asks GitHub for updates; a fixed answer keeps the run off the network
  await v.route('**/api/system/update', (r) => r.request().method() === 'GET'
    ? r.fulfill({ json: { version: '1.0', installed: null, latest: null, channel: 'develop', available: false } }) : r.continue());
  const mark = () => {
    // the colour the theme means by --ok, resolved by the browser itself, so the test compares like with like
    const probe = document.createElement('span');
    probe.style.color = 'var(--ok)';
    document.body.appendChild(probe);
    const ok = getComputedStyle(probe).color;
    probe.remove();
    const out = { ok, rows: {} };
    for (const code of document.querySelectorAll('#itemsBody .icode, #qaRes .icode')) {
      const row = code.closest('tr, [data-qa]');
      out.rows[code.textContent.trim()] = {
        used: code.classList.contains('used'),
        color: getComputedStyle(code).color,
        title: code.getAttribute('title') || '',
        shown: !!(row && row.getClientRects().length),
      };
    }
    return out;
  };
  const skipTour = () => v.evaluate(() => document.querySelector('#tourBub [data-tour-go="skip"]')?.click());
  await v.goto(base + '/#/items');
  await v.waitForSelector('#itemsBody tr');
  await v.waitForTimeout(600);
  await skipTour();
  await v.waitForTimeout(300);
  const itemsScreen = await v.evaluate(mark);
  const legend = await v.evaluate(() => [...document.querySelectorAll('#app p')].map((x) => x.textContent.trim())
                                        .find((t) => t.includes('الأكواد الخضراء')) || '');
  await v.screenshot({ path: shotItems });
  await v.locator('#itTable').screenshot({ path: shotItems.replace(/\.png$/, '-zoom.png') });
  await v.goto(base + '/#/purchases/' + invoice);
  await v.waitForSelector('#qaQ');
  await v.fill('#qaQ', 'Brownex');
  await v.waitForSelector('#qaRes [data-qa]');
  await v.waitForTimeout(400);
  await skipTour();
  await v.waitForTimeout(300);
  const purchaseScreen = await v.evaluate(mark);
  await v.screenshot({ path: shotPurchase });
  await v.locator('#qaRes').screenshot({ path: shotPurchase.replace(/\.png$/, '-zoom.png') });
  console.log(JSON.stringify({ itemsScreen, purchaseScreen, legend }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TheGreenOnTheScreen(APICase):
    """بند 22 as the owner sees it: a real browser, the items screen and the item search inside a purchase
    invoice, and the colour the browser actually paints — not the source text. The used item is one that has a
    purchase movement; the fresh one has none."""

    def seed(self):
        """Three codes on the screen: one used (a purchase movement), one never used, and one born from a line on
        a purchase invoice and marked by its approval — the third door the owner asked about."""
        used = cat.create_item(self.db, self.ctx, {"name_en": "Brownex 500mg 24 tab", "code": "BR-500",
                                                   "public_price": 3000, "pack_size": 2}, price_required=True)
        fresh = cat.create_item(self.db, self.ctx, {"name_en": "Brownex 250mg 24 tab", "code": "BR-250",
                                                    "public_price": 2000, "pack_size": 2}, price_required=True)
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, used, "B1", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=used, qty_delta=6, batch_id=batch,
                              movement_type="purchase")
        self.http_login()
        born = self.item_from_a_purchase_line("Brownex 750mg 24 tab")
        r = self.c.patch(f"/api/items/{born}", json={"code": "BR-750"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return used, fresh, born

    def item_from_a_purchase_line(self, name):
        """An item that did not exist, born from a line on a purchase invoice and approved: the invoice moves its
        stock, and that is the only thing that marks it used."""
        data = excel_invoice([(name.upper(), 10, 0, 40, 20, 32, 320, "P1", FUT, None)])
        r = self.c.post("/api/purchases/import", headers=H,
                        files={"file": ("inv.xlsx", data, "application/octet-stream")})
        self.assertEqual(r.status_code, 201, r.text)
        d = r.json()
        inv_id, line = d["invoice"]["id"], d["lines"][0]
        r = self.c.post(f"/api/purchases/{inv_id}/lines/{line['id']}/new-item", headers=H,
                        json={"item": {"name_en": name, "pack_size": 2}, "version": d["invoice"]["version"]})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        line = body.get("line") or body
        item_id = line.get("item_id") or self.c.get(f"/api/purchases/{inv_id}", headers=H).json()["lines"][0]["item_id"]
        self.assertEqual(cat.get_item(self.db, self.ctx, item_id)["ever_used"], 0)   # not used until the stock moves
        version = self.c.get(f"/api/purchases/{inv_id}", headers=H).json()["invoice"]["version"]
        r = self.c.post(f"/api/purchases/{inv_id}/approve", headers=H, json={"version": version})
        self.assertEqual(r.status_code, 200, r.text)
        return item_id

    def test_the_used_code_is_green_and_the_fresh_one_is_not(self):
        used, fresh, born = self.seed()
        self.assertEqual(cat.get_item(self.db, self.ctx, born)["ever_used"], 1)      # marked by its invoice
        r = self.c.post("/api/purchases", json={"invoice_no": "B-59"}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        inv_id = r.json().get("id") or r.json()["invoice"]["id"]
        folder = Path(os.environ.get("PHARM_SHOT_DIR") or tempfile.mkdtemp(prefix="pharm-shot-"))
        shot_items, shot_purchase = folder / "0059-items-green.png", folder / "0059-purchase-search-green.png"
        out = run_node(self, BROWSER, "owner", "Owner-Pass-2026", inv_id, str(shot_items), str(shot_purchase))

        for where, screen in (("items screen", out["itemsScreen"]), ("purchase item search", out["purchaseScreen"])):
            rows = screen["rows"]
            for code in ("BR-500", "BR-250", "BR-750"):
                self.assertIn(code, rows, f"{where}: {code} is not on the screen")
            self.assertTrue(rows["BR-500"]["used"], f"{where}: the used code lost its mark")
            self.assertTrue(rows["BR-750"]["used"], f"{where}: the item born from a purchase line is not marked")
            self.assertFalse(rows["BR-250"]["used"], f"{where}: the fresh code took the mark")
            # what the browser paints, not what the stylesheet says
            for code in ("BR-500", "BR-750"):
                self.assertEqual(rows[code]["color"], screen["ok"], f"{where}: {code} is not the green")
                self.assertIn("مستخدم", rows[code]["title"])        # colour is never the only sign
            self.assertNotEqual(rows["BR-250"]["color"], rows["BR-500"]["color"],
                                f"{where}: the unused code is the same colour as the used one")
            self.assertEqual(rows["BR-250"]["title"], "")
        self.assertIn("الأكواد الخضراء", out["legend"])
        # the two pictures the report carries, from this run
        for shot in (shot_items, shot_purchase, folder / "0059-items-green-zoom.png",
                     folder / "0059-purchase-search-green-zoom.png"):
            self.assertTrue(shot.exists() and shot.stat().st_size > 10000, f"no screenshot at {shot}")


class NoPriceReport(DBTestCase):
    """«تقرير بالأصناف الموجودة من غير سعر جمهور» — the program's own list, and the deliberate ones are not in it."""

    def test_the_health_report_lists_every_item_with_no_price_including_the_marked(self):
        # 0059 v9 (owner 07/12/2026): the list is every item with no public price. The «بدون سعر» mark is the
        # owner's or a manager's own choice for a sample or a gift — it is shown in the row, never hidden from him.
        missing = cat.create_item(self.db, self.ctx, {"name_en": "Missing 500mg 24 tab"}, source="import")
        chosen = cat.create_item(self.db, self.ctx, {"name_en": "Chosen 500mg 24 tab", "no_price": 1},
                                 price_required=True)
        service = cat.create_item(self.db, self.ctx, {"name_en": "Delivery", "is_service": 1},
                                  price_required=True)
        rep = item_health(self.db, self.ctx)
        rows = {r["item_id"]: r for r in rep["rows"] if r["key"] == "no_public_price"}
        self.assertIn(missing, rows)
        self.assertIn(chosen, rows)                     # fails on v8: the marked item was left out
        self.assertIn("معلَّم «بدون سعر»", rows[chosen]["text"])
        self.assertNotIn(service, rows)
        self.assertEqual(rep["no_price_by_choice"], 1)

    def test_the_generic_unit_is_caught_in_both_spellings(self):
        # the item card saves the Arabic «وحدة» when the box is left alone; the database default is 'unit'.
        # Both are the same generic unit (review of 0059: only 'unit' was caught).
        from app.inventory import service as inv
        ids = {}
        for name, unit in (("Arabic unit 500mg 24 tab", "وحدة"), ("English unit 500mg 24 tab", "unit")):
            iid = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 1000,
                                                      "base_unit_name": unit}, price_required=True)
            with self.db.transaction():
                batch = inv.get_or_create_batch(self.db, self.ctx, iid, "G1", "2030-01-01")
                inv.post_movement(self.db, self.ctx, item_id=iid, qty_delta=2, batch_id=batch,
                                  movement_type="purchase")
            ids[name] = iid
        rows = {r["item_id"] for r in item_health(self.db, self.ctx)["rows"] if r["key"] == "no_unit"}
        self.assertEqual(set(ids.values()), rows & set(ids.values()))

    def test_a_working_item_with_the_generic_unit_is_listed(self):
        iid = cat.create_item(self.db, self.ctx, {"name_en": "Unitless 500mg 24 tab", "public_price": 1000},
                              price_required=True)
        with self.db.transaction():
            from app.inventory import service as inv
            batch = inv.get_or_create_batch(self.db, self.ctx, iid, "U1", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=iid, qty_delta=3, batch_id=batch, movement_type="purchase")
        rows = [r for r in item_health(self.db, self.ctx)["rows"] if r["key"] == "no_unit"]
        self.assertIn(iid, {r["item_id"] for r in rows})


class ThePriceIsRequiredOfEveryRole(DBTestCase):
    """Owner 07/12/2026: «السعر إجباري على الكل عند الإنشاء، بمن فيهم الصيدلي اللي مالوش items.price». A person
    who may not price is refused with the right they are missing (403, `catalog.price_permission_required`), so
    the answer says what to ask for; whoever may price but left the box empty gets the plain price refusal (422).
    The two named exceptions — a service, and a machine path whose price arrives with its document — still save
    an item with no price."""

    def pharmacist(self):
        return replace(self.ctx, role_code="pharmacist",
                       permissions=frozenset(DEFAULT_ROLES["pharmacist"][1]))


    def test_a_pharmacist_is_refused_and_told_which_right_is_missing(self):
        before = self.db.one("SELECT count(*) n FROM items WHERE org_id=?", (self.ctx.org_id,))["n"]
        with self.assertRaises(Forbidden) as e:
            cat.create_item(self.db, self.pharmacist(), {"name_en": "No price 500mg 24 tab", "pack_size": 2},
                            price_required=True)
        self.assertEqual(e.exception.code, "price_permission_required")
        self.assertEqual(e.exception.details["permission"], "items.price")
        self.assertIn("صلاحية تعديل السعر", str(e.exception))
        self.assertEqual(self.db.one("SELECT count(*) n FROM items WHERE org_id=?",
                                     (self.ctx.org_id,))["n"], before)      # nothing half saved

    def test_the_owner_is_refused_with_the_plain_price_answer(self):
        with self.assertRaises(ValidationFailed) as e:
            cat.create_item(self.db, self.ctx, {"name_en": "Owner no price 500mg 24 tab"}, price_required=True)
        self.assertEqual(e.exception.code, "price_required")

    def test_a_manager_who_may_price_gets_the_plain_answer_too(self):
        manager = replace(self.ctx, role_code="manager", permissions=frozenset(DEFAULT_ROLES["manager"][1]))
        with self.assertRaises(ValidationFailed) as e:
            cat.create_item(self.db, manager, {"name_en": "Manager no price 500mg 24 tab"}, price_required=True)
        self.assertEqual(e.exception.code, "price_required")

    def test_the_machine_paths_still_save_an_item_with_no_price(self):
        # the E-Stock import and an item built from a purchase line take their price from their document
        for source, name in (("import", "Imported 500mg 24 tab"), ("purchase_invoice", "From line 500mg 24 tab")):
            iid = cat.create_item(self.db, self.pharmacist(), {"name_en": name}, source=source, price_required=True)
            self.assertIsNone(cat.get_item(self.db, self.ctx, iid)["public_price"])

    def test_the_cards_do_not_light_up_a_price_box_the_person_cannot_use(self):
        src = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
        self.assertIn('const canPrice = ME.permissions.includes("items.price");', src)
        self.assertNotIn('ME.permissions.includes("items.price") || !id', src)     # fails on v5
        self.assertIn("محتاج صلاحية تعديل السعر", src)                              # the card says why


class TheGroupIsCheckedBeforeThePrice(APICase):
    """The same rule one level out: a section's own answer (unknown 404, a no-return one 403) comes before the
    price, so the person is told the true reason. The reviewer's case: 422 price_required where 403 was right."""

    def test_a_no_return_group_is_refused_before_the_price_is_asked(self):
        people.add_user(self.db, self.ctx, username="pharma-59", full_name="Synthetic Pharmacist",
                        password="Staff-Pass-2026", role_code="pharmacist")
        self.http_login("pharma-59", "Staff-Pass-2026")
        from app.db import new_id
        cid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO categories (id, org_id, name, no_return) VALUES (?,?,?,?)",
                            (cid, self.ctx.org_id, "Synthetic No-Return Group 59", 1))
        before = self.db.one("SELECT count(*) n FROM items WHERE org_id=?", (self.ctx.org_id,))["n"]
        r = self.c.post("/api/items", json={"item": {"name_en": "Synthomol 500mg 24 tab", "pack_size": 2},
                                            "category_id": cid}, headers=H)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["error"]["details"]["permission"], "items.no_return")
        self.assertEqual(self.db.one("SELECT count(*) n FROM items WHERE org_id=?",
                                     (self.ctx.org_id,))["n"], before)


class ThePurchaseLineIsAMachinePath(DBTestCase):
    """Review of 0059 v7: the purchase line is the automatic path whose price arrives with its document. A person
    who may not set prices links the line and the item is saved with no public price and no refusal — the price
    is the line's and is written on the item when the invoice is approved. On the service, not through a screen."""

    def pharmacist(self):
        return replace(self.ctx, role_code="pharmacist",
                       permissions=frozenset(DEFAULT_ROLES["pharmacist"][1]))

    def invoice(self, name, barcode):
        p = Purchasing(self.db)
        data = excel_invoice([(name, 2, 0, 50, 15, 42.5, 85, "S59", FUT, barcode)])
        return p, p.import_file(self.ctx, data, "x.xlsx")

    def test_a_pharmacist_links_a_line_and_the_item_is_saved_with_no_price(self):
        p, inv = self.invoice("Syntho0059 500mg 24 tab", "6221000000059")
        d = p.get(self.ctx, inv)
        saved = p.create_item_from_line(self.pharmacist(), inv, d["lines"][0]["id"], {"pack_size": 2},
                                        d["invoice"]["version"])
        item = cat.get_item(self.db, self.ctx, saved["lines"][0]["item_id"])
        self.assertIsNone(item["public_price"])        # no 403, no price: the line's price comes with approval
        self.assertEqual(item["no_price"], 0)          # not the deliberate tick either

    def test_the_owner_gets_the_lines_price_written_on_the_item(self):
        p, inv = self.invoice("Syntho0059 B 500mg 24 tab", "6221000000066")
        d = p.get(self.ctx, inv)
        saved = p.create_item_from_line(self.ctx, inv, d["lines"][0]["id"], {"pack_size": 2},
                                        d["invoice"]["version"])
        item = cat.get_item(self.db, self.ctx, saved["lines"][0]["item_id"])
        self.assertIsNotNone(item["public_price"])     # whoever may price gets the line's price right away


class TheNoPriceTickIsThePriceRight(DBTestCase):
    """Owner 07/12/2026, closed decision: the «الصنف بدون سعر» tick is a way to save an item with no public price,
    so it belongs to whoever may price. Anyone else asking for it is refused exactly like someone typing a price
    without the right (403, `items.price`); the owner and a manager keep it for a sample or a gift."""

    def pharmacist(self):
        return replace(self.ctx, role_code="pharmacist",
                       permissions=frozenset(DEFAULT_ROLES["pharmacist"][1]))

    def price_refusal(self):
        """The refusal a pharmacist gets for typing a public price — the tick must give exactly this one."""
        try:
            cat.create_item(self.db, self.pharmacist(), {"name_en": "Typed 500mg 24 tab", "public_price": 4000},
                            price_required=True)
        except Forbidden as e:
            return e
        self.fail("a pharmacist typed a price and was not refused")

    def test_a_pharmacist_asking_for_the_tick_is_refused_like_a_price(self):
        before = self.db.one("SELECT count(*) n FROM items WHERE org_id=?", (self.ctx.org_id,))["n"]
        with self.assertRaises(Forbidden) as e:
            cat.create_item(self.db, self.pharmacist(), {"name_en": "Sample 500mg 24 tab", "no_price": 1},
                            price_required=True)
        self.assertEqual(e.exception.details["permission"], "items.price")
        self.assertEqual(str(e.exception), str(self.price_refusal()))    # the same message as a typed price
        self.assertEqual(self.db.one("SELECT count(*) n FROM items WHERE org_id=?",
                                     (self.ctx.org_id,))["n"], before)

    def test_a_pharmacist_cannot_tick_it_on_an_existing_item_either(self):
        iid = cat.create_item(self.db, self.ctx, {"name_en": "Priced 500mg 24 tab", "public_price": 4000},
                              price_required=True)
        with self.assertRaises(Forbidden) as e:
            cat.update_item(self.db, self.pharmacist(), iid, {"no_price": 1})
        self.assertEqual(e.exception.details["permission"], "items.price")
        self.assertEqual(cat.get_item(self.db, self.ctx, iid)["no_price"], 0)

    def test_the_owner_saves_a_sample_with_the_tick(self):
        iid = cat.create_item(self.db, self.ctx, {"name_en": "Gift 500mg 24 tab", "no_price": 1},
                              price_required=True)
        item = cat.get_item(self.db, self.ctx, iid)
        self.assertIsNone(item["public_price"])
        self.assertEqual(item["no_price"], 1)

    def test_the_manager_saves_a_sample_with_the_tick_too(self):
        manager = replace(self.ctx, role_code="manager", permissions=frozenset(DEFAULT_ROLES["manager"][1]))
        iid = cat.create_item(self.db, manager, {"name_en": "Gift B 500mg 24 tab", "no_price": 1},
                              price_required=True)
        self.assertEqual(cat.get_item(self.db, self.ctx, iid)["no_price"], 1)


class TheNoPriceTickAtTheDoor(APICase):
    """The same rule through the screen's own route: POST /api/items by a pharmacist who asks for the tick."""

    def test_the_door_refuses_the_tick_for_a_pharmacist(self):
        people.add_user(self.db, self.ctx, username="pharma-59-tick", full_name="Synthetic Pharmacist",
                        password="Staff-Pass-2345", role_code="pharmacist")
        self.http_login("pharma-59-tick", "Staff-Pass-2345")
        before = self.db.one("SELECT count(*) n FROM items WHERE org_id=?", (self.ctx.org_id,))["n"]
        r = self.c.post("/api/items", json={"item": {"name_en": "Sample door 500mg 24 tab", "no_price": True}},
                        headers=H)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["error"]["details"]["permission"], "items.price")
        self.assertEqual(self.db.one("SELECT count(*) n FROM items WHERE org_id=?",
                                     (self.ctx.org_id,))["n"], before)


if __name__ == "__main__":
    unittest.main()

"""Owner request (ب) on the count screen (08/12/2026), three parts:

1. «تم جرد X من Y» — how many items of the count's scope were counted.
2. «التالي الذي لم يُجرد بعد» — moves the cashier to the first item of the scope not counted yet.
3. The count's own item list works above 50 items. It used to answer with nothing above 50: a section count of
   379 items listed none of them (the screen showed no list at all), so every part is proven on a 379-item count.

The list is paged from the server (review P2): one page is 200 rows whatever the scope holds, and the counter is
an aggregate over the whole scope, so opening the screen on 30,000 items costs what 379 costs. Synthetic data
only."""
from datetime import date, timedelta

from app.catalog import service as cat
from app.core.errors import Forbidden
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

JS = None


def js_text():
    global JS
    if JS is None:
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / "app" / "web"
        JS = ((root / "app.js").read_text(encoding="utf-8"), (root / "i18n-en.js").read_text(encoding="utf-8"))
    return JS


class CountScopeCase(APICase):
    """One pharmacy, one section of items, an items-scope count over the whole section."""

    def setUp(self):
        super().setUp()
        self.http_login()

    def call(self, method, url, expected=200, **kw):
        r = self.c.request(method, url, headers={**H, **kw.pop("headers", {})}, **kw)
        self.assertEqual(r.status_code, expected, r.text)
        return r.json() if "json" in r.headers.get("content-type", "") else r

    def section(self, n, place="A1"):
        """`n` items in one place, named so the list's order is the names' order."""
        ids = []
        for i in range(n):
            ids.append(cat.create_item(self.db, self.ctx, {"name_en": f"Item {i:04d} 30 tab",
                                                           "pack_size": 2, "public_price": 2500,
                                                           "location": place}))
        return ids

    def count_over(self, ids, **kw):
        return Counting(self.db).create(self.ctx, title="جرد قسم", scope="items", item_ids=ids, **kw)

    def all_rows(self, sid):
        """Every row of the list, page by page, the way the screen walks it."""
        rows, offset = [], 0
        while True:
            p = self.call("GET", f"/api/counts/{sid}/items?offset={offset}")
            rows += p["items"]
            if not p["has_more"]:
                return rows
            offset += len(p["items"])


class TestTheListOfALargeCount(CountScopeCase):
    def test_a_379_item_count_lists_every_item(self):
        ids = self.section(379)
        sid = self.count_over(ids)
        first = self.call("GET", f"/api/counts/{sid}/items")
        self.assertEqual((first["total"], first["counted"], first["remaining"]), (379, 0, 379))
        self.assertEqual(len(first["items"]), 200)               # one page, not the whole scope
        self.assertTrue(first["has_more"])
        self.assertEqual([r["counted"] for r in first["items"]], [False] * 200)
        rest = self.call("GET", f"/api/counts/{sid}/items?offset=200")
        self.assertEqual(len(rest["items"]), 179)
        self.assertFalse(rest["has_more"])
        self.assertEqual({r["id"] for r in first["items"] + rest["items"]}, set(ids))

    def test_a_page_is_capped_so_one_answer_never_holds_the_whole_count(self):
        sid = self.count_over(self.section(379))
        p = self.call("GET", f"/api/counts/{sid}/items?limit=5000")
        self.assertEqual(p["limit"], 500)                        # PAGE_MAX, whatever was asked for
        self.assertEqual(len(p["items"]), 379)                   # the whole scope fits in that page
        self.assertFalse(p["has_more"])
        self.assertEqual(len(self.call("GET", f"/api/counts/{sid}/items?limit=1")["items"]), 1)

    def test_the_counter_is_over_the_whole_scope_not_the_page(self):
        sid = self.count_over(self.section(379))
        p = self.call("GET", f"/api/counts/{sid}/items?offset=0&limit=1")
        self.assertEqual((p["total"], len(p["items"])), (379, 1))

    def test_a_50_item_count_still_lists_its_items(self):
        # the number the old answer stopped at: it must keep working, and stop being a cap
        sid = self.count_over(self.section(50))
        p = self.call("GET", f"/api/counts/{sid}/items")
        self.assertEqual((len(p["items"]), p["total"], p["has_more"]), (50, 50, False))

    def test_the_list_keeps_the_shelf_order(self):
        # the place, then the name: the order the cashier walks, and the order «التالي» follows
        a2 = cat.create_item(self.db, self.ctx, {"name_en": "Aardvark 10 tab", "location": "A2"})
        a1 = cat.create_item(self.db, self.ctx, {"name_en": "Zebra 10 tab", "location": "A1"})
        sid = self.count_over([a2, a1])
        self.assertEqual([r["id"] for r in self.call("GET", f"/api/counts/{sid}/items")["items"]], [a1, a2])

    def test_a_place_count_lists_the_active_items_of_that_place(self):
        mine = self.section(3, place="B7")
        elsewhere = cat.create_item(self.db, self.ctx, {"name_en": "Other shelf", "location": "C9"})
        retired = cat.create_item(self.db, self.ctx, {"name_en": "Retired", "location": "B7"})
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (retired,))
        sid = Counting(self.db).create(self.ctx, title="جرد رف", scope="location", locations=["B7"])
        p = self.call("GET", f"/api/counts/{sid}/items")
        self.assertEqual({r["id"] for r in p["items"]}, set(mine))
        self.assertEqual(p["total"], 3)
        self.assertNotIn(elsewhere, {r["id"] for r in p["items"]})

    def test_a_full_count_covers_every_active_item(self):
        self.section(3, place="A1")
        cat.create_item(self.db, self.ctx, {"name_en": "Retired", "location": "A1"})
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE name_en='Retired'")
        sid = Counting(self.db).create(self.ctx, title="جرد شامل")
        p = self.call("GET", f"/api/counts/{sid}/items")
        self.assertEqual(p["total"], 4)                          # the three, plus the pharmacy's own Panadol

    def test_a_closed_count_still_shows_what_it_covered(self):
        sid = self.count_over(self.section(3))
        self.call("POST", f"/api/counts/{sid}/cancel", json={})
        self.assertEqual(self.call("GET", f"/api/counts/{sid}/items")["total"], 3)

    def test_the_list_needs_the_count_permission(self):
        from dataclasses import replace
        sid = self.count_over(self.section(2))
        without = replace(self.ctx, permissions=self.ctx.permissions - {"inventory.count"})
        for read in (Counting(self.db).progress, Counting(self.db).next_uncounted):
            with self.assertRaises(Forbidden):
                read(without, sid)


class TestTheCounter(CountScopeCase):
    def test_the_counter_follows_what_was_counted(self):
        ids = self.section(379)
        sid = self.count_over(ids)
        for item in ids[:3]:
            self.call("POST", f"/api/counts/{sid}/entries", json={"item_id": item, "qty": 1})
        p = self.call("GET", f"/api/counts/{sid}/items")
        self.assertEqual((p["counted"], p["total"], p["remaining"]), (3, 379, 376))
        flags = {r["id"]: r["counted"] for r in p["items"]}
        self.assertEqual([flags[i] for i in ids[:3]], [True, True, True])
        self.assertEqual(sum(flags.values()), 3)

    def test_two_batches_of_one_item_count_as_one_item(self):
        # one item counted in two batches is still one item of the scope, not two
        ids = self.section(3)
        sid = self.count_over(ids)
        expiry = (date.today() + timedelta(days=300)).isoformat()
        with self.db.transaction():
            b1 = inv.get_or_create_batch(self.db, self.ctx, ids[0], "B1", expiry)
            b2 = inv.get_or_create_batch(self.db, self.ctx, ids[0], "B2", expiry)
        self.call("POST", f"/api/counts/{sid}/entries", json={"item_id": ids[0], "qty": 1, "batch_id": b1})
        self.call("POST", f"/api/counts/{sid}/entries", json={"item_id": ids[0], "qty": 2, "batch_id": b2})
        p = self.call("GET", f"/api/counts/{sid}/items")
        self.assertEqual((p["counted"], p["remaining"]), (1, 2))

    def test_a_recount_is_one_item_not_two(self):
        ids = self.section(3)
        sid = self.count_over(ids)
        self.call("POST", f"/api/counts/{sid}/entries", json={"item_id": ids[0], "qty": 5})
        self.call("POST", f"/api/counts/{sid}/entries",
                  json={"item_id": ids[0], "qty": 7, "recount": True})       # the old entry is superseded
        p = self.call("GET", f"/api/counts/{sid}/items")
        self.assertEqual(p["counted"], 1)
        row = next(r for r in p["items"] if r["id"] == ids[0])
        self.assertEqual(row["counted_qty"], 7)                            # the live entry, not the sum


class TestTheNextButton(CountScopeCase):
    def test_next_lands_on_the_first_item_not_counted_yet(self):
        ids = self.section(5)
        sid = self.count_over(ids)
        p = self.call("GET", f"/api/counts/{sid}/items")
        n = self.call("GET", f"/api/counts/{sid}/next")
        self.assertEqual(n["item"]["id"], p["items"][0]["id"])
        self.assertEqual(n["item"]["name_en"], "Item 0000 30 tab")
        # the item carries what the screen needs to open it: the boxes, the units and the place
        self.assertEqual(n["item"]["pack_size"], 2)
        self.assertEqual(n["item"]["location"], "A1")
        self.call("POST", f"/api/counts/{sid}/entries", json={"item_id": p["items"][0]["id"], "qty": 1})
        n = self.call("GET", f"/api/counts/{sid}/next")
        self.assertEqual(n["item"]["id"], p["items"][1]["id"])             # it moved on by itself
        self.assertEqual((n["counted"], n["remaining"]), (1, 4))

    def test_next_finds_an_item_beyond_the_page_the_screen_loaded(self):
        ids = self.section(379)
        sid = self.count_over(ids)
        page = self.call("GET", f"/api/counts/{sid}/items")                # 200 rows on the screen
        for row in page["items"]:
            self.call("POST", f"/api/counts/{sid}/entries", json={"item_id": row["id"], "qty": 1})
        n = self.call("GET", f"/api/counts/{sid}/next")
        self.assertNotIn(n["item"]["id"], {r["id"] for r in page["items"]})
        self.assertEqual((n["counted"], n["remaining"]), (200, 179))

    def test_next_skips_an_item_counted_out_of_order(self):
        ids = self.section(4)
        sid = self.count_over(ids)
        self.call("POST", f"/api/counts/{sid}/entries", json={"item_id": ids[2], "qty": 1})
        n = self.call("GET", f"/api/counts/{sid}/next")
        self.assertEqual(n["item"]["id"], ids[0])                          # the first one, not the third

    def test_next_says_there_is_nothing_left(self):
        ids = self.section(2)
        sid = self.count_over(ids)
        for item in ids:
            self.call("POST", f"/api/counts/{sid}/entries", json={"item_id": item, "qty": 1})
        n = self.call("GET", f"/api/counts/{sid}/next")
        self.assertIsNone(n["item"])
        self.assertEqual((n["counted"], n["remaining"]), (2, 0))


class TestTheScreenItself(CountScopeCase):
    """The screen calls what the tests above prove, and says it in both languages."""

    def test_the_screen_has_the_counter_the_button_and_the_paged_list(self):
        app_js, en = js_text()
        for needle in ('id="cntProg"', 'id="cntNext"', 'id="cntList"', 'id="cntMore"',
                       "التالي الذي لم يُجرد بعد", "/api/counts/${id}/next", "/api/counts/${id}/items",
                       "markCounted(COUNT_ITEM.id)", "offset=${offset}&limit=${COUNT_PAGE}"):
            self.assertIn(needle, app_js, needle)
        for ar in ("التالي الذي لم يُجرد بعد", "أصناف الجرد", "تم جرده", "لم يُجرد", "تم جرد كل الأصناف"):
            self.assertIn(f'"{ar}":', en, ar)                  # English mode keeps up (tests/test_i18n_coverage)

    def test_the_next_button_goes_when_nothing_is_left(self):
        # P3 on this patch: another cashier may count the rest, so an empty answer hides the button and reloads
        app_js, _ = js_text()
        block = app_js[app_js.index("«التالي الذي لم يُجرد بعد»: the first item"):]
        block = block[:block.index("// ADR-021")]
        self.assertIn("if (!r.item)", block)
        self.assertIn("next.hidden = !p.remaining", app_js)      # setCounter hides it from the server's answer
        self.assertIn("loadScope(false)", block)                # and the rows are read again

    def test_show_more_goes_after_the_last_page(self):
        # review v3: the page's own answer decides, so at the end the button goes instead of staying visible
        # with «اعرض أكتر (379 من 379)» and answering nothing
        app_js, _ = js_text()
        block = app_js[app_js.index("const loadScope = async (more)"):]
        block = block[:block.index("const markCounted")]
        self.assertIn("COUNT_SCOPE.has_more = p.has_more", block)
        self.assertIn("more.hidden = !COUNT_SCOPE.has_more", app_js)


BROWSER_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  await p.goto(base + '/#/counts/' + sid);
  await p.waitForSelector('#cntMore');
  await p.waitForFunction(() => document.querySelectorAll('#cntList tr[data-ci]').length === 200);
  out.first_page_rows = await p.locator('#cntList tr[data-ci]').count();
  out.more_visible = await p.locator('#cntMore').isVisible();
  out.more_text = (await p.locator('#cntMore').innerText()).trim();
  await p.locator('#cntMore').click();
  await p.waitForFunction(() => document.querySelectorAll('#cntList tr[data-ci]').length === 250);
  out.last_page_rows = await p.locator('#cntList tr[data-ci]').count();
  out.more_hidden = await p.locator('#cntMore').isHidden();
  out.more_text_after = (await p.locator('#cntMore').innerText()).trim();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestShowMoreInBrowser(CountScopeCase):
    def test_the_button_goes_after_the_last_page(self):
        # review v3, in real Chromium: 250 items = a full page of 200 and a last page of 50
        sid = self.count_over(self.section(250))
        out = run_node(self, BROWSER_SCRIPT, "owner", OWNER_PW, sid)
        self.assertEqual(out["first_page_rows"], 200)
        self.assertTrue(out["more_visible"])
        self.assertIn("200", out["more_text"])
        self.assertEqual(out["last_page_rows"], 250)
        self.assertTrue(out["more_hidden"])               # gone after the last page, never «(250 من 250)»
        self.assertNotIn("250 من 250", out["more_text_after"])

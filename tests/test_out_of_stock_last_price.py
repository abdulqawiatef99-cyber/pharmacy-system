"""Owner 15/12/2026: «الأصناف اللي خلصانه - عاوزين نظهر مثلاً اخر سعر له كان كذا». On the sale screen an item with
no stock shows «آخر سعر: X ج» instead of «—ج», with the date it was last bought / sold; the price is the item's own
public price, else its last approved purchase line, else the pack price it last sold at; none: «مفيش سعر متسجل».
The item still cannot be sold. Synthetic data only."""
from datetime import date, timedelta, timezone
from unittest import mock
from decimal import Decimal

from app.catalog import service as cat
from app.catalog.last_price import last_price
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.db import new_id
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase
from tests.clockpin import pinned_day

TODAY = local_today().isoformat()
load_tests = pinned_day(TODAY)
FAR = (date.today() + timedelta(days=400)).isoformat()


class LastPriceCase(APICase):
    def stock(self, item, qty):
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, self.ctx, item, "B1", FAR)
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=bt,
                              movement_type="purchase", unit_cost=Decimal("5"))

    def approved_purchase(self, item, price, day, status="approved"):
        """A purchase invoice line as the read sees it (the read is all this feature does with purchases)."""
        with self.db.transaction():
            pid = new_id()
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, invoice_no, invoice_date, status,"
                            " source_type, approved_at) VALUES (?,?,?,?,?,?,'manual',?)",
                            (pid, self.ctx.org_id, self.ctx.branch_id, pid[:8], day, status, day + "T10:00:00Z"))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id,"
                            " qty, public_price) VALUES (?,?,?,?,?,?,1,?)",
                            (new_id(), pid, self.ctx.org_id, 1, "Testline", item, price))

    def sell_all(self, item, packs):
        """A real sale through the API, so the item's stock ends at zero with a completed sale behind it."""
        s = self.c.post("/api/sales", headers=H, json={}).json()
        s = self.c.post(f"/api/sales/{s['id']}/lines", headers=H, json={"item_id": item, "packs": packs}).json()
        r = self.c.post(f"/api/sales/{s['id']}/complete", headers=H,
                        json={"paid_cash": s["total"], "version": s["version"]})
        self.assertEqual(r.status_code, 200, r.text)

    def search_pos(self, q, sale):
        r = self.c.get(f"/api/items?q={q}&limit=8&meta=1&stock=first&sale={sale}", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return {i["id"]: i for i in r.json()["items"]}


class TestLastPriceOnTheSaleScreen(LastPriceCase):
    def setUp(self):
        super().setUp()
        self.http_login()
        CashDrawer(self.db).open(self.ctx, 0)

    def test_sold_out_item_returns_its_price_and_dates_and_cannot_be_sold(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testclo 100mg 50 tab", "public_price": 7350})
        self.approved_purchase(it, 7000, "2026-11-02")
        self.stock(it, 1)
        self.sell_all(it, 1)
        sale = self.c.post("/api/sales", headers=H, json={}).json()["id"]
        row = self.search_pos("testclo", sale)[it]
        self.assertEqual(row["stock_qty"], 0)
        self.assertIsNone(row["next_pack_price"])                 # nothing on the shelf to quote
        self.assertEqual(row["last_price"], {"price": 7350, "source": "item", "last_bought": "2026-11-02",
                                             "last_sold": TODAY, "last_expiry": FAR})
        # still not sellable: the server refuses the line
        r = self.c.post(f"/api/sales/{sale}/lines", headers=H, json={"item_id": it, "packs": 1})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["error"]["code"], "insufficient_stock")
        self.assertEqual(self.c.get(f"/api/sales/{sale}", headers=H).json()["lines"], [])

    def test_no_price_anywhere_returns_empty(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testnoprice syrup"})
        sale = self.c.post("/api/sales", headers=H, json={}).json()["id"]
        self.assertEqual(self.search_pos("testnoprice", sale)[it]["last_price"],
                         {"price": None, "source": None, "last_bought": None, "last_sold": None, "last_expiry": None})

    def test_item_in_stock_has_no_last_price(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Teststocked tab", "public_price": 1000})
        self.stock(it, 3)
        sale = self.c.post("/api/sales", headers=H, json={}).json()["id"]
        row = self.search_pos("teststocked", sale)[it]
        self.assertNotIn("last_price", row)
        self.assertEqual(row["next_pack_price"], 1000)


class TestPriceSources(LastPriceCase):
    def test_purchase_line_when_the_item_has_no_price(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testpur cream"})
        self.approved_purchase(it, 2500, "2026-10-01")
        self.approved_purchase(it, None, "2026-12-01")              # a later line without a price hides nothing
        self.approved_purchase(it, 9999, "2026-12-05", status="draft")   # a draft is not a purchase
        self.assertEqual(last_price(self.db, self.ctx.org_id, it, None),
                         {"price": 2500, "source": "purchase", "last_bought": "2026-12-01", "last_sold": None, "last_expiry": None})

    def test_last_sale_when_no_item_or_purchase_price(self):
        self.http_login()
        CashDrawer(self.db).open(self.ctx, 0)
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testsold drops", "public_price": 1800})
        self.stock(it, 1)
        self.sell_all(it, 1)
        with self.db.transaction():
            self.db.execute("UPDATE items SET public_price=NULL WHERE id=? AND org_id=?", (it, self.ctx.org_id))
        self.assertEqual(last_price(self.db, self.ctx.org_id, it, None),
                         {"price": 1800, "source": "sale", "last_bought": None, "last_sold": TODAY, "last_expiry": FAR})

    def test_dates_are_the_pharmacy_day_and_a_returned_sale_does_not_count(self):
        self.http_login()
        CashDrawer(self.db).open(self.ctx, 0)
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testnight tab", "public_price": 1800})
        self.stock(it, 2)
        self.sell_all(it, 1)
        with self.db.transaction():       # 00:30 Cairo on 16/12 is 22:30 UTC on 15/12 (Egypt: UTC+2 in winter)
            self.db.execute("UPDATE sales SET completed_at='2026-12-15T22:30:00.000000Z' WHERE org_id=?",
                            (self.ctx.org_id,))
        # Cairo is pinned (UTC+2): a Windows runner has no tzdata, so the clock falls back to the machine's zone
        with mock.patch("app.core.clock.PHARMACY_TZ", timezone(timedelta(hours=2))):
            self.assertEqual(last_price(self.db, self.ctx.org_id, it, None)["last_sold"], "2026-12-16")
        with self.db.transaction():       # the whole line came back: no longer a sale to show
            self.db.execute("UPDATE sale_allocations SET returned_qty=qty_base")
        self.assertEqual(last_price(self.db, self.ctx.org_id, it, None)["last_sold"], None)

    def test_a_hospital_store_sale_is_not_the_pharmacy_last_sale(self):
        """Codex P2 on #825: an invoice of the Hikma hospital's store (0055) and one of the pharmacy's own stock keep
        their own «آخر بيع» and their own sale-price fallback."""
        self.http_login()
        CashDrawer(self.db).open(self.ctx, 0)
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testhosp amp", "public_price": 2200})
        self.stock(it, 1)
        self.sell_all(it, 1)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET stock_owner='hospital' WHERE org_id=?", (self.ctx.org_id,))
        self.assertEqual(last_price(self.db, self.ctx.org_id, it, None),
                         {"price": None, "source": None, "last_bought": None, "last_sold": None, "last_expiry": FAR})
        self.assertEqual(last_price(self.db, self.ctx.org_id, it, None, "hospital"),
                         {"price": 2200, "source": "sale", "last_bought": None, "last_sold": TODAY, "last_expiry": None})

    def test_cancelled_purchase_is_not_a_purchase(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testcancel tab"})
        self.approved_purchase(it, 4400, "2026-12-01", status="cancelled")
        self.assertEqual(last_price(self.db, self.ctx.org_id, it, None)["price"], None)

    def test_other_lists_do_not_carry_it(self):
        self.http_login()
        cat.create_item(self.db, self.ctx, {"name_en": "Testlist tab", "public_price": 1000})
        rows = self.c.get("/api/items?q=testlist&meta=1", headers=H).json()["items"]
        self.assertNotIn("last_price", rows[0])

    def test_other_pharmacy_history_is_not_read(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testorg tab"})
        self.approved_purchase(it, 2500, "2026-10-01")
        self.assertEqual(last_price(self.db, "another-org", it, None)["price"], None)

    def test_item_card_carries_it(self):
        self.http_login()
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testcard tab"})
        self.approved_purchase(it, 3100, "2026-09-09")
        c = self.c.get(f"/api/items/{it}/card", headers=H).json()
        self.assertEqual(c["last_price"]["price"], 3100)
        self.assertEqual(c["last_price"]["last_bought"], "2026-09-09")


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posAll').check();
  await p.locator('#posQ').fill('testclo');
  await p.waitForSelector('#posRes .res .last-price');
  await p.waitForTimeout(300);
  const row = p.locator('#posRes .res').first();
  const out = { text: (await row.innerText()).replace(/\s+/g, ' '),
                addButtons: await row.locator('[data-add]').count(), alt: await row.locator('[data-alt]').count() };
  await p.locator('#posQ').fill('testnone');
  await p.waitForFunction(() => /مفيش سعر متسجل/.test(document.querySelector('#posRes').innerText));
  out.none = (await p.locator('#posRes .res').first().innerText()).replace(/\s+/g, ' ');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestSaleScreenShowsIt(LastPriceCase):
    def test_screen_shows_last_price_and_no_price(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Testclo 100mg 50 tab", "public_price": 7350})
        self.approved_purchase(it, 7000, "2026-11-02")
        cat.create_item(self.db, self.ctx, {"name_en": "Testnone syrup"})
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertIn("آخر سعر: 73.50 ج", out["text"])
        self.assertIn("آخر شراء 02/11/2026", out["text"])
        self.assertIn("نفد", out["text"])
        self.assertNotIn("—", out["text"].split("آخر سعر")[0][-6:])
        self.assertEqual((out["addButtons"], out["alt"]), (0, 1))
        self.assertIn("مفيش سعر متسجل", out["none"])

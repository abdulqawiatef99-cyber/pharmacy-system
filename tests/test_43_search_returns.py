"""Idea 43: the unified search finds the returns to suppliers.

Before: /api/search had no returns group at all, so a return slip was unfindable from the top bar — not by its
number, not by its supplier, not by an item that went back on it. The person had to open مرتجعات للموردين and
walk the date range. After: one query finds the return by its number, and an item's name finds the item and the
returns that took it back, from the same request. The row carries no value: a return's money is for who may see
costs. Synthetic data only.
"""
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

PW = "Helper-Pass-2026"


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="شركة النور للأدوية")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Retamol 500mg tab", "pack_size": 2,
                                                        "public_price": 3000})
        self.other = cat.create_item(self.db, self.ctx, {"name_en": "Zetamol 100mg tab", "public_price": 1000})
        with self.db.transaction():
            self.batch = inv.get_or_create_batch(self.db, self.ctx, self.item, "RB1", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=20, batch_id=self.batch,
                              movement_type="purchase", unit_cost=Decimal("10"))
        self.http_login()
        self.returned = self.make_return(self.item, self.batch, 2)
        self.ast = people.add_user(self.db, self.ctx, username="asst43", full_name="مساعد",
                                   password=PW, role_code="assistant")

    def make_return(self, item, batch, qty, note="تجربة"):
        # a different note each time: the same body twice is the double-submit guard's one answer, not a new return
        r = self.c.post("/api/supplier-returns", headers=H,
                        json={"supplier_id": self.sup, "note": note,
                              "lines": [{"item_id": item, "batch_id": batch, "qty_base": qty, "reason": "damaged"}]})
        self.assertIn(r.status_code, (200, 201), r.text)
        return r.json()

    def find(self, q):
        r = self.c.get("/api/search", params={"q": q}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["groups"]


class TestReturnsInSearch(Base):
    def test_a_return_is_found_by_its_number(self):
        g = self.find(str(self.returned["return_no"]))
        self.assertEqual([r["id"] for r in g["supplier_returns"]], [self.returned["id"]])
        row = g["supplier_returns"][0]
        self.assertEqual(row["return_no"], self.returned["return_no"])
        self.assertEqual(row["supplier"], "شركة النور للأدوية")
        self.assertEqual(row["lines"], 1)
        self.assertTrue(row["created_at"])

    def test_arabic_indic_number_finds_it_too(self):
        arabic = str(self.returned["return_no"]).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))
        g = self.find(arabic)
        self.assertEqual([r["id"] for r in g["supplier_returns"]], [self.returned["id"]])

    def test_one_query_finds_the_item_and_the_return_that_took_it(self):
        g = self.find("Retamol")
        self.assertEqual([i["id"] for i in g["items"]], [self.item])          # the item, as before
        self.assertEqual([r["id"] for r in g["supplier_returns"]], [self.returned["id"]])   # and the return
        # an item that never went back on a return finds the item only, no empty group
        g = self.find("Zetamol")
        self.assertEqual([i["id"] for i in g["items"]], [self.other])
        self.assertEqual(g["supplier_returns"], [])           # an empty group is no rows, like every other group

    def test_the_row_never_carries_money(self):
        row = self.find(str(self.returned["return_no"]))["supplier_returns"][0]
        self.assertEqual(set(row), {"id", "return_no", "created_at", "supplier", "lines"})

    def test_at_most_five_newest_first(self):
        ids = [self.returned["id"]] + [self.make_return(self.item, self.batch, 1, note=f"مرتجع {n}")["id"]
                                       for n in range(6)]
        g = self.find("Retamol")
        self.assertEqual(len(g["supplier_returns"]), 5)
        self.assertEqual([r["id"] for r in g["supplier_returns"]], list(reversed(ids))[:5])

    def test_another_pharmacy_never_shows(self):
        org, other_ctx = self.second_tenant()
        sup = cat.create_supplier(self.db, other_ctx, name="مورد تاني")
        item = cat.create_item(self.db, other_ctx, {"name_en": "Retamol 999mg tab", "public_price": 500})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, other_ctx, item, "OB1", "2030-01-01")
            inv.post_movement(self.db, other_ctx, item_id=item, qty_delta=5, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("10"))
        self.assertEqual(self.db.one("SELECT count(*) n FROM supplier_returns WHERE org_id=?",
                                     (org["org_id"],))["n"], 0)
        g = self.find("999mg")
        self.assertEqual(g["items"], [])
        self.assertNotIn("supplier_returns", g)          # nothing to look a return up by: no empty group either
        self.assertEqual(self.find("Retamol")["supplier_returns"][0]["id"], self.returned["id"])

    def test_a_person_without_purchases_read_never_sees_a_return(self):
        # the return screen itself asks purchases.read, so the box asks the same: no right, no group at all
        self.assertIn("supplier_returns", self.find("Retamol"))        # he has the right here
        people.set_exception(self.db, self.ctx, self.ast, "purchases.read", "deny")
        self.c.post("/api/auth/logout", headers=H)
        self.http_login("asst43", PW)
        g = self.find(str(self.returned["return_no"]))
        self.assertNotIn("supplier_returns", g)
        self.assertNotIn("supplier_returns", self.find("Retamol"))
        # and the screen he would be opening is refused to him too: the box hides nothing he could open
        self.assertEqual(self.c.get(f"/api/supplier-returns/{self.returned['id']}").status_code, 403)
        people.set_exception(self.db, self.ctx, self.ast, "purchases.read", "default")
        self.c.post("/api/auth/logout", headers=H)
        self.http_login("asst43", PW)
        self.assertIn("supplier_returns", self.find(str(self.returned["return_no"])))


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, no] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {        // no guided tour over the screen
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/home');
  const box = await p.waitForSelector('#gsQ');
  const out = {};
  await box.fill(no);
  await p.waitForSelector('#gsBox [data-g=supplier_returns] a');
  out.label = await p.$eval('#gsBox [data-g=supplier_returns] a', (a) => a.textContent.trim());
  out.href = await p.$eval('#gsBox [data-g=supplier_returns] a', (a) => a.getAttribute('href'));
  await p.click('#gsBox [data-g=supplier_returns] a');
  await p.waitForFunction(() => /^#\/supplier-returns\/[^/]+$/.test(location.hash));
  out.hash = await p.evaluate(() => location.hash);
  await p.waitForSelector('h1');
  out.heading = (await p.$eval('h1', (h) => h.textContent)).trim();
  await p.goto(base + '/#/home');
  await p.waitForSelector('#gsQ');
  await box.fill('Retamol');
  await p.waitForSelector('#gsBox [data-g=items] a');
  await p.waitForSelector('#gsBox [data-g=supplier_returns] a');
  out.groups = await p.$$eval('#gsBox [data-g]', (g) => g.map((x) => x.dataset.g));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestReturnsInSearchBrowser(Base):
    def test_the_return_number_opens_the_return_screen_and_the_item_finds_both(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, str(self.returned["return_no"]))
        self.assertEqual(out["href"], f"#/supplier-returns/{self.returned['id']}")
        self.assertIn(f"مرتجع {self.returned['return_no']}", out["label"])
        self.assertIn("شركة النور للأدوية", out["label"])
        self.assertEqual(out["hash"], f"#/supplier-returns/{self.returned['id']}")
        self.assertIn(f"مرتجع رقم {self.returned['return_no']}", out["heading"])
        self.assertIn("items", out["groups"])
        self.assertIn("supplier_returns", out["groups"])

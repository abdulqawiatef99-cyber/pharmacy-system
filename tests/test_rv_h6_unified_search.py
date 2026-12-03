"""Review h6 (owner: unified search «مهم جدا جدا جدا»): /api/search answers the top bar's search box in one request,
grouped (items, customers, suppliers, sale and purchase invoices by number), at most 5 rows a group, only the
groups the person may see himself, and only his pharmacy's rows. The browser test types in the box, sees the
groups and opens a screen with Enter. Synthetic names only."""
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

PW = "Helper-Pass-2026"


class Base(APICase):
    def setUp(self):
        super().setUp()
        for n in range(7):
            cat.create_item(self.db, self.ctx, {"name_en": f"Zetamol {n + 1}00mg tab", "public_price": 1000 + n})
        s = Sales(self.db)
        for n in range(7):
            s.create_customer(self.ctx, name=f"عميل تجربة {n + 1}", phone=f"0100000000{n}")
        for n in range(6):
            cat.create_supplier(self.db, self.ctx, name=f"مورد تجربة {n + 1}")
        self.sup = cat.create_supplier(self.db, self.ctx, name="شركة الأمل للأدوية")
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("15"))
        CashDrawer(self.db).open(self.ctx, 50000)
        sid = s.create(self.ctx)
        d = s.add_line(self.ctx, sid, self.pan, units=1)
        acks = {i: "تمت المراجعة" for i in range(len(s.safety_check(self.ctx, sid)))}
        self.sale = s.complete(self.ctx, sid, safety_decisions=acks, paid_cash=d["total"])
        self.http_login()
        r = self.c.post("/api/purchases", json={"supplier_id": self.sup, "invoice_no": "INV-7731"}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        self.purchase = r.json()["invoice"]
        self.ast = people.add_user(self.db, self.ctx, username="asst1", full_name="مساعد", password=PW,
                                   role_code="assistant")

    def find(self, q):
        r = self.c.get("/api/search", params={"q": q})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["groups"]


class TestUnifiedSearchAPI(Base):
    def test_groups_and_limits(self):
        g = self.find("Zetamol")
        self.assertEqual(len(g["items"]), 5)                       # 7 match, 5 shown
        self.assertTrue(all("Zetamol" in i["name"] for i in g["items"]))
        self.assertEqual(len(self.find("عميل تجربة")["customers"]), 5)
        self.assertEqual(len(self.find("مورد تجربة")["suppliers"]), 5)
        self.assertEqual([s["name"] for s in self.find("الامل")["suppliers"]], ["شركة الأمل للأدوية"])  # spelling
        g = self.find(str(self.sale["sale_no"]))
        self.assertEqual([s["id"] for s in g["sales"]], [self.sale["id"]])
        g = self.find("INV-7731")
        self.assertEqual([p["id"] for p in g["purchases"]], [self.purchase["id"]])
        self.assertEqual(g["purchases"][0]["supplier_name"], "شركة الأمل للأدوية")
        self.assertNotIn("sales", g)                              # not a number: no sale lookup
        g = self.find(str(self.purchase["serial_no"]))                # our own purchase number too
        self.assertIn(self.purchase["id"], [p["id"] for p in g["purchases"]])
        self.assertEqual(self.find("   "), {})

    def test_other_pharmacy_rows_never_show(self):
        org, other = self.second_tenant()
        cat.create_supplier(self.db, other, name="مورد تجربة غريب")
        cat.create_item(self.db, other, {"name_en": "Zetamol 999mg tab", "public_price": 500})
        Sales(self.db).create_customer(other, name="عميل تجربة غريب")
        self.assertFalse(any("غريب" in s["name"] for s in self.find("غريب").get("suppliers", [])))
        self.assertEqual(self.find("غريب")["customers"], [])
        self.assertEqual(self.find("999mg")["items"], [])

    def test_needs_login(self):
        self.c.post("/api/auth/logout", headers=H)
        self.assertEqual(self.c.get("/api/search?q=x").status_code, 401)

    def test_assistant_sees_only_what_he_may(self):
        # the assistant's own rights: someone else's sale is not his to find (no sales.totals)
        self.c.post("/api/auth/logout", headers=H)
        self.http_login("asst1", PW)
        g = self.find(str(self.sale["sale_no"]))
        self.assertEqual(g.get("sales"), [])
        # rights taken away: those groups are not even present
        for perm in ("suppliers.read", "purchases.read", "sales.read"):
            people.set_exception(self.db, self.ctx, self.ast, perm, "deny")
        g = self.find("تجربة")
        self.assertEqual(list(g), ["items"])
        self.assertEqual(list(self.find("INV-7731")), ["items"])
        self.assertEqual(list(self.find(str(self.sale["sale_no"]))), ["items"])
        people.set_exception(self.db, self.ctx, self.ast, "items.read", "deny")
        self.assertEqual(self.c.get("/api/search", params={"q": "تجربة"}).status_code, 403)   # nothing to search


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {        // no guided tour over the screen
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/home');
  const box = await p.waitForSelector('#gsQ');
  const out = {};
  await box.fill('Zetamol');
  await p.waitForSelector('#gsBox [data-g=items] a');
  out.items = await p.$$eval('#gsBox [data-g=items] a', (a) => a.length);
  await box.fill('مورد');
  await p.waitForSelector('#gsBox [data-g=suppliers] a');
  await p.waitForSelector('#gsBox [data-g=screens] a');
  out.groups = await p.$$eval('#gsBox [data-g]', (g) => g.map((x) => x.dataset.g));
  out.first = await p.$eval('#gsBox a.on', (a) => a.getAttribute('href'));
  await p.keyboard.press('ArrowDown');
  out.second = await p.$eval('#gsBox a.on', (a) => a.getAttribute('href'));
  await p.keyboard.press('ArrowUp');
  await p.keyboard.press('Enter');
  await p.waitForFunction(() => location.hash === '#/suppliers');
  out.openAfterEnter = await p.$eval('#gsBox', (b) => !b.hidden);
  await box.fill('INV-7731');
  await p.waitForSelector('#gsBox [data-g=purchases] a');
  await p.keyboard.press('Escape');
  out.openAfterEsc = await p.$eval('#gsBox', (b) => !b.hidden);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestUnifiedSearchBrowser(Base):
    def test_type_see_groups_arrows_enter_opens_screen_esc_closes(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["items"], 5)
        self.assertEqual(out["groups"][0], "screens")             # screens first, then the data groups
        self.assertIn("suppliers", out["groups"])
        self.assertEqual(out["first"], "#/suppliers")
        self.assertNotEqual(out["second"], out["first"])
        self.assertFalse(out["openAfterEnter"])
        self.assertFalse(out["openAfterEsc"])

    def test_assistant_menu_screens_he_may_not_open_are_not_offered(self):
        script = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/home');
  const box = await p.waitForSelector('#gsQ');
  await box.fill('سجل العمليات');
  await p.waitForSelector('#gsBox:not([hidden]) .gs-none');
  const blocked = await p.$$eval('#gsBox [data-g=screens] a', (a) => a.length);
  await box.fill('الأصناف');
  await p.waitForSelector('#gsBox [data-g=screens] a');
  const allowed = await p.$$eval('#gsBox [data-g=screens] a', (a) => a.map((x) => x.getAttribute('href')));
  console.log(JSON.stringify({ blocked, allowed }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""
        out = run_node(self, script, "asst1", PW)
        self.assertEqual(out["blocked"], 0)                           # no audit.read: no «سجل العمليات»
        self.assertIn("#/items", out["allowed"])

    def test_next_person_in_the_same_tab_never_sees_the_last_persons_results(self):
        # Codex P1 on #568: the owner finds an invoice, signs out without opening it, an assistant signs in in the
        # same tab and clicks the search box: the owner's results must not come back
        script = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, no, user2, pw2] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/home');
  const out = {};
  const box = await p.waitForSelector('#gsQ');
  await box.fill(no);
  await p.waitForSelector('#gsBox [data-g=sales] a');
  out.ownerSees = await p.$$eval('#gsBox [data-g=sales] a', (a) => a.length);
  await p.keyboard.press('Escape');
  await p.click('#logout');
  await p.waitForSelector('#loginForm');
  await p.fill('#loginForm [name=username]', user2);
  await p.fill('#loginForm [name=password]', pw2);
  await p.click('#loginForm button[type=submit]');
  await p.waitForFunction(() => location.hash === '#/home' && !document.querySelector('#topbar').hidden);
  await p.focus('#gsQ');
  await p.waitForTimeout(400);
  out.value = await p.inputValue('#gsQ');
  out.sales = await p.$$eval('#gsBox [data-g=sales] a', (a) => a.length);
  out.text = await p.$eval('#gsBox', (b) => b.textContent);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""
        out = run_node(self, script, "owner", OWNER_PW, str(self.sale["sale_no"]), "asst1", PW)
        self.assertEqual(out["ownerSees"], 1)
        self.assertEqual(out["value"], "")
        self.assertEqual(out["sales"], 0)
        self.assertNotIn("فاتورة", out["text"])

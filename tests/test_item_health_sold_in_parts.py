"""«فحص بيانات الأصناف»: an item the old program sold by the strip while its card says «box of 1» (invented data only).

A strip was sold by typing its price: one unit at 12.00 of a box of 288.00. The order read it as a box, and no list said so. The
item sold so most often comes first, so the assistant opens the boxes that matter with the box in his hand."""
from dataclasses import replace
from decimal import Decimal

from app import config
from app.api.app import create_app
from app.catalog import repack
from app.dataimport import migration_review
from app.dataimport.estock_parts import part_of, sold_in_parts
from app.purchasing.service import Purchasing
from app.reports.item_health import item_health
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_estock_db_import import Base, base_tables, product
from tests.test_estock_sold_unit import ALWAYS_ONE, sale

KEY = "sold_in_parts"


def tables():
    t = base_tables()
    for k in ("Sales_header", "Branches_sales_details", "Back_sales_header", "Back_Sales_details"):
        t[k] = []
    t["Products"] += [product(20, "300", "Zanviscon 24 sach", sell_price="288.0000", buy_price="227.5200"),
                      product(21, "301", "Zanlozenge 24 tab", sell_price="60.0000", buy_price="48.0000"),
                      product(22, "302", "Zancough Syrup", sell_price="60.0000", buy_price="48.0000"),
                      product(23, "303", "Zanrose Cream", sell_price="80.0000", buy_price="60.0000")]
    n = 0

    def one(pid, price, cost, at="2026-11-10", times=1):
        nonlocal n
        for _ in range(times):
            n += 1
            sale(t, n, pid, 1, ("1", 1), price, cost=cost, at=f"{at}T11:00:00.000", factor=ALWAYS_ONE, small=1)
    one(20, "12.0000", "9.4800", times=3)
    one(20, "288.0000", "227.5200", "2026-10-02")
    one(21, "30.0000", "24.0000", times=9)                               # half a box, and the box itself before it
    one(21, "60.0000", "48.0000", "2026-08-01")
    one(22, "30.0000", "48.0000", times=5)                               # a box at half its price: its cost is a box's
    one(23, "40.0000", "30.0000", "2026-06-20", times=6)                 # a box at last summer's price
    one(23, "80.0000", "60.0000", "2026-09-01")
    return t


class TestTheReading(Base):
    def rows(self, ctx=None, **kw):
        return [r for r in item_health(self.db, ctx or self.ctx, **kw)["rows"] if r["key"] == KEY]

    def moved(self, t=None):
        self.assertTrue(self.run_import(tables=t or tables())["ok"])

    def test_a_part_of_the_box_by_its_price_and_its_cost(self):
        for box, cost, price, paid, want in (("288", "227.52", "12", "9.48", 24), ("90", "70", "30", "", 3), ("100", "80", "50", "40", 2),
                                             ("100", "80", "50", "80", None), ("100", "80", "80", "80", None), ("100", "80", "100", "80", None),
                                             ("100", "80", "70", "56", None), ("0", "80", "10", "8", None), ("100", "80", "0", "8", None)):
            self.assertEqual(part_of(*(Decimal(v or 0) for v in (box, cost, price, paid))), want, (box, price, paid))

    def test_the_most_sold_first_with_what_to_do(self):
        self.moved()
        rows = self.rows()
        self.assertEqual([(r["code"], r["times"], r["suggest"], r["ask"], r["status"]) for r in rows],
                         [("301", 9, [2], "strips", "bad"), ("300", 3, [24], "sachets", "bad")])
        self.assertEqual(rows[1]["text"], "الكارت بيقول العلبة 1، واتباع 3 مرة في إي ستوك بـ 12.00 والعلبة بـ 288.00: غالبًا جزء من 24."
                                          " عدّ اللي جوه العلبة وصحّح العبوة")
        self.assertEqual(item_health(self.db, self.ctx, key=KEY, limit=1)["counts"][KEY], 2)

    def test_the_pack_is_read_from_the_part_at_todays_price(self):
        """A box of three strips went from 80.00 to 100.00: its old strip, 26.67, is nearer to a quarter of today's box. An item
        sold by the strip and by the tablet in the same weeks keeps the smaller of the two."""
        t = tables()
        t["Sales_header"], t["Branches_sales_details"] = [], []
        t["Products"] += [product(24, "304", "Zanrise 30 tab", sell_price="100.0000", buy_price="80.0000"),
                          product(25, "305", "Zanboth 30 tab", sell_price="100.0000", buy_price="80.0000")]
        for n, (pid, at, price, cost) in enumerate((
                (24, "2026-08-05", "26.6700", "21.3300"), (24, "2026-09-05", "26.6700", "21.3300"), (24, "2026-10-05", "33.3300", "26.6700"),
                (25, "2026-09-01", "33.3300", "26.6700"), (25, "2026-09-10", "3.3300", "2.6700"), (25, "2026-10-01", "33.3300", "26.6700"),
                (25, "2026-10-10", "3.3300", "2.6700")), 1):
            sale(t, n, pid, 1, ("1", 1), price, cost=cost, at=f"{at}T11:00:00.000", factor=ALWAYS_ONE, small=1)
        self.moved(t)
        self.assertEqual({r["code"]: (r["times"], r["suggest"]) for r in self.rows()}, {"304": (3, [3]), "305": (4, [30])})

    def test_a_corrected_card_and_one_confirmed_as_a_box_leave_the_list(self):
        self.moved()
        repack.correct_pack(self.db, self.ctx, self.item("300")["id"], 24, "عدّ العلبة", base_unit_name="كيس")
        self.assertEqual([r["code"] for r in self.rows()], ["301"])
        migration_review.review_pack(self.db, self.ctx, self.item("301")["id"], 1, "علبة كاملة فعلًا", None)
        self.assertEqual(self.rows(), [])

    def test_one_line_alone_and_an_item_with_units_on_its_old_card_say_nothing(self):
        t = tables()
        t["Sales_header"], t["Branches_sales_details"] = [], []
        sale(t, 1, 20, 1, ("1", 1), "12.0000", cost="9.4800", factor=ALWAYS_ONE, small=1)
        for n in range(5):
            sale(t, 10 + n, 1, 1, ("2", 3), "10.0000", cost="8.0000", small=3)              # a strip of a card that has strips
        self.moved(t)
        self.assertEqual(self.rows(), [])

    def test_who_sees_what(self):
        self.moved()
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE code='301'")
        self.assertEqual([r["code"] for r in self.rows(replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"}))], ["300"])
        _, other = self.second_tenant()
        self.assertEqual(self.rows(other), [])
        self.assertEqual(sold_in_parts(self.db, other, {self.item("300")["id"]}), {})

    def test_a_pharmacy_that_never_had_the_old_program(self):
        self.assertEqual(self.rows(), [])


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.goto(base + '/#/item-health'); await p.reload();
  const chip = p.locator('#ihChips [data-k="sold_in_parts"]');
  await chip.waitFor();
  const out = { chip: await chip.innerText(), errors };
  await chip.click();
  const rows = p.locator('#ihOut tbody tr');
  await p.waitForFunction(() => document.querySelectorAll('#ihOut tbody tr').length === 2);
  out.first = await rows.first().innerText();
  if (shot) await p.screenshot({ path: shot });
  await rows.nth(1).locator('[data-fix]').click();
  const f = p.locator('dialog[open] form');
  await f.waitFor();
  await p.waitForFunction(() => /العبوة هتتغير من 1 لـ 24 كيس/.test(document.querySelector('dialog[open] [data-preview]')?.textContent || ''));
  out.asked = [await f.locator('[name=pack]').inputValue(), await f.locator('[name=unit]').inputValue()];
  if (shot) await p.screenshot({ path: shot.replace('.png', '-fix.png') });
  await f.locator('[value=ok]').click();
  await p.waitForFunction(() => document.querySelectorAll('#ihOut tbody tr').length === 1);
  console.log(JSON.stringify(out));
  await b.close();
})();
"""


@needs_browser
class TestScreen(Base):
    SHOT = ""

    def test_the_list_and_the_correction_beside_it(self):
        self.assertTrue(self.run_import(tables=tables())["ok"])
        s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp, backup_dir=self.tmp / "backups")
        self.app = create_app(self.db, s, Purchasing(self.db, s))
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.SHOT)
        self.assertEqual((out["errors"], out["chip"], out["asked"]), ([], "بيتباع بالشريط والكارت علبة (2)", ["24", "كيس"]))
        for words in ("Zanlozenge 24", "301", "اتباع 9 مرة", "صحّح العبوة"):
            self.assertIn(words.lower(), out["first"].lower())
        self.assertEqual((self.item("300")["pack_size"], self.item("300")["base_unit_name"]), (24, "كيس"))

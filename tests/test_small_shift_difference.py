"""A shift that closes out by less than a quarter of a pound passes by itself (owner 27/11, #299): no coin makes such an
amount, and a strip or a return leaves odd piasters in what the drawer should hold. No reason is asked, nobody is alerted and no
list calls it a shortage. It is still recorded to the piaster, on the shift's paper, and the month adds them up. Invented data."""
import html
import json
import re
import unittest
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core import accounts
from app.core.errors import ValidationFailed
from app.inventory import service as inv
from app.printing import documents as docs, settings as rs
from app.reports import owner
from app.reports.day_review import day_review
from app.reports.owner_summary import shift_summary
from app.sales.cash import SMALL_DIFFERENCE, CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser, today
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

FULL = 200000                                   # the float the next shift needs is there, so nothing else asks for a reason


class _Base(APICase):
    def setUp(self):
        super().setUp()
        self.cd = CashDrawer(self.db)

    def close(self, diff, note=None, ctx=None):
        self.cd.open(self.ctx, FULL)
        return self.cd.close(ctx or self.ctx, FULL + diff, note)

    def alerts(self):
        return [r["title"] for r in self.db.all("SELECT title FROM notifications WHERE kind='cash_difference'")]


class TestTheClose(_Base):
    def test_under_a_quarter_passes_and_is_kept_to_the_piaster(self):
        for diff in (-24, 24, -1, 1):
            with self.subTest(diff=diff):
                r = self.close(diff)
                self.assertEqual((r["status"], r["expected_cash"], r["counted_cash"], r["difference"]), ("closed", FULL, FULL + diff, diff))
                kept = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.shift_close' AND entity_id=?", (r["id"],))
                self.assertEqual(json.loads(kept["after_json"])["difference"], diff)
        self.assertEqual(self.alerts(), [])

    def test_a_quarter_is_asked_about_and_told(self):
        for diff, word in ((-25, "عجز"), (25, "زيادة")):
            with self.subTest(diff=diff):
                with self.assertRaises(ValidationFailed) as e:
                    self.close(diff)
                self.assertEqual((e.exception.code, e.exception.details), ("difference_note_required", {"expected": FULL, "difference": diff}))
                self.assertEqual(self.cd.close(self.ctx, FULL + diff, "ربع جنيه")["difference"], diff)
                self.assertEqual(self.alerts()[-1], f"{word} في الخزينة 0.25 ج")
        self.assertEqual(len(self.alerts()), 2)

    def test_a_cashier_who_counts_blind(self):
        """Nobody asks him for a reason, so the owner alone was told: of a quarter he still is, of less he is not."""
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026", role_code="assistant")
        blind = self.login("asst", "Assist-Pass-2026")
        self.assertEqual(self.close(-24, ctx=blind)["difference"], -24)
        self.assertEqual(self.alerts(), [])
        self.close(-25, ctx=blind)
        self.assertEqual(self.alerts(), ["عجز في الخزينة 0.25 ج"])


class TestWhereItIsRead(_Base):
    def papers(self, shift):
        """(the roll of the receipt printer, its page, the owner's summary) as plain words."""
        rows = docs.shift_rows("تجربة", self.cd.report(self.ctx, shift), rs.get(self.db, self.ctx.org_id))
        page = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(self.c.get(f"/shift-report/{shift}").text)))
        return "\n".join(f"{a} {b}" for _, a, b in rows), page, shift_summary(self.db, self.ctx, shift)["text"]

    def test_the_papers_say_the_piasters_and_no_shortage(self):
        self.http_login()
        for diff, says in ((-24, "مطابق، قروش ناقصة 0.24"), (24, "مطابق، قروش زيادة 0.24")):
            for text in self.papers(self.close(diff)["id"]):
                self.assertIn(says, text)
                self.assertNotIn("عجز", text)
                self.assertNotIn("دوّر على", text)
        for text in self.papers(self.close(-25, "ربع جنيه")["id"])[:2]:
            self.assertIn("عجز 0.25", text)
        self.assertIn("مطابق 0.00", self.papers(self.close(0)["id"])[0])

    def test_a_hundred_of_them_are_seen_in_the_month(self):
        for _ in range(100):
            self.close(-24)
        self.close(24), self.close(0), self.close(-500, "خمسة ناقصة"), self.close(300, "تلاتة زيادة")
        self.close(-25, "ربع ناقص"), self.close(25, "ربع زيادة")            # the first that count as short and as over, in both reports
        day = today()
        r = owner.shift_closings(self.db, self.ctx, day, day)
        self.assertEqual(r["totals"], {"n": 106, "short_n": 2, "short": -525, "over_n": 2, "over": 325,
                                       "small_n": 101, "small": -2376, "net": -2576})
        self.assertEqual(sum(x["difference"] for x in r["rows"]), r["totals"]["net"])
        me = owner.staff_performance(self.db, self.ctx, day, day)["rows"][0]
        self.assertEqual((me["shifts"], me["short_n"], me["difference"], me["small"]), (106, 2, -2576, -2376))
        self.assertEqual(day_review(self.db, self.ctx, day)["drawer"]["difference"], -2576)
        self.assertEqual(len(self.alerts()), 4)

    def test_the_screens_draw_the_line_where_the_server_does(self):
        js = (Path(__file__).parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^const SMALL_DIFF = (\d+);", js, re.M), [str(SMALL_DIFFERENCE)])


FLOW = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}, errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  p.on('dialog', (d) => d.accept());                                          // what stays and what moves
  const words = (s) => s.replace(/\s+/g, ' ').trim();
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/shift');
  await p.waitForSelector('#shClose');
  // 2,033.25, with all the change the next shift needs in it
  for (const [d, n] of [[20000, 4], [10000, 3], [5000, 7], [2000, 11], [1000, 21], [500, 20], [100, 53], [25, 1]]) await p.fill(`#shClose [data-d="${d}"]`, String(n));
  await p.waitForFunction(() => document.querySelector('#shSplit').innerText.trim());
  await p.click('#shClose button.btn.big');                                    // no note written
  await p.waitForSelector('#shNew', { timeout: 8000 });
  out.closed = words(await p.locator('.result').first().innerText());
  out.good = await p.locator('.result').first().evaluate((x) => x.className);
  if (shot) await p.screenshot({ path: shot + '-closed.png' });
  await p.click('#shNew');
  await p.waitForSelector('#shHist tbody tr');
  out.list = await p.$$eval('#shHist tbody tr', (trs) => trs.map((tr) => [tr.children[6].innerText.replace(/\s+/g, ' ').trim(), !!tr.querySelector('.shHunt')]));
  if (shot) await p.screenshot({ path: shot + '-list.png', fullPage: true });
  await p.evaluate(() => localStorage.setItem('ownerRep', 'shifts'));
  await p.goto(base + '/#/owner-reports');
  await p.waitForSelector('#orBox .totals');
  out.boxes = await p.$$eval('#orBox .totals > div', (x) => x.map((y) => y.innerText.replace(/\s+/g, ' ').trim()));
  if (shot) await p.screenshot({ path: shot + '-report.png', fullPage: true });
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheScreens(_Base):
    """66.66 is sold in cash and one strip of it comes back for 33.33: no coin makes the 33.33 that is left."""
    SHOT = ""                                            # a path here keeps pictures of the screens while working on them

    def test_the_close_and_the_lists(self):
        self.close(-500, "خمسة ناقصة")
        self.cd.open(self.ctx, FULL)
        s, item = Sales(self.db), cat.create_item(self.db, self.ctx, {"name_en": "Oddex 10 mg 20 tab", "pack_size": 2, "public_price": 6666})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=10, movement_type="purchase", unit_cost=Decimal("20"),
                              batch_id=inv.get_or_create_batch(self.db, self.ctx, item, "O1", "2031-01-31"))
        sid = s.create(self.ctx)
        d = s.add_line(self.ctx, sid, item, units=2)
        d = s.complete(self.ctx, sid, payments=[{"method": "cash", "amount": d["total"]}])
        s.return_items(self.ctx, sid, {d["lines"][0]["id"]: 1}, refund_method="cash", reason="مرتجع")
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], FULL + 3333)          # and 33.25 is the nearest he can count
        out = run_node(self, FLOW, "owner", OWNER_PW, self.SHOT)
        self.assertEqual(out["errors"], [])
        self.assertEqual((out["closed"], out["good"]), ("✓ الخزينة مطابقة قروش ناقصة 0.08", "result b-ok"))
        self.assertEqual(out["list"], [["✓ مطابق قروش ناقصة 0.08", False], ["✕ عجز 5.00", True]])
        self.assertEqual(self.db.one("SELECT difference, close_note FROM cash_shifts ORDER BY opened_at DESC LIMIT 1")["difference"], -8)
        self.assertEqual([x for x in out["boxes"] if "ربع" in x or "العجز" in x], ["العجز -5.00 1 شيفت", "فروق أقل من ربع جنيه -0.08 1 شيفت"])


if __name__ == "__main__":
    unittest.main()

"""«دوّر على الفرق» names the everyday causes from the size of the difference (app/finance/drawer_clues.py).

Each test is one shift that went wrong in a known way, on made-up data: the clue that fits has to be there, and a
clue that does not fit must not be, because a wrong name sends the owner after the wrong person.
"""
from dataclasses import replace

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import people
from app.core.errors import Forbidden
from app.finance import drawer_clues
from app.purchasing.service import Purchasing
from app.sales import registers
from app.sales.cash import DENOMINATIONS
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H
from tests.test_cashier_v2 import PW, V2


def notes(amount):
    out = {}
    for d in DENOMINATIONS:
        if amount // d:
            out[str(d)] = amount // d
        amount %= d
    return out


class Base(V2):
    http_login = APICase.http_login

    def setUp(self):
        super().setUp()
        s = replace(config.load(), upload_dir=self.tmp / "up", data_dir=self.tmp, backup_dir=self.tmp / "backups")
        self.app = create_app(self.db, s, Purchasing(self.db, s))
        self.c = TestClient(self.app)

    def sell(self, method="cash", ctx=None, units=2):
        d = self.draft(ctx, units)
        pay = {"method": method, "amount": d["total"]}
        if method != "cash":
            pay["channel_id"] = self.visa
        return self.done(d, [pay], ctx)

    def close(self, really, ctx=None, float_left=0):
        r = self.cd.close(ctx or self.ctx, denominations=notes(really), note="تجربة", float_left=float_left,
                          float_ack=True, handover=False)
        return r["id"]

    def clues(self, sid, ctx=None):
        return {c["kind"]: c for c in drawer_clues.find(self.db, ctx or self.ctx, sid)}

    def long_ago(self, sale):
        """The invoice belongs to the middle of the shift, not to its last minutes."""
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at='2026-01-01T10:00:00.000000Z' WHERE id=?", (sale["id"],))


class TestClues(Base):
    def test_a_shift_that_matches_or_is_open_has_no_clue(self):
        self.sell()
        self.assertEqual(self.clues(self.cd.summary(self.ctx)["id"]), {})
        self.assertEqual(self.clues(self.close(14000)), {})

    def test_a_card_invoice_written_as_cash(self):
        wrong, other = self.sell(), self.sell(units=1)
        self.long_ago(wrong)
        self.long_ago(other)
        got = self.clues(self.close(10000 + 2000))
        self.assertEqual([s["id"] for s in got["cash_was_not"]["sales"]], [wrong["id"]])
        self.assertNotIn("while_counting", got)

    def test_a_cash_invoice_written_as_card(self):
        wrong = self.sell("card")
        self.sell("card", units=1)
        got = self.clues(self.close(10000 + 4000))
        self.assertEqual([s["id"] for s in got["other_was_cash"]["sales"]], [wrong["id"]])
        self.assertNotIn("no_payout", got)                    # money too many is not an expense forgotten

    def test_two_sales_during_the_count(self):
        self.long_ago(self.sell(units=4))
        a, b = self.sell(), self.sell(units=1)
        got = self.clues(self.close(10000 + 8000))
        self.assertEqual({s["id"] for s in got["while_counting"]["sales"]}, {a["id"], b["id"]})

    def test_two_tills_over_one_drawer(self):
        two = replace(self.ctx, register_id=registers.save(self.db, self.ctx, {"name": "الفرعي"})["id"])
        self.cd.open(two, 0)
        self.sell(ctx=two)
        first = self.close(14000)
        self.assertNotIn("other_till", self.clues(first))      # the second till is still open
        second = self.close(0, two)
        self.assertEqual(self.clues(second)["other_till"]["difference"], 4000)
        self.assertEqual(self.clues(first)["other_till"]["register_name"], "الفرعي")
        people.add_user(self.db, self.ctx, username="asst", full_name="منى", password=PW, role_code="assistant")
        self.assertNotIn("other_till", self.clues(first, self.login("asst", PW)))   # another till is not his

    def test_an_opening_balance_typed_wrong(self):
        self.cd.close(self.ctx, denominations={"5000": 1, "2000": 2, "1000": 1}, note="تجربة", float_left=7000,
                      float_ack=True, handover=False)
        self.cd.open(self.ctx, 9000)
        got = self.clues(self.close(7000, float_left=7000))
        self.assertEqual((got["opening"]["opening_cash"], got["opening"]["float_left"]), (9000, 7000))
        self.cd.open(self.ctx, 7500)
        self.assertNotIn("opening", self.clues(self.close(6000)))     # typed wrong too, by another amount

    def test_one_note(self):
        self.assertEqual(self.clues(self.close(8000))["one_note"], {"kind": "one_note", "note": 2000, "read_as": None})
        self.cd.open(self.ctx, 10000)
        self.assertEqual(self.clues(self.close(13000))["one_note"], {"kind": "one_note", "note": 5000, "read_as": 2000})
        self.cd.open(self.ctx, 10000)
        self.assertNotIn("one_note", self.clues(self.close(9925)))

    def test_no_expense_was_written(self):
        self.assertIn("no_payout", self.clues(self.close(9925)))
        self.cd.open(self.ctx, 10000)
        self.cd.movement(self.ctx, 1000, "payout", "شاي")
        self.assertNotIn("no_payout", self.clues(self.close(8925)))

    def test_it_reads_only_and_another_pharmacy_gets_nothing(self):
        sid = self.close(8000)
        before = self.db.one("SELECT * FROM cash_shifts WHERE id=?", (sid,))
        _, other = self.second_tenant()
        self.assertEqual(drawer_clues.find(self.db, other, sid), [])
        self.clues(sid)
        self.assertEqual(dict(self.db.one("SELECT * FROM cash_shifts WHERE id=?", (sid,))), dict(before))

    def test_the_route_keeps_the_hunts_own_door(self):
        sid = self.close(8000)
        self.http_login()
        hunt = self.c.get(f"/api/cash/shifts/{sid}/hunt").json()
        self.assertIn("one_note", [c["kind"] for c in hunt["clues"]])
        self.assertEqual(hunt["hints"], [], "no «no visible cause» next to an amount that fits")
        people.add_user(self.db, self.ctx, username="asst", full_name="منى", password=PW, role_code="assistant")
        self.http_login("asst", PW)
        self.assertEqual(self.c.get(f"/api/cash/shifts/{sid}/hunt", headers=H).status_code, Forbidden.status)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shots] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  p.on('pageerror', (e) => { out.error = e.message; });
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.setViewportSize({ width: 390, height: 844 });
  await p.goto(base + '/#/shift');
  await p.locator('.shHunt').first().click();
  await p.waitForSelector('#shClues li');
  out.clues = await p.locator('#shClues li').allInnerTexts();
  out.link = await p.locator('#shClues a').first().getAttribute('href');
  out.wide = await p.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (shots) await p.locator('#shHuntOut').screenshot({ path: shots + '/clues-390.png' });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e.message); process.exit(1); });
"""


@needs_browser
class TestTheScreen(Base):
    def test_the_owner_reads_where_to_look_first(self):
        import os
        sale = self.sell()
        self.close(10000)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, os.environ.get("STM_SHOT_DIR", ""))
        self.assertNotIn("error", out)
        self.assertEqual(out["link"], f"#/sales/{sale['id']}")
        self.assertIn("أثناء العدّ", out["clues"][0])
        self.assertIn("جهاز البطاقات", out["clues"][1])
        self.assertEqual(out["wide"], 0)

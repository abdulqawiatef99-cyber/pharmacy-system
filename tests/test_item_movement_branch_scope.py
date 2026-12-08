"""Review P2 on #704 (manager 08/12/2026): the item card's movement report can read this branch alone.

The card's «الرصيد» counts this branch's lots, while the report under it read every branch of the pharmacy
(`branch_id IN (SELECT id FROM branches ...)` in `app/catalog/card.py`). With one branch the two numbers agree;
with a second branch the report would add the other branch in. The report now takes a `scope`: «all» — the default,
the number it has always shown — and «branch» — this branch alone, the stock the card counts.

Display and reads only: nothing here writes stock, money or a movement. Synthetic data only.
"""
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import card
from app.catalog import service as cat
from app.core.errors import ValidationFailed
from app.db import new_id
from app.inventory import service as inv
from app.sales.service import local_today
from tests.helpers import DBTestCase, today
from tests.test_api import APICase, H

APP_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"
EXP = (local_today() + timedelta(days=400)).isoformat()


class Base(DBTestCase):
    """One item: 20 units bought in this branch, 7 more bought in a second branch of the same pharmacy."""

    def setUp(self):
        super().setUp()
        self.pan = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "pack_size": 2,
                                                       "public_price": 4000}, barcodes=["6221025012345"])
        with self.db.transaction():
            self.lot = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", EXP)
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=self.lot,
                              movement_type="purchase", unit_cost=Decimal("15"))
        self.other = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)",
                            (self.other, self.ctx.org_id, "فرع تاني"))
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=7, batch_id=self.lot,
                              movement_type="purchase", unit_cost=Decimal("15"), branch_id=self.other)

    def moves(self, **kw):
        return card.movements(self.db, self.ctx, self.pan, today(), today(), **kw)

    def card_units(self):
        return card.card(self.db, self.ctx, self.pan)["stock_qty"]


class TestTheDefaultKeepsTheNumbersItAlwaysShowed(Base):
    def test_the_default_reads_every_branch_and_says_so(self):
        m = self.moves()
        self.assertEqual(m["scope"], "all")
        self.assertEqual((m["opening"], m["closing"]), (0, 27))          # 20 here + 7 in the other branch
        self.assertEqual([r["qty_delta"] for r in m["rows"]], [20, 7])
        self.assertEqual(m["branches"], 2)

    def test_an_empty_scope_is_the_default_and_an_unknown_one_is_refused(self):
        self.assertEqual(self.moves(scope="")["scope"], "all")
        self.assertEqual(self.moves(scope=" ")["closing"], 27)
        with self.assertRaises(ValidationFailed):
            self.moves(scope="everywhere")

    def test_the_totals_still_add_every_branch_up(self):
        self.assertEqual({t["type"]: t["qty"] for t in self.moves()["totals"]}, {"purchase": 27})


class TestThisBranchAloneIsTheCard(Base):
    def test_this_branch_alone_is_the_number_the_card_shows(self):
        m = self.moves(scope="branch")
        self.assertEqual(m["scope"], "branch")
        self.assertEqual((m["opening"], m["closing"]), (0, 20))
        self.assertEqual([r["qty_delta"] for r in m["rows"]], [20])
        self.assertEqual(m["closing"], self.card_units())                # the two screens agree on the same item

    def test_the_totals_follow_the_scope(self):
        self.assertEqual({t["type"]: t["qty"] for t in self.moves(scope="branch")["totals"]}, {"purchase": 20})

    def test_the_other_branchs_movement_never_moves_this_branchs_balance(self):
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=-3, batch_id=self.lot,
                              movement_type="sale", branch_id=self.other)
        m = self.moves(scope="branch")
        self.assertEqual((m["opening"], m["closing"]), (0, 20))          # the -3 belongs to the other branch
        self.assertEqual([r["qty_delta"] for r in m["rows"]], [20])
        self.assertEqual(self.moves()["closing"], 24)                    # every branch: 20 + 7 - 3

    def test_the_switch_can_name_the_branch_it_reads(self):
        name = self.db.one("SELECT name FROM branches WHERE id=?", (self.ctx.branch_id,))["name"]
        self.assertEqual(self.moves()["branch_name"], name)

    def test_the_branch_name_never_comes_from_another_pharmacy(self):
        # Codex P1 on #710: the name is read inside this pharmacy's own organization, like every other read here
        from dataclasses import replace
        foreign_org, foreign_branch = new_id(), new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO organizations (id, org_type, name) VALUES (?, 'pharmacy', 'Other pharmacy')",
                            (foreign_org,))
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)",
                            (foreign_branch, foreign_org, "فرع صيدلية تانية"))
        m = card.movements(self.db, replace(self.ctx, branch_id=foreign_branch), self.pan, today(), today())
        self.assertIsNone(m["branch_name"])

    def test_an_install_with_no_branch_reads_every_branch(self):
        from dataclasses import replace
        m = card.movements(self.db, replace(self.ctx, branch_id=None), self.pan, today(), today(), scope="branch")
        self.assertEqual((m["scope"], m["closing"]), ("all", 27))        # nothing to filter, and it says so

    def test_the_report_writes_nothing(self):
        before = self.db.one("SELECT count(*) n, coalesce(sum(qty_delta),0) q FROM stock_movements"
                             " WHERE org_id=?", (self.ctx.org_id,))
        self.moves()
        self.moves(scope="branch")
        after = self.db.one("SELECT count(*) n, coalesce(sum(qty_delta),0) q FROM stock_movements"
                            " WHERE org_id=?", (self.ctx.org_id,))
        self.assertEqual((after["n"], after["q"]), (before["n"], before["q"]))


class TestTheRoute(APICase):
    def test_the_route_passes_the_scope_and_refuses_an_unknown_one(self):
        self.http_login()
        d = today()
        r = self.c.get(f"/api/items/{self.pan}/movements?from={d}&to={d}", headers=H)
        self.assertEqual((r.status_code, r.json()["scope"]), (200, "all"))
        r = self.c.get(f"/api/items/{self.pan}/movements?from={d}&to={d}&scope=branch", headers=H)
        self.assertEqual((r.status_code, r.json()["scope"]), (200, "branch"))
        r = self.c.get(f"/api/items/{self.pan}/movements?from={d}&to={d}&scope=bogus", headers=H)
        self.assertEqual(r.status_code, 422, r.text)                     # validation_failed


class TestTheScreen(unittest.TestCase):
    """The screen itself, read from app.js: the switch, the note under the table and the export's scope."""

    def setUp(self):
        self.js = APP_JS.read_text(encoding="utf-8")

    def test_the_switch_offers_every_branch_and_this_branch(self):
        self.assertIn('<select id="mvScopeSel"><option value="all">كل الفروع</option>', self.js)
        self.assertIn('<option value="branch">الفرع الحالي', self.js)

    def test_the_switch_is_wired_to_the_read(self):
        self.assertIn("&scope=${encodeURIComponent(mvScope)}", self.js)
        self.assertIn('$("#mvScopeSel")?.addEventListener("change"', self.js)
        self.assertIn('sel.value = mv.scope || "all";', self.js)

    def test_the_screen_says_when_the_view_adds_every_branch_up(self):
        self.assertIn('mv.scope === "all" && mv.branches > 1', self.js)
        self.assertIn("التقرير ده بيجمع كل الفروع، والكارت فوق للفرع الحالي", self.js)

    def test_the_export_names_the_scope_it_was_read_with(self):
        self.assertIn('mv.scope === "branch" ? "الفرع الحالي" : "كل الفروع"', self.js)


if __name__ == "__main__":
    unittest.main()

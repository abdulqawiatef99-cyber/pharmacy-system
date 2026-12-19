"""Owner 20/12/2026: «إظهار للمالك نسبة خصم الأصناف و سعر الشراء او التكلفة».

While he writes a sale invoice the owner sees, on each line, the item's discount percentage and what that line
costs him (the branch's average cost, or the hospital lots' own cost), plus what it leaves. The figures are sent to
the owner's own invoice only: a manager or a cashier — even a manager handed costs.read — gets no cost figure here,
and no price, stock or money rule moves: these are read-only figures for the screen.

Synthetic data only."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from app.catalog import service as cat
from app.core import people
from tests.test_api import H
from tests.test_owner_plan_priority_1_2 import PlanCase

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
PW = "Staff-Pass-2026"


class TestTheOwnersLineFigures(PlanCase):
    def setUp(self):
        super().setUp()
        self.sid = self.draft()
        self.line(self.sid, self.pan, units=2)             # 2 strips at 20.00, cost 15.00 each

    def as_user(self, username, role, grants=()):
        if not self.db.one("SELECT 1 FROM users WHERE username=?", (username,)):
            people.add_user(self.db, self.ctx, username=username, full_name=username, password=PW, role_code=role)
        uid = self.db.one("SELECT id FROM users WHERE username=?", (username,))["id"]
        for perm in grants:
            people.set_exception(self.db, self.ctx, uid, perm, "grant")
        self.c.post("/api/auth/logout", headers=H)
        self.http_login(username, PW)

    def test_the_owner_sees_the_cost_the_margin_and_the_discount_percentage(self):
        d = self.call("GET", f"/api/sales/{self.sid}")
        l = d["lines"][0]
        self.assertEqual(l["qty_base"], 2)
        self.assertEqual(l["cost_unit"], 1500)              # 15.00 per strip, in piasters
        self.assertEqual(l["cost"], 3000)                   # what the two strips cost him
        self.assertEqual(l["net"], 4000)
        self.assertEqual(l["margin"], 1000)                 # 20.00 sold, 15.00 cost
        self.assertEqual(l["line_discount_bp"], 0)          # the percentage is there even with no discount
        self.assertEqual(d["total"], 4000)                  # the invoice's own money is untouched

    def test_a_discount_shows_its_percentage_and_the_cost_stays_exact(self):
        d = self.call("GET", f"/api/sales/{self.sid}")
        lid = d["lines"][0]["id"]
        d = self.call("PATCH", f"/api/sales/{self.sid}/lines/{lid}", json={"discount_bp": 1000})   # 10%
        l = d["lines"][0]
        self.assertEqual(l["line_discount_bp"], 1000)
        self.assertEqual(l["discount"], 400)                # 10% of 40.00
        self.assertEqual(l["net"], 3600)
        self.assertEqual((l["cost"], l["margin"]), (3000, 600))

    def test_a_manager_handed_the_cost_permission_still_reads_no_cost_on_the_invoice(self):
        self.as_user("mgr", "manager", grants=("costs.read",))
        d = self.call("GET", f"/api/sales/{self.sid}")
        self.assertNotIn("cost", d["lines"][0])             # owner only, not a permission anyone can be given
        self.assertNotIn("cost_unit", d["lines"][0])
        self.assertNotIn("margin", d["lines"][0])
        self.assertEqual(d["total"], 4000)

    def test_a_cashier_reads_no_cost_on_his_own_invoice(self):
        self.as_user("cash1", "assistant")
        sid = self.draft()                                 # his own draft: the owner's invoice is not his to open
        self.line(sid, self.pan, units=2)
        d = self.call("GET", f"/api/sales/{sid}")
        self.assertNotIn("cost", d["lines"][0])
        self.assertNotIn("margin", d["lines"][0])
        self.assertEqual(d["lines"][0]["net"], 4000)

    def test_a_line_with_no_recorded_cost_says_so_instead_of_a_made_up_figure(self):
        free = cat.create_item(self.db, self.ctx, {"name_en": "Trial Service", "pack_size": 1,
                                                   "public_price": 2000, "is_service": 1})
        self.line(self.sid, free, packs=1)
        d = self.call("GET", f"/api/sales/{self.sid}")
        l = [x for x in d["lines"] if x["item_id"] == free][0]
        self.assertIn("cost", l)
        self.assertIsNone(l["cost"])
        self.assertIsNone(l["margin"])


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheLineShowsThem(unittest.TestCase):
    """The screen draws the owner's figures from what the server sent — and nothing at all for anyone else."""

    def run_js(self, body):
        m = re.search(r"\nfunction lineOwnerMoney\(.*?\n\}\n", JS, re.S)
        self.assertIsNotNone(m, "lineOwnerMoney is missing")
        src = ("const pct = (bp) => (bp == null ? '0' : String(bp / 100));\n"
               "const money = (p) => (p == null ? '' : (p / 100).toFixed(2));\n" + m.group(0) + body)
        r = subprocess.run([shutil.which("node"), "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_owner_line_reads_discount_cost_and_profit(self):
        out = self.run_js("""const line = { cost: 3000, cost_unit: 1500, qty_base: 2, margin: 1000, line_discount_bp: 1000 };
console.log(JSON.stringify(lineOwnerMoney(line)));""")
        for part in ("10%", "التكلفة", "30.00", "15.00", "الربح", "10.00"):
            self.assertIn(part, out)

    def test_no_cost_sent_means_nothing_is_drawn(self):
        out = self.run_js("""console.log(JSON.stringify(lineOwnerMoney({ cost: undefined })));""")
        self.assertEqual(out, "")

    def test_a_line_without_a_recorded_cost_says_so(self):
        out = self.run_js("""console.log(JSON.stringify(lineOwnerMoney({ cost: null, qty_base: 1, line_discount_bp: 0 })));""")
        self.assertIn("التكلفة مش معروفة", out)
        self.assertIn("0%", out)

    def test_the_cart_draws_it_on_every_line(self):
        self.assertIn("${lineOwnerMoney(l)}", JS)


if __name__ == "__main__":
    unittest.main()

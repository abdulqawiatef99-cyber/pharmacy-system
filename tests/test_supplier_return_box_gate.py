"""The supplier by-box return sits behind its own permission (owner rule 06/12/2026: anything that moves stock or
money stays behind a permission that is off for every role but his). The ungated box return is the one the source
patch adds; this file proves the gate on all four ways in — the service, the cap, the cap route and the save route —
and that the unit path (which existed before) is untouched: a 40-unit return gives the same numbers for a manager
without the permission and for the owner with it.

Reference case for the box numbers: 10 boxes of 20 units bought at 40.00 a box less the 20% line discount = 320.00
on the invoice, so 3 boxes go back at 3 x 32.00 = 96.00 (never 3 x 40.00), 60 units leave the shelf and the
supplier's account drops by the same 96.00. Synthetic data only."""
from dataclasses import replace
from datetime import date, timedelta
import unittest

from starlette.testclient import TestClient

from app import config
from app.catalog import service as cat
from app.core import people
from app.core.errors import Forbidden
from app.core.permissions import DEFAULT_ROLES
from app.inventory import service as inv
from app.procurement import returns, suppliers as sup
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"
FUT = (date.today() + timedelta(days=400)).isoformat()
LOCKED = ("مرتجع المورد بالعلبة مش متفعّل ليك — سيبها بالوحدة زي شاشة المرتجع العادية، "
          "أو اطلب من المالك يفعّلهالك")
# the same figures the unit return must give whoever records it: units off the shelf, piasters credited,
# the invoice's net price a unit, the supplier's balance after, and the two ledger rows.
UNIT_RETURN = {"units": 40, "total": 6400, "unit_value": 160, "on_hand": 160, "balance": 25600,
               "ledger": [32000, -6400]}


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد العلب")
        # 20 units in a box, 40.00 a box for the public
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Box tab", "pack_size": 20, "public_price": 4000})
        self.inv, self.line = self.buy("INV-1", "BB1")
        people.add_user(self.db, self.ctx, username="mgr1", full_name="Manager", password=PW, role_code="manager")

    def buy(self, no, batch_no):
        """10 boxes at 32.00 net each (40.00 less the 20% line discount) = 320.00."""
        inv_id = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, inv_id)["invoice"]["version"]
        self.p.update_header(self.ctx, inv_id, {"invoice_no": no, "invoice_date": date.today().isoformat(),
                                                "extra_discount": 0}, v)
        v = self.p.get(self.ctx, inv_id)["invoice"]["version"]
        self.p.add_line(self.ctx, inv_id, {"item_id": self.item, "qty": 10, "bonus_qty": 0,
                                           "public_price": 4000, "discount_bp": 2000, "unit_net_price": 3200,
                                           "line_total": 32000, "batch_no": batch_no, "expiry_date": FUT}, v)
        d = self.p.get(self.ctx, inv_id)
        self.p.approve(self.ctx, inv_id, d["invoice"]["version"])
        line = next(l for l in returns.from_invoice(self.db, self.ctx, self.sup, no)["lines"]
                    if l["item_id"] == self.item)
        return inv_id, line

    def batch(self):
        return self.db.one("SELECT batch_id FROM stock_movements WHERE org_id=? AND item_id=? AND movement_type='purchase'"
                           " ORDER BY rowid DESC LIMIT 1", (self.ctx.org_id, self.item))["batch_id"]

    def on_hand(self):
        return inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.item, self.batch())

    def balance(self):
        return self.db.one("SELECT coalesce(sum(amount),0) b FROM supplier_ledger WHERE supplier_id=?",
                           (self.sup,))["b"]

    def ledger(self):
        return [r["amount"] for r in self.db.all("SELECT amount FROM supplier_ledger WHERE supplier_id=? ORDER BY rowid",
                                                 (self.sup,))]

    def state(self):
        """Everything the gate must leave alone: the shelf, the supplier's account, the return, its lines, the
        ledger and the stock movements."""
        return (self.on_hand(), self.balance(), self.ledger(),
                self.db.one("SELECT count(*) n FROM supplier_returns")["n"],
                self.db.one("SELECT count(*) n FROM supplier_return_lines")["n"],
                self.db.one("SELECT count(*) n FROM stock_movements WHERE movement_type='supplier_return'")["n"])

    def box_return(self, ctx, packs):
        return returns.create(self.db, ctx, self.sup,
                              [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": packs,
                                "reason": "expired"}])

    def unit_return(self, ctx, units):
        return returns.create(self.db, ctx, self.sup,
                              [{"item_id": self.item, "batch_id": self.batch(), "qty_base": units,
                                "reason": "expired"}])


class TestAnExistingPharmacyGetsTheKey(Base):
    """Review 3 (06/12), S1: «DEFAULT_ROLES is not in the patch». The owner's default is every permission, so the
    key is there; what must hold is that a pharmacy created BEFORE the key existed gets it on the next start (the
    roles sync), the owner's role included, and that nobody else does. Shown with an owner role row written the
    way an older program wrote it, and a stale roles_version."""

    def test_the_sync_gives_the_old_owner_role_the_key_and_no_one_else(self):
        import json
        from app.core import accounts
        from app.core.permissions import PERMISSIONS
        old = [p for p in PERMISSIONS if p != "purchases.return_by_box"]
        mgr_before = json.loads(self.db.one("SELECT permissions FROM roles WHERE org_id=? AND code='manager'",
                                            (self.ctx.org_id,))["permissions"])
        with self.db.transaction():
            self.db.execute("UPDATE roles SET permissions=? WHERE org_id=? AND code='owner'",
                            (json.dumps(old), self.ctx.org_id))
            self.db.execute("UPDATE org_settings SET value='2026-11-01-before-the-key' WHERE org_id=? AND key='roles_version'",
                            (self.ctx.org_id,))
        accounts.sync_system_roles(self.db)
        got = lambda code: json.loads(self.db.one("SELECT permissions FROM roles WHERE org_id=? AND code=?",
                                                  (self.ctx.org_id, code))["permissions"])
        self.assertIn("purchases.return_by_box", got("owner"))
        for code in ("manager", "pharmacist", "assistant"):
            self.assertNotIn("purchases.return_by_box", got(code), code)
        self.assertEqual(got("manager"), mgr_before)           # and the manager's role did not move
        self.assertTrue(self.login("owner", OWNER_PW).can("purchases.return_by_box"))


class TestDefaults(unittest.TestCase):
    def test_the_box_return_is_the_owners_alone(self):
        # DEFAULT_ROLES[role] is (label, permissions, discount limit): the permissions are [1]
        self.assertIn("purchases.return_by_box", DEFAULT_ROLES["owner"][1])
        self.assertIn("purchases.approve", DEFAULT_ROLES["manager"][1])     # the manager can approve, and still not box
        for role in ("manager", "pharmacist", "assistant"):
            self.assertNotIn("purchases.return_by_box", DEFAULT_ROLES[role][1], role)


class TestLocked(Base):
    def test_a_manager_who_may_approve_is_refused_by_the_service_and_nothing_moves(self):
        mgr = self.login("mgr1", PW)
        self.assertTrue(mgr.can("purchases.approve"))
        self.assertFalse(mgr.can("purchases.return_by_box"))
        before = self.state()
        with self.assertRaises(Forbidden) as e:
            self.box_return(mgr, 1)
        self.assertEqual(e.exception.message, LOCKED)
        self.assertEqual(e.exception.code, "box_return_locked")
        self.assertEqual(e.exception.details, {"permission": "purchases.return_by_box"})
        self.assertEqual(self.state(), before)

    def test_the_cap_is_refused_for_a_role_without_the_permission(self):
        mgr = self.login("mgr1", PW)
        with self.assertRaises(Forbidden) as e:
            returns.cap_for(self.db, mgr, self.sup, self.item, self.batch())
        self.assertEqual(e.exception.details.get("permission"), "purchases.return_by_box")
        cap = returns.cap_for(self.db, self.ctx, self.sup, self.item, self.batch())      # the owner still gets it
        self.assertEqual((cap["pack_size"], cap["left_boxes"], cap["left_units"], cap["box_value"]),
                         (20, 10, 200, 3200))

    def test_the_cap_route_and_the_save_route_both_answer_403_and_save_nothing(self):
        c = TestClient(self.app)
        self.http_login("mgr1", PW, client=c)
        batch = self.batch()
        cap = c.get(f"/api/supplier-returns/cap?supplier={self.sup}&item={self.item}&batch={batch}", headers=H)
        self.assertEqual(cap.status_code, 403, cap.text)
        self.assertEqual(cap.json()["error"]["details"]["permission"], "purchases.return_by_box")
        before = self.state()
        r = c.post("/api/supplier-returns", headers=H,
                   json={"supplier_id": self.sup, "lines": [{"item_id": self.item, "batch_id": batch,
                                                             "qty_packs": 1, "reason": "expired"}]})
        self.assertEqual(r.status_code, 403, r.text)
        body = r.json()["error"]
        self.assertEqual((body["message"], body["code"]), (LOCKED, "box_return_locked"))
        self.assertEqual(body["details"], {"permission": "purchases.return_by_box"})
        self.assertEqual(self.state(), before)


class TestUnlocked(Base):
    def test_three_boxes_by_the_numbers(self):
        r = self.box_return(self.ctx, 3)
        self.assertEqual(r["total"], 9600)                                  # 3 x 32.00, never 3 x 40.00
        self.assertEqual([(l["qty_base"], l["unit_value"]) for l in r["lines"]], [(60, 160)])
        self.assertEqual(self.on_hand(), 140)                               # 200 - 60
        self.assertEqual(self.balance(), 22400)                             # 320.00 - 96.00
        self.assertEqual(self.ledger(), [32000, -9600])


class TestUnitPathUntouched(Base):
    def check_unit_return(self, ctx):
        r = self.unit_return(ctx, UNIT_RETURN["units"])
        self.assertEqual(r["total"], UNIT_RETURN["total"])
        self.assertEqual([(l["qty_base"], l["unit_value"]) for l in r["lines"]],
                         [(UNIT_RETURN["units"], UNIT_RETURN["unit_value"])])
        self.assertEqual(self.on_hand(), UNIT_RETURN["on_hand"])
        self.assertEqual(self.balance(), UNIT_RETURN["balance"])
        self.assertEqual(self.ledger(), UNIT_RETURN["ledger"])

    def test_a_unit_return_with_the_permission_off(self):
        mgr = self.login("mgr1", PW)
        self.assertFalse(mgr.can("purchases.return_by_box"))
        self.check_unit_return(mgr)

    def test_the_same_unit_return_with_the_permission_on(self):
        self.assertTrue(self.ctx.can("purchases.return_by_box"))
        self.check_unit_return(self.ctx)

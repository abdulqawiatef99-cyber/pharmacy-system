"""Codex audit 10/12/2026, H4 (P1): both branches can map to the same customer, so one invoice is on both claims.

The claim is per branch and per customer, and nothing stopped the owner from picking the same customer for Shibin
and for Mit Khalaf. An invoice to that customer is then carried by both branches' claims: on 45b2034 a 80.00
hospital-store invoice was charged on the Shibin claim and again on the Mit Khalaf claim, 160.00 for one sale.

Each branch has its own customer now. The setting refuses a customer the other branch already has - including the
one the other branch falls back to from the E-Stock code - and a claim refuses while the two branches still share
one, so a pair saved before this guard cannot keep double-charging. Which branch to change is the owner's call,
and the message says so.

Synthetic data only.
"""
import json

from app.core.errors import Conflict
from app.db import new_id
from app.reports import hikma_claim as hk
from tests.test_m109_hikma_reversal_once import ReversalCase


class TestOneCustomerPerBranch(ReversalCase):
    def customer(self, name, code):
        cid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (cid, self.ctx.org_id, name, 10_000_000, f"كود إي ستوك: {code}"))
        return cid

    def test_the_second_branch_cannot_take_the_first_branchs_customer(self):
        """Shibin is the code-50 customer (`self.cust`). Setting Mit Khalaf to it is refused, and Mit Khalaf is
        left as it was (no customer at all)."""
        with self.assertRaises(Conflict) as e:
            hk.save_settings(self.db, self.ctx, "mitkhalaf", self.cust, 1_000_000)
        self.assertEqual(e.exception.code, "hikma_customer_shared")
        self.assertIsNone(hk.settings(self.db, self.ctx.org_id)["mitkhalaf"]["customer_id"])

    def test_and_the_other_way_round(self):
        other = self.customer("مستشفى ميت خلف", 10)
        hk.save_settings(self.db, self.ctx, "mitkhalaf", other, 1_000_000)
        with self.assertRaises(Conflict) as e:
            hk.save_settings(self.db, self.ctx, "shibin", other, 1_000_000)
        self.assertEqual(e.exception.code, "hikma_customer_shared")
        self.assertEqual(hk.settings(self.db, self.ctx.org_id)["shibin"]["customer_id"], self.cust)

    def test_a_branch_cannot_take_the_customer_the_other_branch_falls_back_to(self):
        """Mit Khalaf has no customer saved: it falls back to the E-Stock code 10 customer. Giving Shibin that
        same customer would put both branches on one customer without either being saved twice."""
        other = self.customer("مستشفى ميت خلف", 10)
        self.assertEqual(hk.settings(self.db, self.ctx.org_id)["mitkhalaf"]["customer_id"], other)
        with self.assertRaises(Conflict) as e:
            hk.save_settings(self.db, self.ctx, "shibin", other, 1_000_000)
        self.assertEqual(e.exception.code, "hikma_customer_shared")

    def test_a_claim_refuses_while_the_two_branches_still_share_a_customer(self):
        """A pair saved before this guard (or by an older version) must not keep charging the same invoice twice:
        the claim refuses and names the two branches, and the owner picks which customer to change."""
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?)"
                            " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                            (self.ctx.org_id, hk.KEY,
                             json.dumps({"mitkhalaf": {"customer_id": self.cust, "advance": 1_000_000}})))
        with self.assertRaises(Conflict) as e:
            hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.assertEqual(e.exception.code, "hikma_customer_shared")
        with self.assertRaises(Conflict):                    # and the write is refused with it
            self.issue("2026-01-01", "2026-01-31")
        self.assertEqual(self.db.all("SELECT id FROM hikma_claims"), [])

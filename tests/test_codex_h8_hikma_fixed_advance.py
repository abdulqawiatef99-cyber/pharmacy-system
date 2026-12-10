"""Codex H8 (10/12/2026): the advance is the agreed 10,000 EGP a branch, not a setting.

The claim takes the agreed advance off the period and adds the next one; the module's own rule is 10,000 a branch.
It could be changed from the settings screen (and stored per branch), so a period could be taken off by 12,000
instead of 10,000 and the net came out 2,000 off the agreed figure, with nothing on the claim or the screen saying
which periods used which advance. The advance is now the agreed 1,000,000 piastres on every branch: the screen
cannot set another, and a value an older version saved is not used.

Every test here fails on the commit before this patch and passes after it.
"""
import json
import unittest
from app.core.errors import Conflict
from app.reports import hikma_claim as hk
from tests.test_m109_hikma_reversal_once import ReversalCase
from tests.test_owner_plan_priority_1_2 import PlanCase


class TestTheAdvanceIsTheAgreedTenThousand(ReversalCase):
    def test_another_advance_is_refused_at_the_settings(self):
        """The screen's own call, 12,000 instead of 10,000: refused, and the branch keeps the agreed figure."""
        with self.assertRaises(Conflict) as e:
            hk.save_settings(self.db, self.ctx, "shibin", self.cust, 1_200_000)
        self.assertEqual(e.exception.code, "hikma.advance_fixed")
        self.assertEqual(hk.settings(self.db, self.ctx.org_id)["shibin"]["advance"], 1_000_000)

    def test_the_agreed_advance_is_still_saved(self):
        """10,000 is accepted (the screen sends it on every save), so a normal save is not an error."""
        hk.save_settings(self.db, self.ctx, "shibin", self.cust, hk.DEFAULT_ADVANCE)
        st = hk.settings(self.db, self.ctx.org_id)
        self.assertEqual((st["shibin"]["customer_id"], st["shibin"]["advance"]), (self.cust, 1_000_000))

    def test_an_advance_an_older_version_saved_is_not_used(self):
        """A pharmacy that saved 12,000 before this patch: the next claim still takes the agreed 10,000, so the net
        is the agreed one - 2,000 more than the stored figure would have made it."""
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                            " DO UPDATE SET value=excluded.value",
                            (self.ctx.org_id, hk.KEY, json.dumps({"shibin": {"customer_id": self.cust,
                                                                             "advance": 1_200_000}})))
        self.sell(units=1)
        r = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.assertEqual(r["advance"], 1_000_000)
        self.assertEqual(r["net"], r["due"] - 1_000_000)
        self.assertEqual(r["next_advance"], 1_000_000)


class TestTheAdvanceThroughTheScreen(PlanCase):
    def test_the_screen_cannot_set_another_advance(self):
        cust = self.call("POST", "/api/customers", 201, json={"name": "مستشفى تجربة"})["id"]
        self.call("PUT", "/api/settings/hikma-claim", 409,
                  json={"branch": "shibin", "customer_id": cust, "advance": 1_200_000})
        self.assertEqual(self.call("GET", "/api/settings/hikma-claim")["shibin"]["advance"], 1_000_000)
        # and the screen's own save - the customer, the agreed advance - still goes through
        self.call("PUT", "/api/settings/hikma-claim", json={"branch": "shibin", "customer_id": cust,
                                                           "advance": 1_000_000})
        self.assertEqual(self.call("GET", "/api/settings/hikma-claim")["shibin"]["customer_id"], cust)


if __name__ == "__main__":
    unittest.main()

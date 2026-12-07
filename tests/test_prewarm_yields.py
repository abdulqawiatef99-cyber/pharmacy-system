"""The start-up warm-up of the name index gives the processor back between slices of names, so the cashier's own
searches are not stuck behind it (30,000 items: a name search took 129 ms median while it ran, 26 ms idle).
A search that needs the index at once (nobody else is waiting for the warm-up) builds it without pauses."""
from unittest import mock

from app.catalog import matching, service as cat
from tests.helpers import DBTestCase


class PrewarmYields(DBTestCase):
    def setUp(self):
        super().setUp()
        for n in range(7):
            cat.create_item(self.db, self.ctx, {"name_en": f"Yieldtest {n} 10 mg 20 tab", "pack_size": 1,
                                                "public_price": 1000 + n})
        matching.forget(self.ctx.org_id)

    def test_warm_up_pauses_between_slices(self):
        with mock.patch.object(matching, "PREWARM_PAUSE_EVERY", 3), mock.patch.object(matching.time, "sleep") as nap:
            matching.prewarm(self.db)
        self.assertGreaterEqual(nap.call_count, 2)

    def test_a_search_that_builds_the_index_does_not_pause(self):
        with mock.patch.object(matching.time, "sleep", side_effect=AssertionError("paused on a cashier's request")):
            matching.fuzzy_candidates(self.db, self.ctx.org_id, "Yieldtest 3 10 mg 20 tab", 5)

    def test_same_index_either_way(self):
        matching.forget(self.ctx.org_id)
        with mock.patch.object(matching, "PREWARM_PAUSE_EVERY", 2), mock.patch.object(matching.time, "sleep"):
            matching.prewarm(self.db)
        paused = [c.item_id for c in matching.fuzzy_candidates(self.db, self.ctx.org_id, "Yieldtest 3 10 mg 20 tab", 5)]
        matching.forget(self.ctx.org_id)
        plain = [c.item_id for c in matching.fuzzy_candidates(self.db, self.ctx.org_id, "Yieldtest 3 10 mg 20 tab", 5)]
        self.assertEqual(paused, plain)

"""Owner 06/12/2026 (item 20): changing the public price reaches the stock already on the shelf. A price change from
the item card (or any place that PATCHes the item) asks the purchase-invoice question about the existing batches,
«all stock» is the default, «keep» leaves the batches at their printed price, every batch whose price changes has its
own audit row, and the change can be taken back. Price rules (discount, margin, minimum) are not touched.
Synthetic data only."""
import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from app import config
from app.catalog import service as cat
from app.core import people
from app.core.errors import Conflict, Forbidden, NotFound
from app.core.permissions import DEFAULT_ROLES
from app.inventory import service as inv
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H


class Base(APICase):
    FEATURE = True               # the tests here are about the feature, so they open the gate the owner opens

    def setUp(self):
        super().setUp()
        if self.FEATURE:
            self.gate(True)          # the owner's switch, as he opens it

    def gate(self, on: bool):
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'stock_reprice', ?)"
                            " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                            (self.ctx.org_id, "1" if on else "0"))

    def make(self, name="Synthetic Quick Price", code="6221043010390"):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 3, "public_price": 6900})
        cat.add_barcode(self.db, self.ctx, it, code)
        self.batches = {}
        with self.db.transaction():
            for bn, days in (("B1", 400), ("B2", 700)):
                bt = inv.get_or_create_batch(self.db, self.ctx, it, bn, (date.today() + timedelta(days=days)).isoformat())
                self.db.execute("UPDATE batches SET public_price=6900 WHERE id=?", (bt,))
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=9, batch_id=bt, movement_type="purchase",
                                  unit_cost=Decimal("10"))
                self.batches[bn] = bt
        return it

    def prices(self, it):
        return ({r["batch_no"]: r["public_price"] for r in self.db.all(
            "SELECT batch_no, public_price FROM batches WHERE item_id=?", (it,))},
                self.db.one("SELECT public_price p FROM items WHERE id=?", (it,))["p"])

    def patch(self, it, body):
        self.http_login()
        r = self.c.patch(f"/api/items/{it}", headers=H, json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def patch_raw(self, it, body):
        self.http_login()
        return self.c.patch(f"/api/items/{it}", headers=H, json=body)

    def sale_line_total(self, it):
        self.http_login()
        self.c.post("/api/cash/open", headers=H, json={"opening_cash": 0})
        s = self.c.post("/api/sales", headers=H, json={}).json()
        s = self.c.post(f"/api/sales/{s['id']}/lines", headers=H, json={"item_id": it, "packs": 1}).json()
        return s["total"]

    def audit(self, action):
        return [dict(r) for r in self.db.all("SELECT * FROM audit_log WHERE action=? ORDER BY seq", (action,))]

    def draft_with_line(self, it, public=7500):
        """A draft purchase invoice with one line for `it`, at `public` — the screen the line card opens from."""
        p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")
        inv = p.create_manual(self.ctx, supplier_id=sup)
        p.add_line(self.ctx, inv, {"item_id": it, "qty": 2, "public_price": public, "unit_net_price": 5000,
                                   "line_total": 10000, "batch_no": "B1",
                                   "expiry_date": (date.today() + timedelta(days=500)).isoformat()}, None)
        return inv


class TestStockPrice(Base):
    def test_the_owner_default_is_still_all_stock_when_the_screen_says_so(self):
        it = self.make()
        out = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})   # the question's default
        self.assertEqual(self.prices(it), ({"B1": 7500, "B2": 7500}, 7500))
        self.assertEqual(out["stock_reprice"]["mode"], "all")
        self.assertEqual(len(out["stock_reprice"]["changed"]), 2)
        self.assertEqual(self.sale_line_total(it), 7500)                # the sale takes the batch price: it is new now

    def test_keep_leaves_the_batches_at_their_price(self):
        it = self.make()
        self.patch(it, {"public_price": 7500, "stock_price": {"mode": "keep", "batches": []}})
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 7500))
        self.assertEqual(self.sale_line_total(it), 6900)
        self.assertEqual(self.audit("batch.price_change"), [])          # nothing changed on any batch

    def test_keep_pins_a_batch_that_followed_the_card_price(self):
        it = self.make()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=NULL WHERE id=?", (self.batches["B1"],))
        self.patch(it, {"public_price": 7500, "stock_price": {"mode": "keep", "batches": []}})
        self.assertEqual(self.prices(it)[0]["B1"], 6900)                # it used to sell at the card price: 69.00

    def test_per_batch_changes_only_the_chosen_ones(self):
        it = self.make()
        self.patch(it, {"public_price": 7500, "stock_price": {"mode": "per_batch", "batches": [self.batches["B2"]]}})
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 7500}, 7500))

    def test_a_batch_that_is_not_the_items_is_refused_and_nothing_changes(self):
        it = self.make()
        self.http_login()
        r = self.c.patch(f"/api/items/{it}", headers=H, json={
            "public_price": 7500, "stock_price": {"mode": "per_batch", "batches": ["not-a-batch"]}})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))

    def test_every_changed_batch_has_its_own_audit_row(self):
        it = self.make()
        self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})
        rows = self.audit("batch.price_change")
        self.assertEqual(sorted(r["entity_id"] for r in rows), sorted(self.batches.values()))
        one = rows[0]
        self.assertEqual(json.loads(one["before_json"])["price"], 6900)
        self.assertEqual(json.loads(one["after_json"])["price"], 7500)
        self.assertEqual(len(self.audit("item.stock_reprice")), 1)

    def test_hospital_stock_is_never_repriced(self):
        it = self.make()
        with self.db.transaction():
            hb = inv.get_or_create_batch(self.db, self.ctx, it, "HK", (date.today() + timedelta(days=300)).isoformat())
            self.db.execute("UPDATE batches SET public_price=6900, owner='hospital' WHERE id=?", (hb,))
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=5, batch_id=hb, movement_type="purchase",
                              unit_cost=Decimal("10"))
        self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})
        self.assertEqual(self.db.one("SELECT public_price p FROM batches WHERE id=?", (hb,))["p"], 6900)

    def test_without_the_price_right_nothing_changes(self):
        it = self.make()
        assistant = replace(self.ctx, role_code="assistant", permissions=frozenset(DEFAULT_ROLES["assistant"][1]))
        self.assertFalse(assistant.allowed("items.price"))
        with self.assertRaises(Forbidden):
            cat.update_item(self.db, assistant, it, {"public_price": 7500}, {"mode": "all"})
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))

    def test_service_callers_without_a_choice_keep_the_old_behaviour(self):
        it = self.make()
        cat.update_item(self.db, self.ctx, it, {"public_price": 7500})   # import and other code paths: no question
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 7500))


class TestReviewFixes(Base):
    def test_a_zero_price_says_what_it_did_to_the_stock(self):
        it = self.make()
        out = self.patch(it, {"public_price": 0, "stock_price": {"mode": "all"}})
        self.assertIn("صفر", out["warning"])
        self.assertIn("2", out["warning"])                       # the two batches it zeroed are named
        self.assertEqual(self.prices(it), ({"B1": 0, "B2": 0}, 0))

    def test_the_new_audit_actions_have_arabic_labels_and_a_group(self):
        from app.core.audit import ACTION_LABELS, GROUPS
        for action in ("batch.price_change", "item.stock_reprice", "item.stock_reprice_revert"):
            self.assertIn(action, ACTION_LABELS)
            self.assertNotEqual(ACTION_LABELS[action], action)
        self.assertIn("batch", GROUPS)

    def test_revert_restores_a_card_that_had_no_price_before(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic No Price", "pack_size": 3})
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, self.ctx, it, "N1", (date.today() + timedelta(days=90)).isoformat())
            self.db.execute("UPDATE batches SET public_price=6900 WHERE id=?", (bt,))
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=3, batch_id=bt, movement_type="purchase",
                              unit_cost=Decimal("10"))
        rid = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})["stock_reprice"]["reprice_id"]
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid}).json()
        self.assertTrue(r["card_restored"])
        self.assertIsNone(self.db.one("SELECT public_price p FROM items WHERE id=?", (it,))["p"])
        self.assertEqual(self.db.one("SELECT public_price p FROM batches WHERE id=?", (bt,))["p"], 6900)


class TestRevert(Base):
    def test_a_keep_choice_still_offers_the_revert_for_the_card(self):
        # review 3: with «keep» no batch changes (n = 0), only the card price moves, and «رجوع» used to vanish
        it = self.make()
        out = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "keep"}})
        rid = out["stock_reprice"]["reprice_id"]
        self.assertEqual(self.c.get(f"/api/items/{it}/card").json()["last_reprice"]["reprice_id"], rid)
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["card_restored"])

    def test_revert_puts_the_old_prices_back(self):
        it = self.make()
        out = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})
        rid = out["stock_reprice"]["reprice_id"]
        self.assertEqual(self.c.get(f"/api/items/{it}/card").json()["last_reprice"]["reprice_id"], rid)
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["restored"]), 2)
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))
        self.assertEqual(self.sale_line_total(it), 6900)
        self.assertEqual(len(self.audit("batch.price_change")), 4)          # two changes, two reverts
        self.assertNotIn("last_reprice", self.c.get(f"/api/items/{it}/card").json())
        again = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid})
        self.assertEqual(again.status_code, 409)

    def test_a_batch_changed_again_since_is_left_alone(self):
        it = self.make()
        rid = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})["stock_reprice"]["reprice_id"]
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=8000 WHERE id=?", (self.batches["B1"],))
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid}).json()
        self.assertEqual((len(r["restored"]), len(r["skipped"])), (1, 1))
        self.assertEqual(self.prices(it)[0], {"B1": 8000, "B2": 6900})

    def test_revert_of_a_keep_choice_restores_only_the_card(self):
        it = self.make()
        rid = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "keep", "batches": []}})["stock_reprice"]["reprice_id"]
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid}).json()
        self.assertTrue(r["card_restored"])
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))


class TestReviewV6(Base):
    """Review 06/12/2026 on v5: two money paths and one audit path. A PATCH that never asked about the stock
    repriced every batch; the card shows this branch's stock while a repricing covers every branch; «keep» pinned a
    batch that followed the card price without an audit row and the revert could not give the NULL back; and an old
    repricing could be taken back, leaving the shelf and the card at two prices. Synthetic data only."""

    def test_a_patch_that_never_asked_about_the_stock_is_refused(self):
        # M1: the server could not tell «the screen asked and the user chose all» from «nobody asked»
        it = self.make()
        r = self.patch_raw(it, {"public_price": 7500})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "stock_price_required")
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))     # nothing repriced
        self.assertEqual(self.audit("item.stock_reprice"), [])
        self.assertEqual(self.audit("batch.price_change"), [])

    def test_a_branch_that_sees_no_stock_never_reprices_the_other_branch(self):
        # M1, the real path: the card shows this branch's batches (card.py), a repricing covers every branch
        it = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic Elsewhere", "pack_size": 3, "public_price": 6900})
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)",
                            ("br2", self.ctx.org_id, "فرع تاني"))
        other = replace(self.ctx, branch_id="br2")
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, other, it, "B9", (date.today() + timedelta(days=400)).isoformat())
            self.db.execute("UPDATE batches SET public_price=6900 WHERE id=?", (bt,))
            inv.post_movement(self.db, other, item_id=it, qty_delta=9, batch_id=bt, movement_type="purchase",
                              unit_cost=Decimal("10"))
        self.http_login()
        card = self.c.get(f"/api/items/{it}/card", headers=H).json()
        self.assertEqual(card["batches"], [])                                  # this branch has none of it
        self.assertEqual([(b["id"], b["qty"]) for b in card["reprice_stock"]], [(bt, 9)])   # what a repricing touches
        r = self.patch_raw(it, {"public_price": 7500})                         # the screen saw no stock: says nothing
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.db.one("SELECT public_price p FROM batches WHERE id=?", (bt,))["p"], 6900)

    def test_keep_on_a_batch_that_followed_the_card_is_audited_and_the_revert_gives_the_null_back(self):
        # M2: stored NULL -> 6900 was a price change with no audit row, and the revert left it at 6900
        it = self.make()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=NULL WHERE id=?", (self.batches["B1"],))
        out = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "keep"}})
        pin = [c for c in out["stock_reprice"]["changed"] if c["batch_id"] == self.batches["B1"]]
        self.assertEqual(len(pin), 1, out["stock_reprice"])
        self.assertEqual((pin[0]["old"], pin[0]["new"], pin[0]["stored_old"]), (6900, 6900, None))
        rows = [r for r in self.audit("batch.price_change") if r["entity_id"] == self.batches["B1"]]
        self.assertEqual(len(rows), 1)                                         # the pin has its own audit row
        self.assertEqual(json.loads(rows[0]["before_json"])["price"], 6900)
        self.assertEqual(self.prices(it)[0]["B1"], 6900)                       # it still sells at the old card price
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H,
                        json={"reprice_id": out["stock_reprice"]["reprice_id"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self.db.one("SELECT public_price p FROM batches WHERE id=?", (self.batches["B1"],))["p"])

    def test_only_the_latest_price_change_can_be_taken_back(self):
        # M3: taking back an older change left the shelf and the card at two prices
        it = self.make()
        first = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})["stock_reprice"]["reprice_id"]
        second = self.patch(it, {"public_price": 8000, "stock_price": {"mode": "all"}})["stock_reprice"]["reprice_id"]
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": first})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["error"]["code"], "reprice_not_latest")
        self.assertEqual(self.prices(it), ({"B1": 8000, "B2": 8000}, 8000))    # the shelf and the card still agree
        again = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": second})
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(self.prices(it), ({"B1": 7500, "B2": 7500}, 7500))


class TestReviewV7(Base):
    """Review 06/12/2026 on v6: the answer was asked for before the permission and before the price itself was
    checked, the count included the batches «keep» only pinned, the undo said nothing when the card had been priced
    again since, and the batch rows showed the price they sell at instead of the one they are going to. Synthetic
    data only."""

    def test_a_person_without_the_price_right_is_refused_403_not_asked_about_the_stock(self):
        # 1: the guard ran before the permission, so a pharmacist who may write items got «choose…» instead of 403
        it = self.make()
        people.add_user(self.db, self.ctx, username="ph1", full_name="Pharmacist", password="Staff-Pass-2026",
                        role_code="pharmacist")
        self.http_login("ph1", "Staff-Pass-2026")
        r = self.c.patch(f"/api/items/{it}", headers=H, json={"public_price": 7500})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))

    def test_an_impossible_price_keeps_its_own_message(self):
        # 1: a price above the ceiling and a negative one were answered with «choose how to price the stock»
        it = self.make()
        over = self.patch_raw(it, {"public_price": cat.PRICE_MAX + 1})
        self.assertEqual(over.status_code, 422, over.text)
        self.assertEqual(over.json()["error"]["code"], "public_price_over_ceiling")
        below = self.patch_raw(it, {"public_price": -1})
        self.assertEqual(below.status_code, 422, below.text)
        self.assertNotEqual(below.json()["error"]["code"], "stock_price_required")
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))

    def test_the_same_price_sent_as_text_is_not_a_change_and_asks_nothing(self):
        # 1: "6900" is the card's own price; it was compared as text and answered with «choose…»
        it = self.make()
        out = self.patch(it, {"public_price": "6900"})
        self.assertNotIn("stock_reprice", out)
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))

    def test_a_pin_is_marked_so_the_screens_count_only_the_batches_that_moved(self):
        # 2: «keep» on a batch that followed the card price is a stored change, not a repricing
        it = self.make()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=NULL WHERE id=?", (self.batches["B1"],))
        out = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "keep"}})
        changed = out["stock_reprice"]["changed"]
        self.assertEqual([(c["batch_no"], c["pinned"]) for c in changed], [("B1", True)])
        self.assertEqual([c["batch_no"] for c in changed if not c["pinned"]], [])

    def test_the_card_counts_only_the_batches_whose_price_really_moved(self):
        # v8: the card's «last change moved N batches» still counted the batches «keep» only pinned
        it = self.make()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=NULL WHERE id=?", (self.batches["B1"],))
        self.patch(it, {"public_price": 7500, "stock_price": {"mode": "keep"}})
        self.assertEqual(self.c.get(f"/api/items/{it}/card").json()["last_reprice"]["count"], 0)
        two = self.make(name="Synthetic Quick Price Two", code="6221043010391")
        self.patch(two, {"public_price": 7500, "stock_price": {"mode": "all"}})
        self.assertEqual(self.c.get(f"/api/items/{two}/card").json()["last_reprice"]["count"], 2)

    def test_the_undo_says_when_the_card_moved_on_its_own_since(self):
        # 3: the batches came back, the card did not, and the answer said nothing about it
        it = self.make()
        rid = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})["stock_reprice"]["reprice_id"]
        cat.update_item(self.db, self.ctx, it, {"public_price": 8000})      # another path priced the card since
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual((len(body["restored"]), body["card_restored"], body["card_changed_since"]), (2, False, True))
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 8000))    # and the answer says the card stayed


class TestGateV9(Base):
    """Owner 07/12/2026: moving the new price onto the stock already on the shelf is money, so the whole question
    ships off and he opens it after trying it. Off is the program's behaviour before the feature, exactly.
    Synthetic data only."""

    FEATURE = False

    def test_it_ships_off_and_off_is_the_old_behaviour_exactly(self):
        it = self.make()
        self.http_login()
        setting = self.c.get("/api/settings/stock-price", headers=H).json()
        self.assertFalse(setting["stock_reprice"])
        self.assertEqual(setting["repriced_items"], 0)
        card = self.c.get(f"/api/items/{it}/card").json()
        self.assertNotIn("reprice_stock", card)              # nothing on the card asks about the shelf
        self.assertNotIn("last_reprice", card)               # and nothing offers to take a change back
        out = self.patch(it, {"public_price": 7500})         # a price change with no answer, as it always was
        self.assertNotIn("stock_reprice", out)
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 7500))
        self.assertEqual(self.audit("item.stock_reprice"), [])
        self.assertEqual(self.audit("batch.price_change"), [])
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": "anything"})
        self.assertEqual(r.status_code, 404, r.text)         # nothing to take back while it is off

    def test_the_owner_opens_it_and_the_question_comes_back(self):
        it = self.make()
        self.http_login()
        r = self.c.put("/api/settings/stock-price", headers=H, json={"stock_reprice": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["stock_reprice"])
        self.assertIn("reprice_stock", self.c.get(f"/api/items/{it}/card").json())
        refused = self.patch_raw(it, {"public_price": 7500})
        self.assertEqual(refused.status_code, 422, refused.text)   # silence is not «all»
        self.assertEqual(refused.json()["error"]["code"], "stock_price_required")
        out = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})
        self.assertEqual([c["new"] for c in out["stock_reprice"]["changed"]], [7500, 7500])
        self.assertEqual(self.prices(it), ({"B1": 7500, "B2": 7500}, 7500))

    def test_the_switch_reads_what_it_means(self):
        # v9 review: bool("0") is True, so «0» closed nothing
        self.make()
        self.http_login()
        for raw, want in (("0", False), ("false", False), (0, False), (None, False), ("1", True), ("true", True),
                          ("TRUE", True), (True, True)):
            r = self.c.put("/api/settings/stock-price", headers=H, json={"stock_reprice": raw})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["stock_reprice"], want, raw)

    def test_a_change_made_while_it_was_on_can_be_taken_back_after_it_is_closed(self):
        # v9 review: closing the switch hid «رجوع» and the revert answered not-found, so the shelf stayed repriced
        it = self.make()
        self.gate(True)                       # it was on, and a change was made with it on
        self.http_login()
        rid = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})["stock_reprice"]["reprice_id"]
        self.gate(False)
        card = self.c.get(f"/api/items/{it}/card").json()
        self.assertNotIn("reprice_stock", card)                    # nothing new asks about the shelf
        self.assertEqual(card["last_reprice"]["reprice_id"], rid)   # but the change that was made can be undone
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 6900))
        self.assertEqual(self.c.get("/api/settings/stock-price", headers=H).json()["repriced_items"], 0)

    def test_the_setting_counts_items_not_changes(self):
        # v10 review: one item repriced twice read «2 صنف»
        it = self.make()
        self.gate(True)
        self.http_login()
        self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})
        self.patch(it, {"public_price": 8000, "stock_price": {"mode": "all"}})
        self.assertEqual(self.c.get("/api/settings/stock-price", headers=H).json()["repriced_items"], 1)
        two = self.make(name="Synthetic Quick Price Two", code="6221043010391")
        self.patch(two, {"public_price": 7500, "stock_price": {"mode": "all"}})
        self.assertEqual(self.c.get("/api/settings/stock-price", headers=H).json()["repriced_items"], 2)

    def test_only_the_owner_opens_it(self):
        self.make()
        self.http_login()
        r = self.c.put("/api/settings/stock-price", headers=H, json={"stock_reprice": True})
        self.assertEqual(r.status_code, 200, r.text)
        people.add_user(self.db, self.ctx, username="ph9", full_name="صيدلي", password="Staff-Pass-2345",
                        role_code="pharmacist")
        self.http_login("ph9", "Staff-Pass-2345")
        r = self.c.put("/api/settings/stock-price", headers=H, json={"stock_reprice": False})
        self.assertEqual(r.status_code, 403, r.text)

ROWS = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, itemId] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/items/' + itemId);
  await p.waitForSelector('[data-qprice] [name=qp]');
  await p.locator('[data-qprice] [name=qp]').fill('75');
  await p.waitForSelector('[data-qp-mode]');
  await p.locator('[data-qp-mode]').selectOption('per_batch');
  await p.waitForTimeout(200);
  const rows = await p.evaluate(() => [...document.querySelectorAll('[data-qp-batches] .chk')].map((x) => x.textContent.trim()));
  await p.locator('[data-qprice] [name=qp]').fill('80');       // the rows follow the field
  await p.waitForTimeout(200);
  const after = await p.evaluate(() => [...document.querySelectorAll('[data-qp-batches] .chk')].map((x) => x.textContent.trim()));
  const ticks = await p.evaluate(() => document.querySelectorAll('[data-qp-batches] input:checked').length);
  console.log(JSON.stringify({ rows, after, ticks })); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SAVED = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, itemId] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/items/' + itemId);
  await p.waitForSelector('[data-qprice] [name=qp]');
  await p.locator('[data-qprice] [name=qp]').fill('75');
  await p.waitForSelector('[data-qp-mode]');
  await p.locator('[data-qp-mode]').selectOption('keep');
  const [r] = await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'),
    p.locator('[data-qp-save]').click()]);
  await p.waitForTimeout(300);
  const said = await p.evaluate(() => document.querySelector('#toast')?.textContent || '');
  console.log(JSON.stringify({ status: r.status(), said })); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


OFF = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, itemId] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { dialogs: 0, asked: null, status: 0 };
  await p.goto(base + '/#/items/' + itemId);
  await p.waitForSelector('[data-qprice] [name=qp]');
  await p.locator('[data-qprice] [name=qp]').fill('76');
  p.on('request', (r) => { if (r.method() === 'PATCH' && r.url().includes('/api/items/')) out.asked = r.postData(); });
  const [r] = await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'),
    p.locator('[data-qp-save]').click()]);
  out.status = r.status();
  await p.waitForTimeout(400);
  out.dialogs = await p.evaluate(() => document.querySelectorAll('dialog').length);
  out.price = await p.evaluate(async (id) => (await (await fetch('/api/items/' + id + '/card',
    { headers: { 'X-Requested-With': 'pharm' } })).json()).public_price, itemId);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestGateScreenV10(Base):
    """v9 review, measured on a real screen: with the switch off the card still asked «هيتسعّر إزاي؟», took the
    answer, said «تم الحفظ», and the server dropped it — the till sold at 69 while the card said 76."""

    FEATURE = False

    def test_with_the_switch_off_the_card_asks_nothing_and_sends_nothing_about_the_stock(self):
        it = self.make()
        out = run_node(self, OFF, "owner", OWNER_PW, it)
        self.assertEqual(out["status"], 200, out)
        self.assertEqual(out["dialogs"], 0, out)                      # no question about the shelf
        self.assertNotIn("stock_price", out["asked"] or "", out)      # and nothing about it is sent
        self.assertEqual(out["price"], 7600, out)                     # the card price did move
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 7600))   # and the shelf was not touched

@needs_browser
class TestScreensV7(Base):
    def test_a_batch_row_says_where_its_price_goes(self):
        # 4: the row showed 69 while the tick would price it 75
        it = self.make()
        out = run_node(self, ROWS, "owner", OWNER_PW, it)
        self.assertTrue(out["rows"], out)
        for row in out["rows"]:
            self.assertIn("69.00", row, out)
            self.assertIn("← 75.00", row, out)
        for row in out["after"]:
            self.assertIn("← 80.00", row, out)                    # and it follows the field
        self.assertEqual(out["ticks"], 0, out)                    # a redraw does not tick anything by itself

    def test_the_saved_toast_counts_only_the_batches_that_really_moved(self):
        # 2: a pin is not a repricing, so a keep that only pinned says «price saved», not «1 batch repriced»
        it = self.make()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=NULL WHERE id=?", (self.batches["B1"],))
        out = run_node(self, SAVED, "owner", OWNER_PW, it)
        self.assertEqual(out["status"], 200, out)
        self.assertNotIn("تشغيلة", out["said"], out)


EDIT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, itemId, mode] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { dialogs: 0 };
  await p.goto(base + '/#/items/' + itemId + '/edit');
  await p.waitForSelector('#itemForm [name=public_price]');
  await p.locator('#itemForm [name=public_price]').fill('75');
  await p.locator('#itemForm button.btn', { hasText: 'احفظ' }).last().click();
  await p.waitForSelector('dialog [data-sp-mode]');
  out.dialogs++;
  out.default_mode = await p.locator('dialog [data-sp-mode]').inputValue();
  await p.locator('dialog [data-sp-mode]').selectOption(mode);
  const [r] = await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'),
    p.locator('dialog button', { hasText: 'حفظ السعر' }).click()]);
  out.status = r.status();
  await p.waitForTimeout(500);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""
CARD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, itemId, mode] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { clicks: 0, typed: 0 };
  const click = async (loc) => { out.clicks++; await loc.click(); };
  await p.goto(base + '/#/items/' + itemId);
  await p.waitForSelector('[data-qprice] [name=qp]');
  await p.locator('[data-qprice] [name=qp]').fill('75'); out.typed++;
  await p.waitForSelector('[data-qp-mode]');
  out.default_mode = await p.locator('[data-qp-mode]').inputValue();
  if (mode === 'keep') await p.locator('[data-qp-mode]').selectOption('keep');
  const [r] = await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'), click(p.locator('[data-qp-save]'))]);
  out.status = r.status();
  if (mode !== 'keep') { await p.waitForSelector('[data-qp-undo]'); out.undo_visible = true; }
  await p.waitForTimeout(300);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""
POS = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { clicks: 0, typed: 0 };
  const click = async (loc) => { out.clicks++; await loc.click(); };
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('[data-pos-card]');
  out.before = await p.locator('table.cart td.num').first().innerText();
  await click(p.locator('[data-pos-card]').first());
  await p.waitForSelector('dialog [data-qprice] [name=qp]');
  await p.locator('dialog [data-qprice] [name=qp]').fill('75'); out.typed++;
  const [r] = await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'), click(p.locator('dialog [data-qp-save]'))]);
  out.status = r.status();
  await p.waitForSelector('dialog [data-qp-undo]');
  await click(p.locator('dialog [data-card-close]'));
  await p.waitForFunction(() => !document.querySelector('dialog[open]'));
  await p.waitForFunction(() => /75/.test(document.querySelector('table.cart td.num').innerText));
  out.after = await p.locator('table.cart td.num').first().innerText();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestScreens(Base):
    def test_item_card_one_field_one_save_all_stock_by_default(self):
        it = self.make()
        out = run_node(self, CARD, "owner", OWNER_PW, it, "all")
        self.assertEqual((out["clicks"], out["typed"], out["status"], out["default_mode"]), (1, 1, 200, "all"))
        self.assertEqual(self.prices(it), ({"B1": 7500, "B2": 7500}, 7500))

    def test_item_card_keep_choice(self):
        it = self.make()
        out = run_node(self, CARD, "owner", OWNER_PW, it, "keep")
        self.assertEqual(out["status"], 200)
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 7500))

    def test_the_item_form_asks_before_it_reprices_the_stock(self):
        it = self.make()
        out = run_node(self, EDIT, "owner", OWNER_PW, it, "keep")
        self.assertEqual((out["dialogs"], out["default_mode"], out["status"]), (1, "all", 200))
        self.assertEqual(self.prices(it), ({"B1": 6900, "B2": 6900}, 7500))

    def test_sale_screen_card_dialog_one_field_one_save_and_the_cart_updates(self):
        it = self.make(code="6221043010391")
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, POS, "owner", OWNER_PW, "6221043010391")
        self.assertEqual((out["clicks"], out["typed"], out["status"]), (3, 1, 200))   # open card, save, close
        self.assertIn("69", out["before"])
        self.assertIn("75", out["after"])
        self.assertEqual(self.prices(it), ({"B1": 7500, "B2": 7500}, 7500))


class TestReviewV12(Base):
    """Codex on #676 (07/12/2026), two defects. A batch that followed the card price (stored NULL) came back from
    «رجوع» as NULL after another path had priced the card, so the shelf sold at the new card price while the run was
    recorded as going back to the old one; and the purchase line card handed the screen the item from before the
    revert, so the line kept the price the revert had just taken back. Synthetic data only."""

    def test_the_revert_gives_back_the_price_the_batch_sold_at_not_the_null(self):
        it = self.make()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=NULL WHERE id=?", (self.batches["B1"],))
        self.assertEqual(self.sale_line_total(it), 6900)                  # it follows the card: 69.00
        rid = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})["stock_reprice"]["reprice_id"]
        self.assertEqual(self.sale_line_total(it), 7500)
        cat.update_item(self.db, self.ctx, it, {"public_price": 8000})    # another path priced the card since
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["card_restored"])                       # the card stays at 80.00, and it says so
        # B1 sold at 69.00 before the run: it goes back to 69.00, not to «whatever the card is now» (80.00)
        self.assertEqual(self.prices(it)[0]["B1"], 6900)
        self.assertEqual(self.sale_line_total(it), 6900)
        self.assertEqual(self.db.one("SELECT public_price p FROM batches WHERE id=?",
                                     (self.batches["B1"],))["p"], 6900)    # stored, not left as «follow the card»

    def test_a_null_comes_back_when_the_card_did_not_move_since(self):
        # the other side of the same line: nothing priced the card since, so the batch follows it again
        it = self.make()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=NULL WHERE id=?", (self.batches["B1"],))
        rid = self.patch(it, {"public_price": 7500, "stock_price": {"mode": "all"}})["stock_reprice"]["reprice_id"]
        r = self.c.post(f"/api/items/{it}/price-revert", headers=H, json={"reprice_id": rid})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["card_restored"])
        self.assertIsNone(self.db.one("SELECT public_price p FROM batches WHERE id=?", (self.batches["B1"],))["p"])
        self.assertEqual(self.sale_line_total(it), 6900)                  # it follows the card again: 69.00


PURCHASE_REVERT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoiceId] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  await p.goto(base + '/#/purchases/' + invoiceId);
  await p.waitForSelector('[data-purchase-card]');
  await p.locator('[data-purchase-card]').first().click();
  await p.waitForSelector('dialog [data-qprice] [name=qp]');
  await p.locator('dialog [data-qprice] [name=qp]').fill('75');
  const [saved] = await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'),
    p.locator('dialog [data-qp-save]').click()]);
  out.saved = saved.status();
  await p.waitForSelector('dialog [data-qp-undo]');
  const [rev] = await Promise.all([p.waitForResponse((r) => r.request().url().includes('/price-revert')),
    p.locator('dialog [data-qp-undo]').click()]);
  out.reverted = rev.status();
  await p.waitForTimeout(400);
  await p.locator('dialog [data-card-close]').click();
  await p.waitForFunction(() => !document.querySelector('dialog[open]'));
  out.warning = await p.evaluate(() => { const w = document.querySelector('[data-price-warning]');
    return w ? (w.hidden ? '' : w.textContent.trim()) : null; });
  out.typed = await p.evaluate(() => document.querySelector('[data-field="public_price"]').value);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestPurchaseLineCardV12(Base):
    """The purchase line after «رجوع»: the screen must hold the item as it is after the revert, not before it."""

    def test_the_line_keeps_the_card_after_the_revert_not_the_price_it_took_back(self):
        it = self.make(code="6221043010392")
        inv = self.draft_with_line(it)
        out = run_node(self, PURCHASE_REVERT, "owner", OWNER_PW, inv)
        self.assertEqual((out["saved"], out["reverted"]), (200, 200), out)
        self.assertEqual(self.prices(it)[1], 6900)                       # the revert put the card back
        # the line is 75.00 and the card is 69.00 again: the line says so. Before the fix it kept the 75.00 the
        # revert had just taken back and stayed silent.
        self.assertIn("69.00", out["warning"] or "", out)
        self.assertIn("75.00", out["warning"] or "", out)

"""Review 15/12/2026 (purchasing and stock) N8, plan item 12: a hand stock increase meets the count's own ceilings.

OWNER_RULES section 7: the impossible is refused with a clear Arabic message; a large quantity passes only with a
written reason, and the owner and the managers are told. Before this, «زيادة وُجدت» +5,000,000,000 on an item was
posted with value 0: a slipped key (a few extra zeros) in the item card's adjust box became stock that the sale
screen sells from and the stock value counts.

The numbers are the count's own (app/inventory/counting.py COUNT_HARD_MAX and COUNT_REASON_ABOVE), read at the
call: one rule for the count and the hand adjustment. The ceiling is on the increase itself (what is typed, or
what a typed new balance adds). A decrease is unchanged: it can never go below the recorded stock, and every hand
decrease already tells the owner and the managers.

Synthetic data only."""
import json
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from app.catalog import service as cat
from app.core import accounts, notify
from app.core.errors import DomainError, ValidationFailed
from app.inventory import adjust, counting, service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase, today
from tests.test_api import APICase, H
from tests.test_rejection_messages import banned_hits

MAX = counting.COUNT_HARD_MAX            # base units: above this a counted quantity is refused
ABOVE = counting.COUNT_REASON_ABOVE      # base units: above this a counted quantity needs a written reason
REASON = "كرتونة كاملة اتلقت في المخزن"     # a real written reason (synthetic)
LATIN = re.compile(r"[A-Za-z]")
LARGE = "adjust_large_accepted"


def lot_expiry(days=400) -> str:
    """A normal expiry (about a year ahead) as the adjust box takes it: month/year."""
    d = date.fromisoformat(today()) + timedelta(days=days)
    return f"{d.month:02d}/{d.year}"


class Base(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic Ceiling Item", "pack_size": 1,
                                                       "public_price": 5000, "is_drug": 0})

    def new_item(self, name):
        return cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000,
                                                   "is_drug": 0})

    def stock(self, qty, cost="1.25", item=None, number=None):
        item = item or self.item
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, number or f"S{qty}",
                                        (date.fromisoformat(today()) + timedelta(days=300)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal(cost) if cost is not None else None)
        return b

    def qty(self, item=None):
        return inv.stock_for_item(self.db, self.ctx, item or self.item)["total_qty"]

    def snapshot(self):
        tables = ("batches", "stock_balances", "stock_movements", "audit_log", "notifications")
        return {t: [tuple(r) for r in self.db.all(f"SELECT * FROM {t} ORDER BY rowid")] for t in tables}

    def refused(self, code, item=None, reason="found", **kw):
        before = self.snapshot()
        with self.assertRaises(DomainError) as e:
            adjust.adjust(self.db, self.ctx, item or self.item, reason=reason, **kw)
        self.assertEqual(e.exception.code, code, e.exception.message)
        self.assertEqual(self.snapshot(), before, "a refused adjustment left something behind")
        self.assertFalse(LATIN.search(e.exception.message), f"English inside the Arabic refusal: {e.exception.message}")
        return e.exception

    def notices(self, kind=None):
        q = "SELECT kind, severity, title, body, entity_type, entity_id, actor_id FROM notifications WHERE org_id=?"
        params = [self.ctx.org_id]
        if kind:
            q += " AND kind=?"
            params.append(kind)
        return [dict(r) for r in self.db.all(q + " ORDER BY rowid", params)]


class TestTheReviewProbe(Base):
    def test_huge_hand_increase_is_refused_or_needs_reason(self):
        # the probe of the review, as written (probes_rv1215_purchasing_stock.N8AdjustCeiling)
        it = cat.create_item(self.db, self.ctx, {"name_en": "Probe Adjust", "public_price": 5000, "is_drug": 0})
        with self.assertRaises(Exception):
            adjust.adjust(self.db, self.ctx, it, qty_delta=5_000_000_000, reason="found")

    def test_five_billion_found_is_refused_with_a_clear_message_and_nothing_moves(self):
        e = self.refused("adjust_qty_over_ceiling", qty_delta=5_000_000_000)
        self.assertIsInstance(e, ValidationFailed)
        self.assertIn("5,000,000,000", e.message)
        self.assertIn(f"{MAX:,}", e.message)
        self.assertEqual(e.details.get("qty"), 5_000_000_000)
        self.assertEqual(self.qty(), 0)


class TestTheHardMaximum(Base):
    def test_one_unit_above_the_counts_maximum_is_refused_even_with_a_written_reason(self):
        self.refused("adjust_qty_over_ceiling", qty_delta=MAX + 1, note=REASON)

    def test_exactly_the_maximum_passes_with_a_written_reason(self):
        r = adjust.adjust(self.db, self.ctx, self.item, qty_delta=MAX, reason="found", note=REASON)
        self.assertEqual((r["before"], r["after"]), (0, MAX))
        self.assertEqual(self.qty(), MAX)

    def test_every_door_of_a_hand_increase_meets_it(self):
        lot = self.stock(5)
        doors = {
            "existing lot": {"batch_id": lot, "qty_delta": MAX + 1},
            "new lot typed with its date": {"new_batch": {"batch_no": "NEW-CEIL", "expiry": lot_expiry()},
                                            "qty_delta": MAX + 1},
            "a typed new balance": {"set_to": 5 + MAX + 1},
            "entry error": {"qty_delta": MAX + 1, "reason": "entry_error"},
            "other reason": {"qty_delta": MAX + 1, "reason": "other", "note": REASON},
        }
        for door, kw in doors.items():
            with self.subTest(door=door):
                self.refused("adjust_qty_over_ceiling", note=kw.pop("note", REASON), **kw)
        self.assertEqual(self.qty(), 5)
        self.assertIsNone(self.db.one("SELECT 1 FROM batches WHERE org_id=? AND batch_no='NEW-CEIL'",
                                      (self.ctx.org_id,)), "the refused new lot was made anyway")

    def test_a_typed_new_balance_is_judged_by_what_it_adds(self):
        self.stock(5)
        self.refused("adjust_qty_over_ceiling", set_to=5 + MAX + 1, note=REASON)
        r = adjust.adjust(self.db, self.ctx, self.item, set_to=5 + MAX, reason="found", note=REASON)
        self.assertEqual((r["before"], r["after"]), (5, 5 + MAX))


class TestTheReasonThreshold(Base):
    def test_above_the_threshold_without_a_real_written_reason_is_refused(self):
        for note in (None, "", "     ", "ok", "تمام", "  تمام  "):
            with self.subTest(note=note):
                e = self.refused("adjust_reason_required", qty_delta=ABOVE + 1, note=note)
                self.assertIn(f"{ABOVE + 1:,}", e.message)
                self.assertIn(f"{ABOVE:,}", e.message)
                self.assertIn("الملاحظة", e.message)
        self.assertEqual(self.qty(), 0)
        self.assertEqual(self.notices(), [])

    def test_with_a_real_reason_it_posts_and_the_owner_and_the_managers_are_told(self):
        accounts.add_user(self.db, self.ctx, username="mgr", full_name="Synthetic Manager",
                          password="Manager-Pass-2026", role_code="manager")
        manager = self.login("mgr", "Manager-Pass-2026")
        self.stock(5, cost="1.25")
        r = adjust.adjust(self.db, manager, self.item, qty_delta=20_000, reason="found", note="  " + REASON + "  ")
        self.assertEqual((r["before"], r["after"]), (5, 20_005))
        self.assertEqual(r["value"], 2_500_000)                       # 20,000 units at 1.25 EGP, in piasters
        got = self.notices(LARGE)
        self.assertEqual(len(got), 1, got)
        n = got[0]
        self.assertEqual(n["severity"], "warning")
        self.assertEqual((n["entity_type"], n["entity_id"]), ("item", self.item))
        self.assertEqual(n["actor_id"], manager.user_id)
        self.assertIn("Synthetic Ceiling Item", n["title"])
        self.assertIn("+20,000", n["title"])
        self.assertIn(REASON, n["body"])
        self.assertIn("25,000.00", n["body"])
        self.assertIn(adjust.label("found"), n["body"])
        for who in (self.ctx, manager):                               # the owner and the managers both see it
            listed = [x for x in notify.listing(self.db, who)["items"] if x["kind"] == LARGE]
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["actor"], "Synthetic Manager")
        # the written reason stays with the adjustment: its audit row and its stock movement
        row = self.db.one("SELECT after_json FROM audit_log WHERE org_id=? AND action='stock.adjust' AND entity_id=?",
                          (self.ctx.org_id, self.item))
        self.assertEqual(json.loads(row["after_json"])["note"], REASON)
        mv = self.db.one("SELECT note FROM stock_movements WHERE org_id=? AND item_id=? AND ref_type='manual_adjust'",
                         (self.ctx.org_id, self.item))
        self.assertEqual(mv["note"], REASON)

    def test_the_notice_says_when_the_item_has_no_recorded_cost(self):
        adjust.adjust(self.db, self.ctx, self.item, qty_delta=ABOVE + 1, reason="found", note=REASON)
        n = self.notices(LARGE)
        self.assertEqual(len(n), 1, n)
        self.assertIn("بدون تكلفة مسجلة", n[0]["body"])
        # the surplus-without-cost notice of track 10 is unchanged and still comes
        self.assertEqual([x["kind"] for x in self.notices()], ["stock_surplus", LARGE])

    def test_exactly_the_threshold_asks_for_nothing(self):
        r = adjust.adjust(self.db, self.ctx, self.item, qty_delta=ABOVE, reason="found")
        self.assertEqual(r["after"], ABOVE)
        self.assertEqual(self.notices(LARGE), [])

    def test_the_same_rule_on_a_new_lot_and_on_a_typed_new_balance(self):
        self.refused("adjust_reason_required", qty_delta=ABOVE + 1,
                     new_batch={"batch_no": "NEW-BIG", "expiry": lot_expiry()})
        self.refused("adjust_reason_required", set_to=ABOVE + 1)
        adjust.adjust(self.db, self.ctx, self.item, qty_delta=ABOVE + 1, reason="found", note=REASON,
                      new_batch={"batch_no": "NEW-BIG", "expiry": lot_expiry()})
        self.assertEqual(len(self.notices(LARGE)), 1)
        self.assertEqual(self.qty(), ABOVE + 1)


class TestTheWords(Base):
    def test_the_two_refusals_and_the_notice_use_the_glossary_words(self):
        # docs/GLOSSARY.md: program messages in simple standard Arabic, the same banned list the refusal test uses
        over = self.refused("adjust_qty_over_ceiling", qty_delta=MAX + 1, note=REASON)
        need = self.refused("adjust_reason_required", qty_delta=ABOVE + 1)
        adjust.adjust(self.db, self.ctx, self.item, qty_delta=ABOVE + 1, reason="found", note=REASON)
        n = self.notices(LARGE)[0]
        for text in (over.message, need.message, n["title"], n["body"]):
            with self.subTest(text=text):
                self.assertEqual(banned_hits(text), [])
                self.assertNotIn("الدرج", text)


class TestSmallAdjustmentsAreUnchanged(Base):
    def test_a_small_increase_on_a_priced_item_posts_quietly_as_before(self):
        self.stock(5, cost="10")
        r = adjust.adjust(self.db, self.ctx, self.item, qty_delta=3, reason="found")
        self.assertEqual((r["before"], r["after"]), (5, 8))
        self.assertEqual(self.notices(), [])

    def test_a_small_increase_with_no_cost_gets_only_the_surplus_notice_as_before(self):
        adjust.adjust(self.db, self.ctx, self.item, qty_delta=3, reason="found")
        self.assertEqual([x["kind"] for x in self.notices()], ["stock_surplus"])


class TestDecreasesAreUnchanged(Base):
    """The choice: a decrease meets no ceiling and asks no written reason. It can never go below the recorded
    stock (insufficient_stock) and every hand decrease already tells the owner and the managers (stock_loss)."""

    def test_a_large_decrease_needs_no_written_reason(self):
        self.stock(MAX + 50_000)
        r = adjust.adjust(self.db, self.ctx, self.item, qty_delta=-(MAX + 20_000), reason="lost")
        self.assertEqual((r["before"], r["after"]), (MAX + 50_000, 30_000))
        adjust.adjust(self.db, self.ctx, self.item, set_to=0, reason="lost")
        self.assertEqual(self.qty(), 0)
        self.assertEqual([x["kind"] for x in self.notices()], ["stock_loss", "stock_loss"])

    def test_a_decrease_beyond_the_stock_is_still_refused_as_before(self):
        self.stock(5)
        self.refused("insufficient_stock", qty_delta=-(MAX + 1), reason="lost")

    def test_a_small_increase_on_an_item_that_already_holds_more_than_the_maximum_passes(self):
        self.stock(MAX + 50_000)
        r = adjust.adjust(self.db, self.ctx, self.item, qty_delta=3, reason="found")
        self.assertEqual(r["after"], MAX + 50_003)
        self.assertEqual(self.notices(LARGE), [])


class TestOneRuleForTheCountAndTheHandAdjustment(Base):
    def test_the_hand_adjustment_reads_the_counts_numbers_at_the_call(self):
        with mock.patch.object(counting, "COUNT_HARD_MAX", 50), mock.patch.object(counting, "COUNT_REASON_ABOVE", 10):
            e = self.refused("adjust_qty_over_ceiling", qty_delta=51, note=REASON)
            self.assertIn("50", e.message)
            self.refused("adjust_reason_required", qty_delta=11)
            adjust.adjust(self.db, self.ctx, self.item, qty_delta=10, reason="found")
            adjust.adjust(self.db, self.ctx, self.item, qty_delta=11, reason="found", note=REASON)
        self.assertEqual(self.qty(), 21)
        self.assertEqual(len(self.notices(LARGE)), 1)

    def test_the_count_and_the_hand_adjustment_draw_the_line_at_the_same_numbers(self):
        same = {None: None, "count_reason_required": "adjust_reason_required",
                "count_qty_over_ceiling": "adjust_qty_over_ceiling"}
        for q in (ABOVE, ABOVE + 1, MAX, MAX + 1):
            with self.subTest(qty=q):
                counted, adjusted = self.new_item(f"Count Side {q}"), self.new_item(f"Adjust Side {q}")
                sid = Counting(self.db).create(self.ctx, title=f"جرد {q}", scope="items", item_ids=[counted])
                try:
                    Counting(self.db).record(self.ctx, sid, item_id=counted, qty=q, confirm_big_difference=True)
                    count_code = None
                except DomainError as e:
                    count_code = e.code
                try:
                    adjust.adjust(self.db, self.ctx, adjusted, qty_delta=q, reason="found")
                    adjust_code = None
                except DomainError as e:
                    adjust_code = e.code
                self.assertIn(count_code, same)
                self.assertEqual(adjust_code, same[count_code])


class TestTheItemCardAdjustBox(APICase):
    """The door the finding names: POST /api/items/{id}/adjust, the item card's adjust box (its note field)."""

    def post(self, item, body):
        return self.c.post(f"/api/items/{item}/adjust", json=body, headers={**H, "Idempotency-Key": uuid.uuid4().hex})

    def test_the_box_shows_the_refusals_and_posts_once_the_reason_is_written(self):
        self.http_login()
        item = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic Card Item", "pack_size": 1,
                                                   "public_price": 5000, "is_drug": 0})
        r = self.post(item, {"qty_delta": 5_000_000_000, "reason": "found", "note": None})
        self.assertEqual(r.status_code, 422, r.text)
        err = r.json()["error"]
        self.assertEqual(err["code"], "adjust_qty_over_ceiling")
        self.assertIn(f"{MAX:,}", err["message"])
        self.assertFalse(LATIN.search(err["message"]), err["message"])
        r = self.post(item, {"qty_delta": str(ABOVE + 1), "reason": "found", "note": ""})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "adjust_reason_required")
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, item)["total_qty"], 0)
        r = self.post(item, {"qty_delta": str(ABOVE + 1), "reason": "found", "note": REASON})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["after"], ABOVE + 1)
        got = self.db.all("SELECT title, body FROM notifications WHERE org_id=? AND kind=?", (self.ctx.org_id, LARGE))
        self.assertEqual(len(got), 1)
        self.assertIn(REASON, got[0]["body"])
        # a small hand increase through the same box is exactly as before
        r = self.post(item, {"qty_delta": "3", "reason": "found", "note": ""})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["after"], ABOVE + 4)

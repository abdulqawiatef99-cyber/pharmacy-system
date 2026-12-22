"""Review 14/12/2026, F4 to F7: the doors a missing or wrong expiry date comes in through.
OWNER_RULES section 7: the impossible is refused; the unusual passes only with a confirmation and a written
reason, and the owner and the managers are told.
- F5: an expiry more than 10 years ahead is refused at every door; more than 5 years asks for a written reason.
- F4 / F6: a drug with no expiry (purchase line, hand increase, stocktake surplus) is held only when the pharmacy
  turns the switch on. Off (the default) is the behaviour before this change, exactly.
- F7: a wrong date on an existing lot is corrected in place, with a reason, an audit row and a notice.
Synthetic data only."""
import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from app import config
from app.catalog import service as cat
from app.core.errors import Conflict, DomainError as AppError, Forbidden, NotFound, ValidationFailed
from app.core.expiry_rules import expiry_reach
from app.inventory import adjust, service as inv
from app.inventory.counting import Counting
from app.purchasing import entry_settings
from app.purchasing.service import Purchasing
from app.reports import service as rep
from app.sales.service import local_today
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H
from tests.clockpin import pinned_day

T = local_today()
load_tests = pinned_day(T)


def years(n, days=0):
    return date(T.year + n, T.month, min(T.day, 28)) + timedelta(days=days)


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.pur = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة الصلاحية")
        self.drug = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic Guard Tablet", "pack_size": 1,
                                                        "public_price": 4000})
        self.brush = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic Guard Brush", "pack_size": 1,
                                                         "public_price": 4000})
        with self.db.transaction():
            self.db.execute("UPDATE items SET is_drug=1 WHERE id=?", (self.drug,))
            self.db.execute("UPDATE items SET is_drug=0 WHERE id=?", (self.brush,))

    def switch(self, on=True):
        entry_settings.save(self.db, self.ctx, {"require_expiry": on})

    def draft(self, item=None, expiry="", no="G1"):
        inv_id = self.pur.create_manual(self.ctx)
        self.pur.update_header(self.ctx, inv_id, {"supplier_id": self.sup, "invoice_no": no,
                                                  "invoice_date": T.isoformat()}, None)
        got = self.pur.add_line(self.ctx, inv_id, {"item_id": item or self.drug, "qty": 5, "public_price": "40",
                                                   "discount_pct": "20", "batch_no": "", "expiry_date": expiry}, None)
        return inv_id, got["lines"][0]["id"]

    def codes(self, inv_id, level=None):
        return sorted(i["code"] for i in self.pur.get(self.ctx, inv_id)["issues"]
                      if (level is None or i["level"] == level) and not i.get("acknowledged"))

    def balances(self, item):
        return sorted((r["batch_key"] != "", r["qty"]) for r in self.db.all(
            "SELECT batch_key, qty FROM stock_balances WHERE item_id=? AND qty<>0", (item,)))

    def notices(self, kind):
        return [dict(r) for r in self.db.all("SELECT * FROM notifications WHERE kind=?", (kind,))]


class TestReach(Base):
    def test_the_two_limits(self):
        self.assertIsNone(expiry_reach(years(5).isoformat(), T))             # exactly 5 years: normal
        self.assertEqual(expiry_reach(years(5, 40).isoformat(), T), "unusual")
        self.assertEqual(expiry_reach(years(10).isoformat(), T), "unusual")
        self.assertEqual(expiry_reach(years(10, 40).isoformat(), T), "too_far")
        self.assertIsNone(expiry_reach(None, T))
        self.assertIsNone(expiry_reach("", T))
        self.assertIsNone(expiry_reach((T - timedelta(days=5)).isoformat(), T))


class TestFarExpiryOnPurchase(Base):
    """F5: `0562` typed for 05/26 was stored as 05/2062 with no question."""

    def test_an_impossible_date_is_refused_when_typed(self):
        with self.assertRaises(ValidationFailed) as e:
            self.draft(expiry="0562")
        self.assertEqual(e.exception.code, "expiry_too_far")
        inv_id, line = self.draft(expiry="05/2028", no="G2")
        for slip in ("05/2207", "5/99", "0572"):
            with self.assertRaises(ValidationFailed, msg=slip):
                self.pur.update_line(self.ctx, inv_id, line, {"expiry_date": slip}, None)
        self.assertEqual(self.pur.get(self.ctx, inv_id)["lines"][0]["expiry_date"], "2028-05-31")

    def test_an_impossible_date_already_on_a_draft_blocks_approval(self):
        """An imported or older draft can carry what the screen now refuses."""
        inv_id, line = self.draft(expiry="05/2028")
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET expiry_date='2062-05-31' WHERE id=?", (line,))
        self.assertIn("expiry_too_far", self.codes(inv_id, "error"))
        with self.assertRaises(AppError):
            self.pur.approve(self.ctx, inv_id, None)
        with self.assertRaises(ValidationFailed):                      # and no written reason opens it
            self.pur.acknowledge(self.ctx, inv_id, "expiry_too_far", "سبب مكتوب واضح", line, None)
        self.assertEqual(self.balances(self.drug), [])

    def test_an_unusual_date_passes_only_with_a_written_reason_and_the_owner_is_told(self):
        far = years(7)
        inv_id, line = self.draft(expiry=f"{far.month:02d}/{far.year}")
        self.assertIn("unusual_expiry", self.codes(inv_id, "error"))
        with self.assertRaises(AppError):
            self.pur.approve(self.ctx, inv_id, None)
        with self.assertRaises(ValidationFailed):
            self.pur.acknowledge(self.ctx, inv_id, "unusual_expiry", "ok", line, None)     # not a reason
        self.pur.acknowledge(self.ctx, inv_id, "unusual_expiry", "التاريخ مطبوع كده على العلبة", line, None)
        self.assertNotIn("unusual_expiry", self.codes(inv_id, "error"))
        self.assertEqual(len(self.notices("purchase_issue_accepted")), 1)
        self.assertIn("مطبوع كده", self.notices("purchase_issue_accepted")[0]["body"])

    def test_a_normal_date_asks_nothing(self):
        ok = years(3)
        inv_id, _ = self.draft(expiry=f"{ok.month:02d}/{ok.year}")
        self.assertEqual([c for c in self.codes(inv_id) if "expiry" in c], [])

    def test_the_split_line_refuses_it_too(self):
        inv_id, line = self.draft(expiry="05/2028")
        with self.assertRaises(ValidationFailed) as e:
            self.pur.split_line(self.ctx, inv_id, line, 2, "0562", None, None)
        self.assertEqual(e.exception.code, "expiry_too_far")


class TestDrugWithNoExpiryOnPurchase(Base):
    """F4. The switch is the owner's open decision: off is today's behaviour."""

    def test_switch_off_it_still_only_warns(self):
        self.assertFalse(entry_settings.require_expiry(self.db, self.ctx.org_id))        # the default
        inv_id, _ = self.draft()
        self.assertIn("expiry_missing", self.codes(inv_id, "warning"))
        self.assertNotIn("unusual_no_expiry", self.codes(inv_id))

    def test_switch_on_a_drug_needs_a_written_reason_and_the_owner_is_told(self):
        self.switch()
        inv_id, line = self.draft()
        self.assertIn("unusual_no_expiry", self.codes(inv_id, "error"))
        self.assertNotIn("expiry_missing", self.codes(inv_id))
        with self.assertRaises(AppError):
            self.pur.approve(self.ctx, inv_id, None)
        self.assertEqual(self.balances(self.drug), [])
        self.pur.acknowledge(self.ctx, inv_id, "unusual_no_expiry", "عبوة عرض من غير تاريخ مطبوع", line, None)
        self.assertNotIn("unusual_no_expiry", self.codes(inv_id, "error"))
        self.assertEqual(len(self.notices("purchase_issue_accepted")), 1)

    def test_switch_on_a_typed_date_clears_it_and_a_non_drug_is_untouched(self):
        self.switch()
        inv_id, line = self.draft()
        self.pur.update_line(self.ctx, inv_id, line, {"expiry_date": "05/2028"}, None)
        self.assertNotIn("unusual_no_expiry", self.codes(inv_id))
        other, _ = self.draft(item=self.brush, no="G9")
        self.assertEqual([c for c in self.codes(other) if "expiry" in c], [])

    def test_the_switch_is_a_setting_with_an_audit_row_and_only_true_or_false(self):
        self.switch()
        self.assertTrue(entry_settings.get(self.db, self.ctx.org_id)["require_expiry"])
        for bad in (1, "1", "true", None):
            with self.assertRaises(ValidationFailed, msg=repr(bad)):
                entry_settings.save(self.db, self.ctx, {"require_expiry": bad})
        self.switch(False)
        self.assertFalse(entry_settings.require_expiry(self.db, self.ctx.org_id))
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='purchase.entry_settings'")["n"], 2)
        staff = replace(self.ctx, permissions=self.ctx.permissions - {"settings.manage"})
        with self.assertRaises(Forbidden):
            entry_settings.save(self.db, staff, {"require_expiry": True})


class TestHandIncrease(Base):
    """F6: three boxes found on the shelf, dated 02/2027."""

    def test_a_found_lot_is_entered_with_its_date_and_lands_on_the_expiry_list(self):
        soon = T + timedelta(days=60)
        r = adjust.adjust(self.db, self.ctx, self.drug, qty_delta=3, reason="found",
                          new_batch={"batch_no": "fnd1", "expiry": f"{soon.month:02d}/{soon.year}"})
        self.assertEqual((r["before"], r["after"]), (0, 3))
        self.assertEqual(self.balances(self.drug), [(True, 3)])            # on a lot, not loose stock
        lot = self.db.one("SELECT batch_no, expiry_date FROM batches WHERE item_id=?", (self.drug,))
        self.assertEqual(lot["batch_no"], "FND1")
        self.assertEqual(lot["expiry_date"][:7], soon.isoformat()[:7])
        self.assertEqual([e["batch_no"] for e in rep.stock_report(self.db, self.ctx)["expiring"]], ["FND1"])

    def test_a_date_alone_is_enough_and_the_same_lot_is_reused(self):
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=1, reason="found", new_batch={"expiry": "05/2028"})
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=2, reason="found", new_batch={"expiry": "05/2028"})
        self.assertEqual(self.balances(self.drug), [(True, 3)])
        self.assertEqual(self.db.one("SELECT count(*) n FROM batches WHERE item_id=?", (self.drug,))["n"], 1)

    def test_what_is_refused(self):
        cases = (
            (dict(qty_delta=3, reason="found", new_batch={"expiry": "0562"}), "expiry_too_far"),
            (dict(qty_delta=3, reason="found", new_batch={"expiry": "soon"}), "expiry_invalid"),
            (dict(qty_delta=3, reason="found", new_batch={"expiry": f"{T.month:02d}/{T.year + 7}"}), "unusual_expiry"),
        )
        for kw, code in cases:
            with self.assertRaises(ValidationFailed, msg=code) as e:
                adjust.adjust(self.db, self.ctx, self.drug, **kw)
            self.assertEqual(e.exception.code, code)
        self.assertEqual(self.balances(self.drug), [])
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=4, reason="found", new_batch={"expiry": "05/2028"})
        lot = self.db.one("SELECT id FROM batches WHERE item_id=?", (self.drug,))["id"]
        with self.assertRaises(ValidationFailed) as e:                     # a new lot is for what was found
            adjust.adjust(self.db, self.ctx, self.drug, qty_delta=-1, reason="lost", new_batch={"expiry": "05/2029"})
        self.assertEqual(e.exception.code, "new_lot_increase_only")
        with self.assertRaises(ValidationFailed) as e:
            adjust.adjust(self.db, self.ctx, self.drug, qty_delta=1, reason="found", batch_id=lot,
                          new_batch={"expiry": "05/2029"})
        self.assertEqual(e.exception.code, "two_lots")
        self.assertEqual(self.balances(self.drug), [(True, 4)])

    def test_an_unusual_date_passes_with_a_note_and_the_owner_is_told(self):
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=1, reason="found", note="التاريخ مطبوع كده على العلبة",
                      new_batch={"expiry": f"{T.month:02d}/{T.year + 7}"})
        self.assertEqual(len(self.notices("unusual_expiry_accepted")), 1)

    def test_switch_off_an_increase_with_no_lot_is_as_before(self):
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=3, reason="found")
        self.assertEqual(self.balances(self.drug), [(False, 3)])

    def test_switch_on_a_drug_increase_needs_a_dated_lot(self):
        self.switch()
        for kw in ({}, {"new_batch": {"batch_no": "NODATE"}}):
            with self.assertRaises(ValidationFailed, msg=str(kw)) as e:
                adjust.adjust(self.db, self.ctx, self.drug, qty_delta=3, reason="found", **kw)
            self.assertEqual(e.exception.code, "expiry_required")
        self.assertEqual(self.balances(self.drug), [])
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=3, reason="found", new_batch={"expiry": "05/2028"})
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND expiry_date IS NOT NULL", (self.drug,))["id"]
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=1, reason="found", batch_id=lot)   # an existing dated lot
        adjust.adjust(self.db, self.ctx, self.brush, qty_delta=2, reason="found")                # not a drug
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=-1, reason="lost")                 # a decrease is free
        self.assertEqual(self.balances(self.drug), [(True, 3)])
        self.assertEqual(self.balances(self.brush), [(False, 2)])

    def test_a_found_lot_named_by_a_recall_notice_gets_its_alert(self):
        """Codex on #798 (P1): the notice is registered first, the box is found after."""
        from app.recalls.service import Recalls
        r = Recalls(self.db)
        r.add_notice(self.ctx, title="سحب تجريبي", items=[{"product_name": "Synthetic Guard Tablet",
                                                           "batch_numbers": ["RC77"]}])
        self.assertEqual(r.alerts(self.ctx), [])
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=2, reason="found",
                      new_batch={"batch_no": "rc77", "expiry": "05/2028"})
        alerts = r.alerts(self.ctx)
        self.assertEqual([(a["batch_no"], a["item_id"]) for a in alerts], [("RC77", self.drug)])

    def test_the_route_takes_the_new_lot(self):
        self.http_login()
        r = self.c.post(f"/api/items/{self.drug}/adjust", headers=H, json={
            "qty_delta": 2, "reason": "found", "new_batch": {"batch_no": "R1", "expiry": "05/2028"}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.balances(self.drug), [(True, 2)])
        r = self.c.post(f"/api/items/{self.drug}/adjust", headers=H, json={
            "qty_delta": 2, "reason": "found", "new_batch": {"expiry": "0562"}})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (422, "expiry_too_far"))


class TestStocktake(Base):
    def count(self):
        c = Counting(self.db)
        return c, c.create(self.ctx, title="جرد تجربة")

    def test_a_new_lot_with_an_impossible_date_is_refused(self):
        c, sid = self.count()
        with self.assertRaises(ValidationFailed) as e:
            c.record(self.ctx, sid, item_id=self.drug, qty=2, new_batch=("N1", "2062-05-31", "month"))
        self.assertEqual(e.exception.code, "expiry_too_far")
        c.record(self.ctx, sid, item_id=self.drug, qty=2, new_batch=("N1", "2028-05-31", "month"))

    def test_a_new_lot_with_an_unusual_date_needs_a_reason_and_the_owner_is_told(self):
        """Codex on #798 (P2): 5 to 10 years passed at the count with no question."""
        c, sid = self.count()
        far = years(7).isoformat()
        for why in (None, "ok"):
            with self.assertRaises(ValidationFailed) as e:
                c.record(self.ctx, sid, item_id=self.drug, qty=2, new_batch=("N7", far, "month"), reason=why)
            self.assertEqual(e.exception.code, "count_reason_required")      # the code the screen asks a reason on
        self.assertEqual(self.db.one("SELECT count(*) n FROM batches WHERE item_id=?", (self.drug,))["n"], 0)
        c.record(self.ctx, sid, item_id=self.drug, qty=2, new_batch=("N7", far, "month"),
                 reason="التاريخ مطبوع كده على العلبة")
        self.assertEqual(len(self.notices("unusual_expiry_accepted")), 1)
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='count.unusual_expiry'")
        self.assertIn("مطبوع كده", json.loads(row["after_json"])["reason"])
        c.record(self.ctx, sid, item_id=self.brush, qty=1, new_batch=("N3", years(3).isoformat(), "month"))
        self.assertEqual(len(self.notices("unusual_expiry_accepted")), 1)    # a normal date asks nothing

    def test_switch_on_a_drug_surplus_counted_with_no_lot_is_held(self):
        c, sid = self.count()
        c.record(self.ctx, sid, item_id=self.drug, qty=3)
        c.record(self.ctx, sid, item_id=self.brush, qty=3)
        lines = {l["item_id"]: l for l in c.variances(self.ctx, sid)["lines"]}
        self.assertIsNone(lines[self.drug].get("problem"))                  # off: as before
        self.switch()
        lines = {l["item_id"]: l for l in c.variances(self.ctx, sid)["lines"]}
        self.assertEqual(lines[self.drug].get("problem"), "surplus_requires_batch")
        self.assertIn("تاريخ صلاحية", lines[self.drug]["problem_message"])
        self.assertIsNone(lines[self.brush].get("problem"))                 # not a drug

    def test_switch_on_a_lot_with_a_number_and_no_date_does_not_get_round_it(self):
        """Codex on #798 (P2): both ways through the count ended as stock with no expiry while the switch was on."""
        self.switch()
        c, sid = self.count()
        c.record(self.ctx, sid, item_id=self.drug, qty=2, new_batch=("NODATE", None, None))    # counted on the lot
        line = [l for l in c.variances(self.ctx, sid)["lines"] if l["item_id"] == self.drug][0]
        self.assertEqual(line.get("problem"), "surplus_requires_batch")
        self.assertIn("من غير تاريخ صلاحية", line["problem_message"])
        with self.assertRaises(AppError):
            c.approve(self.ctx, sid)
        self.assertEqual(self.balances(self.drug), [])
        c.cancel(self.ctx, sid)
        # the other way: counted with no lot, then an existing lot with no date is chosen for the increase
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.drug, "OLDNODATE", None)
        c2, sid2 = self.count()
        c2.record(self.ctx, sid2, item_id=self.drug, qty=3)
        c2.assign_surplus_batch(self.ctx, sid2, item_id=self.drug, batch_id=lot)
        line = [l for l in c2.variances(self.ctx, sid2)["lines"] if l["item_id"] == self.drug][0]
        self.assertEqual(line.get("problem"), "surplus_requires_batch")
        with self.assertRaises(AppError):
            c2.approve(self.ctx, sid2)
        self.assertEqual(self.balances(self.drug), [])
        # a dated lot is taken
        with self.db.transaction():
            dated = inv.get_or_create_batch(self.db, self.ctx, self.drug, "DATED", "2028-05-31", "month")
        c2.assign_surplus_batch(self.ctx, sid2, item_id=self.drug, batch_id=dated)
        line = [l for l in c2.variances(self.ctx, sid2)["lines"] if l["item_id"] == self.drug][0]
        self.assertIsNone(line.get("problem"))

    def test_switch_off_a_lot_with_no_date_counts_as_before(self):
        c, sid = self.count()
        c.record(self.ctx, sid, item_id=self.drug, qty=2, new_batch=("NODATE", None, None))
        line = [l for l in c.variances(self.ctx, sid)["lines"] if l["item_id"] == self.drug][0]
        self.assertIsNone(line.get("problem"))


class TestExpiredStock(Base):
    REASON = "العلب المنتهية موجودة فعلا وهنعزلها عن البيع"
    PAST = (T - timedelta(days=40)).isoformat()

    def snapshot(self):
        tables = ("batches", "stock_balances", "stock_movements", "count_sessions", "count_entries",
                  "count_line_batches", "audit_log", "notifications")
        return {table: [tuple(r) for r in self.db.all(f"SELECT * FROM {table} ORDER BY rowid")] for table in tables}

    def refusal_without_changes(self, code, call):
        before = self.snapshot()
        with self.assertRaises(AppError) as e:
            call()
        self.assertEqual(e.exception.code, code)
        self.assertEqual(self.snapshot(), before)

    def lot(self, expiry=None, number="EXPIRED1"):
        with self.db.transaction():
            return inv.get_or_create_batch(self.db, self.ctx, self.drug, number, expiry or self.PAST, "day")

    def assert_not_sellable(self, qty):
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.drug)["total_qty"], qty)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.drug, sellable_only=True)["total_qty"], 0)

    def test_purchasing_still_refuses_and_has_no_written_override(self):
        before = self.snapshot()
        iid, lid = self.draft(expiry=years(2).isoformat())
        with self.assertRaises(ValidationFailed) as e:
            self.pur.update_line(self.ctx, iid, lid, {"expiry_date": self.PAST}, None)
        self.assertEqual(e.exception.code, "expired")
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET expiry_date=? WHERE id=? AND org_id=?",
                            (self.PAST, lid, self.ctx.org_id))
        self.assertIn("expired", self.codes(iid, "error"))
        self.refusal_without_changes("validation_failed", lambda: self.pur.acknowledge(
            self.ctx, iid, "expired", self.REASON, lid, None))
        with self.assertRaises(AppError):
            self.pur.approve(self.ctx, iid, None)
        self.assertEqual(self.snapshot()["stock_movements"], before["stock_movements"])
        self.assertEqual(self.snapshot()["batches"], before["batches"])

    def test_adjustment_on_new_or_existing_expired_lot_requires_real_note(self):
        new = {"new_batch": {"batch_no": "NEWEXPIRED", "expiry": self.PAST}}
        existing = {"batch_id": self.lot()}
        for lot in (new, existing):
            for note in (None, "    ", "ok"):
                with self.subTest(lot=lot, note=note):
                    self.refusal_without_changes("expired_stock_reason_required", lambda: adjust.adjust(
                        self.db, self.ctx, self.drug, qty_delta=2, reason="found", note=note, **lot))
            adjust.adjust(self.db, self.ctx, self.drug, qty_delta=2, reason="found", note="  " + self.REASON, **lot)
        self.assert_not_sellable(4)
        movements = self.db.all("SELECT note FROM stock_movements WHERE item_id=? AND org_id=?", (self.drug, self.ctx.org_id))
        self.assertEqual([r["note"] for r in movements], [self.REASON, self.REASON])
        self.assertEqual(len(self.notices("expired_stock_accepted")), 2)
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=-1, reason="expired", **existing)
        self.assert_not_sellable(3)

    def test_adjustment_and_count_allow_a_lot_on_its_expiry_day(self):
        lot = self.lot(T.isoformat())
        adjust.adjust(self.db, self.ctx, self.drug, qty_delta=1, reason="found", batch_id=lot)
        c = Counting(self.db)
        sid = c.create(self.ctx, title="جرد يوم نهاية الصلاحية")
        c.record(self.ctx, sid, item_id=self.drug, qty=2, batch_id=lot)
        c.approve(self.ctx, sid)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.drug, sellable_only=True)["total_qty"], 2)
        self.assertEqual(self.notices("expired_stock_accepted"), [])

    def test_count_on_new_or_existing_expired_lot_requires_reason_and_records_it(self):
        c = Counting(self.db)
        sid = c.create(self.ctx, title="جرد تشغيلة منتهية")
        for lot in ({"new_batch": ("NEWEXPIRED", self.PAST, "day")}, {"batch_id": self.lot()}):
            for reason in (None, "   ", "ok"):
                self.refusal_without_changes("count_reason_required", lambda: c.record(
                    self.ctx, sid, item_id=self.drug, qty=2, reason=reason, **lot))
            c.record(self.ctx, sid, item_id=self.drug, qty=2, reason=self.REASON, **lot)
        self.assertEqual(self.balances(self.drug), [])
        self.assertEqual(c.precheck(self.ctx, sid)["blocking"], [])
        c.approve(self.ctx, sid)
        self.assert_not_sellable(4)
        rows = self.db.all("SELECT after_json FROM audit_log WHERE org_id=? AND action='count.expired_entry'",
                           (self.ctx.org_id,))
        self.assertEqual([json.loads(r["after_json"])["reason"] for r in rows], [self.REASON, self.REASON])
        self.assertEqual(len(self.notices("expired_stock_accepted")), 2)

    def test_expired_surplus_choice_needs_reason_and_keeps_previous_choice_on_refusal(self):
        old, fresh = self.lot(), self.lot(years(2).isoformat(), "FRESH1")
        c = Counting(self.db)
        sid = c.create(self.ctx, title="اختيار تشغيلة للزيادة")
        c.record(self.ctx, sid, item_id=self.drug, qty=5)
        c.assign_surplus_batch(self.ctx, sid, item_id=self.drug, batch_id=fresh)
        for reason in (None, "   ", "ok"):
            self.refusal_without_changes("count_reason_required", lambda: c.assign_surplus_batch(
                self.ctx, sid, item_id=self.drug, batch_id=old, reason=reason))
        c.assign_surplus_batch(self.ctx, sid, item_id=self.drug, batch_id=old, reason=self.REASON)
        c.approve(self.ctx, sid)
        self.assert_not_sellable(5)
        r = self.db.one("SELECT after_json FROM audit_log WHERE org_id=? AND action='count.surplus_batch' ORDER BY rowid DESC LIMIT 1",
                        (self.ctx.org_id,))
        self.assertEqual(json.loads(r["after_json"])["reason"], self.REASON)

    def test_count_routes_require_text_for_expired_stock_and_allow_unexpired_without_reason(self):
        self.http_login()
        c = Counting(self.db)
        sid = c.create(self.ctx, title="جرد اختبار مسار السبب")
        def post(suffix, body):
            return self.c.post(f"/api/counts/{sid}/{suffix}", headers=H, json={"item_id": self.drug, **body})

        entry = {"qty": 2, "batch_no": "APIEXPIRED", "expiry": self.PAST}
        before = self.snapshot()
        for reason in ({"written": "not a text field"}, 123456):
            self.assertEqual(post("entries", {**entry, "reason": reason}).status_code, 422)
            self.assertEqual(self.snapshot(), before)
        self.assertEqual(post("entries", {**entry, "reason": self.REASON}).status_code, 200)
        self.assertEqual(post("entries", {"qty": 2, "batch_no": "APIFRESH", "expiry": years(2).isoformat()}).status_code, 200)
        c.cancel(self.ctx, sid)
        sid = c.create(self.ctx, title="اختبار اختيار تشغيلة")
        c.record(self.ctx, sid, item_id=self.drug, qty=2)
        old, fresh = self.lot(), self.lot(years(2).isoformat(), "APIFRESH2")
        self.assertEqual(post("lines/batch", {"batch_id": fresh}).status_code, 200)
        before = self.snapshot()
        r = post("lines/batch", {"batch_id": old, "reason": {"reason": self.REASON}})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.snapshot(), before)
        r = post("lines/batch", {"batch_id": old, "reason": self.REASON})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["batch_id"], old)

    def test_approval_rechecks_expiry_after_a_direct_count_or_surplus_choice(self):
        c = Counting(self.db)
        for select_surplus in (False, True):
            lot = self.lot(T.isoformat(), "ATEXPIRY" + str(select_surplus))
            sid = c.create(self.ctx, title="الجرد قبل نهاية الصلاحية")
            if select_surplus:
                c.record(self.ctx, sid, item_id=self.drug, qty=3)
                c.assign_surplus_batch(self.ctx, sid, item_id=self.drug, batch_id=lot)
            else:
                c.record(self.ctx, sid, item_id=self.drug, qty=3, batch_id=lot)
            adjust.correct_expiry(self.db, self.ctx, self.drug, lot, expiry=self.PAST, reason=self.REASON)
            self.assertEqual([r["code"] for r in c.precheck(self.ctx, sid)["blocking"]],
                             ["expired_choice_reason_required" if select_surplus else "expired_count_reason_required"])
            self.refusal_without_changes("count_problems", lambda: c.approve(self.ctx, sid))
            c.cancel(self.ctx, sid)


class TestCorrectExpiry(Base):
    """F7: nothing could change a lot's date; the only way was a loss and a surplus at a stocktake."""

    def setUp(self):
        super().setUp()
        with self.db.transaction():
            self.lot = inv.get_or_create_batch(self.db, self.ctx, self.drug, "SLIP1", "2030-05-31", "month")
            inv.post_movement(self.db, self.ctx, item_id=self.drug, qty_delta=5, batch_id=self.lot,
                              movement_type="purchase", unit_cost=Decimal("10"))

    def fix(self, expiry="05/2027", reason="غلطة كتابة: المطبوع على العلبة 05/2027", lot=None, ctx=None, item=None):
        return adjust.correct_expiry(self.db, ctx or self.ctx, item or self.drug, lot or self.lot,
                                     expiry=expiry, reason=reason)

    def ledger(self):
        return [tuple(r) for r in self.db.all("SELECT id, batch_id, qty_delta FROM stock_movements ORDER BY rowid")]

    def test_the_lot_moves_to_the_right_month_and_the_ledger_is_untouched(self):
        before = self.ledger()
        r = self.fix()
        self.assertEqual((r["before"], r["after"]), ("2030-05-31", "2027-05-31"))
        self.assertEqual(self.ledger(), before)
        self.assertEqual(self.balances(self.drug), [(True, 5)])
        row = self.db.one("SELECT * FROM audit_log WHERE action='batch.expiry_correct'")
        self.assertEqual(row["entity_id"], self.lot)
        self.assertEqual(json.loads(row["before_json"])["expiry_date"], "2030-05-31")
        self.assertEqual(json.loads(row["after_json"])["expiry_date"], "2027-05-31")
        self.assertIn("غلطة كتابة", json.loads(row["after_json"])["reason"])
        n = self.notices("expiry_corrected")
        self.assertEqual(len(n), 1)
        self.assertIn("31/05/2030", n[0]["body"])
        got = rep.stock_report(self.db, self.ctx, today=date(2027, 3, 1), months=6)["expiring"]
        self.assertEqual([(e["batch_no"], e["expiry_date"]) for e in got], [("SLIP1", "2027-05-31")])

    def test_what_is_refused_and_nothing_changes(self):
        cases = (
            (dict(reason="ok"), ValidationFailed, "reason_required"),
            (dict(expiry=""), ValidationFailed, "expiry_invalid"),
            (dict(expiry="13/2027"), ValidationFailed, "expiry_invalid"),
            (dict(expiry="0562"), ValidationFailed, "expiry_too_far"),
            (dict(expiry="05/2030"), ValidationFailed, "same_expiry"),
            (dict(lot="not-a-lot"), NotFound, None),
            (dict(item=self.brush), NotFound, None),               # the lot of another item
        )
        for kw, err, code in cases:
            with self.assertRaises(err, msg=str(kw)) as e:
                self.fix(**kw)
            if code:
                self.assertEqual(e.exception.code, code)
        staff = replace(self.ctx, permissions=self.ctx.permissions - {"inventory.adjust"})
        with self.assertRaises(Forbidden):
            self.fix(ctx=staff)
        _, other = self.second_tenant()
        with self.assertRaises(NotFound):
            self.fix(ctx=other)
        self.assertEqual(self.db.one("SELECT expiry_date FROM batches WHERE id=?", (self.lot,))["expiry_date"],
                         "2030-05-31")
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='batch.expiry_correct'")["n"], 0)

    def test_two_lots_never_become_one(self):
        with self.db.transaction():
            inv.get_or_create_batch(self.db, self.ctx, self.drug, "SLIP1", "2027-05-31", "month")
        with self.assertRaises(Conflict) as e:
            self.fix()
        self.assertEqual(e.exception.code, "lot_exists")

    def test_a_lot_standing_at_two_prices_is_corrected_row_by_row(self):
        """Codex on #798 (P2): the second price row of the same lot was refused as «lot_exists» for ever."""
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=4000 WHERE id=?", (self.lot,))
            other = inv.get_or_create_batch(self.db, self.ctx, self.drug, "SLIP1", "2030-05-31", "month",
                                            public_price=4500)
        self.assertNotEqual(other, self.lot)
        self.fix()
        self.fix(lot=other)
        self.assertEqual([r["expiry_date"] for r in self.db.all(
            "SELECT expiry_date FROM batches WHERE item_id=? ORDER BY price_variant", (self.drug,))],
            ["2027-05-31", "2027-05-31"])

    def test_a_hospital_lot_is_not_ours_to_correct(self):
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.lot,))
        with self.assertRaises(Conflict) as e:
            self.fix()
        self.assertEqual(e.exception.code, "hospital_batch")

    def test_a_past_date_is_a_correction_too_and_the_lot_stops_selling(self):
        past = T - timedelta(days=40)
        self.fix(expiry=f"{past.month:02d}/{past.year}", reason="العلبة منتهية فعلًا والتاريخ اتكتب غلط")
        self.assertEqual(rep.expiry_strip(self.db, self.ctx, 6)["expired"], 1)

    def test_the_route(self):
        self.http_login()
        url = f"/api/items/{self.drug}/batches/{self.lot}/expiry"
        r = self.c.post(url, headers=H, json={"expiry": "0562", "reason": "غلطة كتابة واضحة"})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (422, "expiry_too_far"))
        r = self.c.post(url, headers=H, json={"expiry": "05/2027", "reason": "غلطة كتابة واضحة"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["after"], "2027-05-31")
        self.assertEqual(self.c.post(url, json={"expiry": "05/2028", "reason": "غلطة كتابة واضحة"}).status_code, 401)


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, itemId] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/items/' + itemId);
  await p.waitForSelector('[data-expfix]');
  await p.locator('[data-expfix]').first().click();
  await p.waitForSelector('dialog [name=ne]');
  await p.locator('dialog [name=ne]').fill('0562');
  await p.locator('dialog [name=why]').fill('غلطة كتابة واضحة');
  await p.locator('dialog [data-ef-save]').click();
  await p.waitForFunction(() => document.querySelector('dialog [data-ef-msg]').textContent.length > 0);
  const refused = await p.evaluate(() => document.querySelector('dialog [data-ef-msg]').textContent);
  await p.locator('dialog [name=ne]').fill('05/2027');
  const [r] = await Promise.all([p.waitForResponse((r) => r.url().includes('/expiry') && r.request().method() === 'POST'),
    p.locator('dialog [data-ef-save]').click()]);
  await p.waitForFunction(() => !document.querySelector('dialog [data-ef-save]'));
  // the adjust form: the two new-lot fields show for an increase with no lot chosen, and only then
  await p.waitForSelector('#adjForm');
  const shown = () => p.evaluate(() => [...document.querySelectorAll('#adjForm [data-adj-new]')].map((x) => !x.hidden));
  const out0 = await shown();
  await p.locator('#adjForm [name=mode]').selectOption('in');
  const in1 = await shown();
  await p.locator('#adjForm [name=b]').selectOption({ index: 1 });
  const in2 = await shown();
  console.log(JSON.stringify({ refused, status: r.status(), out0, in1, in2 })); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestScreen(Base):
    def setUp(self):
        super().setUp()
        with self.db.transaction():
            self.lot = inv.get_or_create_batch(self.db, self.ctx, self.drug, "SLIP1", "2030-05-31", "month")
            inv.post_movement(self.db, self.ctx, item_id=self.drug, qty_delta=5, batch_id=self.lot,
                              movement_type="purchase", unit_cost=Decimal("10"))

    def test_the_card_corrects_a_date_and_the_adjust_form_offers_a_new_lot(self):
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.drug)
        self.assertIn("10", out["refused"], out)                 # the server's refusal is shown in the dialog
        self.assertEqual(out["status"], 200, out)
        self.assertEqual(self.db.one("SELECT expiry_date FROM batches WHERE id=?", (self.lot,))["expiry_date"],
                         "2027-05-31")
        self.assertEqual((out["out0"], out["in1"], out["in2"]), ([False, False], [True, True], [False, False]), out)


EXPIRED_PICKER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid, itemId, lot, reason] = process.argv.slice(1);
""" + LOGIN + r"""
  let written = '';
  const prompts = [];
  p.on('dialog', async (d) => {
    prompts.push({ type: d.type(), message: d.message() });
    if (written) await d.accept(written);
    else await d.dismiss();
  });
  await p.goto(base + '/#/counts/' + sid);
  await p.locator('#cntVar').click();
  const selector = p.locator(`select[data-lot="${itemId}"]`);
  const button = p.locator(`button[data-lotgo="${itemId}"]`);
  await selector.selectOption(lot);
  const postStatus = (status) => p.waitForResponse((r) =>
    r.url().endsWith('/lines/batch') && r.request().method() === 'POST' && r.status() === status);
  await Promise.all([postStatus(422), button.click()]);
  await p.waitForFunction(() => !document.querySelector('[data-lotgo]').disabled);
  written = reason;
  const [accepted] = await Promise.all([postStatus(200), button.click()]);
  await p.waitForFunction(() => document.querySelector('.b-ok')?.textContent.includes('التشغيلة المختارة'));
  console.log(JSON.stringify({ prompts, accepted: accepted.request().postDataJSON(), chosen: await selector.inputValue() }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


EXPIRED_TYPED_ENTRY = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid, barcode, expiry, reason] = process.argv.slice(1);
""" + LOGIN + r"""
  const prompts = [];
  p.on('dialog', async (d) => {
    prompts.push({ type: d.type(), message: d.message() });
    if (d.type() === 'prompt') await d.accept(reason);
    else await d.dismiss();
  });
  await p.goto(base + '/#/counts/' + sid);
  await p.locator('#cntQ').fill(barcode);
  await p.locator('#cntQ').press('Enter');
  await p.locator('#cntFound').click();
  await p.locator('#cntQty').fill('3');
  await p.locator('#cntBatch').fill('typed-old');
  await p.locator('#cntExp').fill(expiry);
  const [accepted] = await Promise.all([p.waitForResponse((r) =>
    r.url().endsWith('/entries') && r.request().method() === 'POST' && r.status() === 200), p.locator('#cntSave').click()]);
  console.log(JSON.stringify({ prompts, accepted: accepted.request().postDataJSON() }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestExpiredPickerScreen(Base):
    def test_expired_new_lot_prompts_while_recording_count(self):
        barcode = "6221043010397"
        cat.add_barcode(self.db, self.ctx, self.drug, barcode)
        sid = Counting(self.db).create(self.ctx, title="سبب تسجيل تشغيلة منتهية")
        out = run_node(self, EXPIRED_TYPED_ENTRY, "owner", OWNER_PW, sid, barcode, TestExpiredStock.PAST,
                       TestExpiredStock.REASON)
        self.assertEqual([p["type"] for p in out["prompts"]], ["prompt"], out)
        self.assertIn("منتهية الصلاحية", out["prompts"][0]["message"])
        self.assertEqual(out["accepted"]["reason"], TestExpiredStock.REASON)
        self.assertEqual(self.balances(self.drug), [])
        self.assertEqual(len(self.notices("expired_stock_accepted")), 1)

    def test_surplus_picker_prompts_and_retries_the_same_expired_lot(self):
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.drug, "OLD1", TestExpiredStock.PAST, "day")
        c = Counting(self.db)
        sid = c.create(self.ctx, title="سبب الجرد للمنتهي")
        c.record(self.ctx, sid, item_id=self.drug, qty=3)
        out = run_node(self, EXPIRED_PICKER, "owner", OWNER_PW, sid, self.drug, lot, TestExpiredStock.REASON)
        self.assertEqual([p["type"] for p in out["prompts"]], ["prompt", "prompt"], out)
        self.assertTrue(all("منتهية الصلاحية" in p["message"] for p in out["prompts"]), out)
        self.assertEqual(out["accepted"], {"item_id": self.drug, "batch_id": lot, "reason": TestExpiredStock.REASON})
        self.assertEqual(out["chosen"], lot)
        self.assertEqual(self.balances(self.drug), [])  # selecting the lot never approves the count
        self.assertEqual(len(self.notices("expired_stock_accepted")), 1)


if __name__ == "__main__":
    import unittest
    unittest.main()

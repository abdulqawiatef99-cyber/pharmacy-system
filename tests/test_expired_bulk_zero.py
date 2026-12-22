"""Zero the expired stock in one go (owner 15/12/2026: about 150 expired lots with a balance were zeroed one by one).

`app/inventory/expired_bulk.py`: every expired lot with a balance (the expiry report's «expired» list), a selection,
a mandatory reason, a preview with the count and the value at cost, then ONE adjustment made of ordinary stock
movements and one audit row in the name of whoever ran it. Its own permission (owner and manager by default, per
person), its own switch (closed by default, the owner opens it), nothing deleted, whole units and whole piasters,
once only, and a clear Arabic refusal for every impossible entry. Synthetic data only."""
import json
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from app.catalog import service as cat
from app.core import people
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.core.permissions import DEFAULT_ROLES, GROUPS, PERMISSIONS
from app.inventory import adjust
from app.inventory import expired_bulk as eb
from app.inventory import service as inv
from app.reports import expiry as exp
from app.sales.service import local_today
from tests.helpers import DBTestCase

ROOT = Path(__file__).resolve().parents[1]
PW = "Staff-Pass-2026"
REASON = "منتهي، عُدّ ووُضع في علبة المنتهي"

from tests.test_api import APICase, H


class Shelf:
    def item(self, name, price=1000, pack=1, hidden=0):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": pack, "public_price": price})
        if hidden:
            with self.db.transaction():
                self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (it,))
        return it

    def lot(self, item, batch_no, days, qty, cost="2.50", owner=None, ctx=None):
        """A lot that expired `-days` ago (days < 0) or expires in `days` days, received with `qty` units."""
        ctx = ctx or self.ctx
        expiry = (local_today() + timedelta(days=days)).isoformat() if days is not None else None
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, ctx, item, batch_no, expiry)
            if owner:
                self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, b))
            inv.post_movement(self.db, ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal(cost) if cost is not None else None)
        return b

    def open_feature(self):
        eb.set_enabled(self.db, self.ctx, True)

    def bal(self, batch):
        return inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id,
                             self.db.one("SELECT item_id FROM batches WHERE id=?", (batch,))["item_id"], batch)

    def counts(self):
        return (self.db.one("SELECT count(*) n FROM stock_movements")["n"],
                self.db.one("SELECT count(*) n FROM audit_log")["n"])

    def lines(self, *pairs):
        return [{"batch_id": b, "qty": q} for b, q in pairs]

    def staff(self, role, username):
        uid = people.add_user(self.db, self.ctx, username=username, full_name=username, password=PW, role_code=role)
        return uid, self.login(username, PW)


class TestPermissionAndDefaults(Shelf, DBTestCase):
    def test_its_own_permission_owner_and_manager_by_default(self):
        self.assertIn(eb.PERMISSION, PERMISSIONS)
        self.assertIn(eb.PERMISSION, dict(GROUPS)["المخزون"])
        self.assertEqual([r for r in ("owner", "manager", "pharmacist", "assistant") if eb.PERMISSION in DEFAULT_ROLES[r][1]],
                         ["owner", "manager"])

    def test_opened_and_closed_per_person(self):
        self.open_feature()
        a = self.item("Synthetic Expired A")
        b = self.lot(a, "A1", -10, 4)
        mgr_id, mgr = self.staff("manager", "mgr1")
        self.assertEqual(len(eb.candidates(self.db, mgr)["lots"]), 1)              # the manager by default
        people.set_exception(self.db, self.ctx, mgr_id, eb.PERMISSION, "deny")      # closed for him alone
        mgr = self.login("mgr1", PW)
        for call in (lambda: eb.candidates(self.db, mgr), lambda: eb.preview(self.db, mgr, self.lines((b, 4)), REASON),
                     lambda: eb.execute(self.db, mgr, self.lines((b, 4)), REASON)):
            with self.assertRaises(Forbidden) as e:
                call()
            self.assertIn("تصفير المنتهي جماعي", str(e.exception))
        ph_id, ph = self.staff("pharmacist", "ph1")
        with self.assertRaises(Forbidden):                                          # not the pharmacist's by default
            eb.execute(self.db, ph, self.lines((b, 4)), REASON)
        people.set_exception(self.db, self.ctx, ph_id, eb.PERMISSION, "grant")      # opened for him alone
        ph = self.login("ph1", PW)
        got = eb.execute(self.db, ph, self.lines((b, 4)), REASON)
        self.assertEqual(got["lots"], 1)
        self.assertNotIn("value_cost", got)                 # the pharmacist does not see costs: none in the answer
        self.assertEqual(self.bal(b), 0)

    def test_assistant_is_refused(self):
        _, ast = self.staff("assistant", "asst1")
        with self.assertRaises(Forbidden):
            eb.candidates(self.db, ast)


class TestClosedByDefault(Shelf, DBTestCase):
    def test_closed_until_the_owner_opens_it(self):
        a = self.item("Synthetic Expired A")
        b = self.lot(a, "A1", -10, 4)
        self.assertFalse(eb.enabled(self.db, self.ctx.org_id))
        listed = eb.candidates(self.db, self.ctx)                  # the list shows, so the owner can see it first
        self.assertFalse(listed["enabled"])
        self.assertEqual([x["batch_id"] for x in listed["lots"]], [b])
        before = self.counts()
        for call in (eb.preview, eb.execute):
            with self.assertRaises(Conflict) as e:
                call(self.db, self.ctx, self.lines((b, 4)), REASON)
            self.assertEqual(e.exception.code, "expired_bulk_off")
            self.assertIn("مغلق", str(e.exception))
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.bal(b), 4)

    def test_only_the_owner_opens_and_closes_it(self):
        mgr_id, mgr = self.staff("manager", "mgr1")
        people.set_exception(self.db, self.ctx, mgr_id, "settings.manage", "grant")
        mgr = self.login("mgr1", PW)
        with self.assertRaises(Forbidden) as e:
            eb.set_enabled(self.db, mgr, True)
        self.assertIn("للمالك فقط", str(e.exception))
        for bad in (None, "true", 1, 0):
            with self.assertRaises(ValidationFailed):
                eb.set_enabled(self.db, self.ctx, bad)
        self.assertFalse(eb.enabled(self.db, self.ctx.org_id))
        self.assertEqual(eb.set_enabled(self.db, self.ctx, True), {"enabled": True})
        row = self.db.one("SELECT * FROM audit_log WHERE action='settings.expired_bulk_zero' ORDER BY rowid DESC")
        self.assertEqual((row["user_id"], json.loads(row["after_json"])),
                         (self.ctx.user_id, {"enabled": True}))
        eb.set_enabled(self.db, self.ctx, False)
        self.assertFalse(eb.enabled(self.db, self.ctx.org_id))

    def test_one_pharmacy_switch_does_not_open_another(self):
        self.open_feature()
        _, other = self.second_tenant()
        self.assertFalse(eb.enabled(self.db, other.org_id))


class TestTheList(Shelf, DBTestCase):
    def test_exactly_the_expiry_reports_expired_list(self):
        a, b_, hid = self.item("Alpha Expired"), self.item("Beta Mixed"), self.item("Hidden Expired", hidden=1)
        x1 = self.lot(a, "X1", -40, 3)
        x2 = self.lot(b_, "X2", -1, 5)
        self.lot(b_, "N1", 60, 7)                          # not expired yet
        self.lot(b_, "H1", -5, 2, owner="hospital")        # the hospital's lot: never ours to zero
        self.lot(a, None, None, 9)                         # no expiry date: not on the list
        xh = self.lot(hid, "XH", -3, 1)
        emptied = self.lot(a, "X0", -20, 2)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=a, qty_delta=-2, batch_id=emptied, movement_type="adjustment",
                              unit_cost=Decimal("2.50"))
        got = eb.candidates(self.db, self.ctx)
        report = exp.expiry_list(self.db, self.ctx, "expired", today=local_today(), months=6)
        self.assertEqual([x["batch_id"] for x in got["lots"]], [r["batch_id"] for r in report["rows"]])
        self.assertEqual(sorted(x["batch_id"] for x in got["lots"]), sorted([x1, x2, xh]))
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.assertNotIn(xh, [x["batch_id"] for x in eb.candidates(self.db, blind)["lots"]])
        by = {x["batch_id"]: x for x in got["lots"]}
        self.assertEqual((by[x1]["qty"], by[x1]["value_cost"]), (3, 750))          # 3 × 2.50 = 7.50 = 750 piasters
        no_costs = replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"})
        self.assertTrue(all("value_cost" not in x for x in eb.candidates(self.db, no_costs)["lots"]))


class TestZeroing(Shelf, DBTestCase):
    def setUp(self):
        super().setUp()
        self.open_feature()
        self.a, self.b = self.item("Alpha Expired", pack=10), self.item("Beta Expired")
        self.x1 = self.lot(self.a, "X1", -40, 3, cost="1.333")         # 3 × 1.333 = 3.999 -> 400 piasters
        self.x2 = self.lot(self.a, "X2", -2, 10, cost="1.333")
        self.x3 = self.lot(self.b, "X3", -1, 1, cost="12.50")
        self.near = self.lot(self.b, "N1", 30, 4, cost="12.50")

    def test_preview_writes_nothing_and_says_what_will_happen(self):
        before = self.counts()
        v = eb.preview(self.db, self.ctx, self.lines((self.x1, 3), (self.x2, 10), (self.x3, 1)), "  منتهي   صلاحية  ")
        self.assertEqual(self.counts(), before)
        # average cost of Alpha 1.333: 3 units -> 3.999 -> 400; 10 units -> 13.33 -> 1333; Beta 1 × 12.50 -> 1250
        self.assertEqual((v["lots"], v["items"], v["units"], v["value_cost"], v["no_cost_lots"], v["reason"]),
                         (3, 2, 14, 400 + 1333 + 1250, 0, "منتهي صلاحية"))
        self.assertIsInstance(v["value_cost"], int)

    def test_one_adjustment_ordinary_movements_one_audit_row(self):
        mv0, au0 = self.counts()
        chosen = self.lines((self.x1, 3), (self.x2, 10), (self.x3, 1))
        v = eb.preview(self.db, self.ctx, chosen, REASON)
        r = eb.execute(self.db, self.ctx, chosen, REASON)
        self.assertEqual((r["lots"], r["items"], r["units"], r["value_cost"]), (3, 2, 14, v["value_cost"]))
        for b in (self.x1, self.x2, self.x3):
            self.assertEqual(self.bal(b), 0)
        self.assertEqual(self.bal(self.near), 4)                            # a lot that was not chosen is untouched
        moves = self.db.all("SELECT * FROM stock_movements WHERE ref_id=?", (r["id"],))
        self.assertEqual(len(moves), 3)
        self.assertEqual({(m["movement_type"], m["reason"], m["ref_type"], m["note"]) for m in moves},
                         {("damage", "expired", "manual_adjust", REASON)})
        self.assertEqual(sorted(m["qty_delta"] for m in moves), [-10, -3, -1])
        self.assertTrue(all(isinstance(m["qty_delta"], int) for m in moves))
        mv1, au1 = self.counts()
        self.assertEqual(mv1, mv0 + 3)                                     # only added, nothing removed
        rows = self.db.all("SELECT * FROM audit_log WHERE action=?", (eb.EVENT,))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["user_id"], rows[0]["entity_id"]), (self.ctx.user_id, r["id"]))
        self.assertGreaterEqual(au1, au0 + 1)
        note = self.db.one("SELECT * FROM notifications WHERE kind='stock_loss' ORDER BY rowid DESC")
        self.assertIn("تصفير المنتهي جماعي: 3 تشغيلة — 14 وحدة", note["title"])
        # the loss report values it exactly as the adjustment recorded it
        loss = adjust.loss_report(self.db, self.ctx, local_today().isoformat(), local_today().isoformat())
        expired = [g for g in loss["groups"] if g["reason"] == "expired"][0]
        self.assertEqual((expired["qty_out"], expired["value"]), (14, -r["value_cost"]))
        # the item card and the stock check still agree with the ledger
        self.assertEqual(self.db.one("SELECT coalesce(sum(qty_delta),0) s FROM stock_movements WHERE batch_id=?",
                                     (self.x2,))["s"], 0)

    def test_twice_is_once(self):
        chosen = self.lines((self.x1, 3), (self.x3, 1))
        eb.execute(self.db, self.ctx, chosen, REASON)
        after = self.counts()
        with self.assertRaises(Conflict) as e:
            eb.execute(self.db, self.ctx, chosen, REASON)           # the second press: the lots are already zero
        self.assertEqual(e.exception.code, "lot_empty")
        self.assertIn("صُفِّرت بالفعل", str(e.exception))
        self.assertEqual(self.counts(), after)
        self.assertEqual(len(self.db.all("SELECT 1 FROM audit_log WHERE action=?", (eb.EVENT,))), 1)

    def test_a_lot_whose_balance_changed_since_the_preview_refuses_everything(self):
        chosen = self.lines((self.x1, 3), (self.x2, 10))
        eb.preview(self.db, self.ctx, chosen, REASON)
        with self.db.transaction():                                 # a sale of 1 unit between preview and confirm
            inv.post_movement(self.db, self.ctx, item_id=self.a, qty_delta=-1, batch_id=self.x2, movement_type="sale",
                              unit_cost=Decimal("1.333"))
        before = self.counts()
        with self.assertRaises(Conflict) as e:
            eb.execute(self.db, self.ctx, chosen, REASON)
        self.assertEqual(e.exception.code, "balance_changed")
        self.assertIn("تغيّر من وقت المعاينة", str(e.exception))
        self.assertEqual(self.counts(), before)
        self.assertEqual((self.bal(self.x1), self.bal(self.x2)), (3, 9))      # all or nothing

    def test_the_value_seen_in_the_preview_is_the_value_posted(self):
        chosen = self.lines((self.x1, 3), (self.x3, 1))
        v = eb.preview(self.db, self.ctx, chosen, REASON)["value_cost"]
        with self.db.transaction():          # a purchase on another lot of Beta moves its average cost
            inv.post_movement(self.db, self.ctx, item_id=self.b, qty_delta=1, batch_id=self.near,
                              movement_type="purchase", unit_cost=Decimal("20.00"))
        before = self.counts()
        with self.assertRaises(Conflict) as e:
            eb.execute(self.db, self.ctx, chosen, REASON, value_cost=v)
        self.assertEqual(e.exception.code, "value_changed")
        self.assertIn("تغيّرت من وقت المعاينة", str(e.exception))
        self.assertEqual(self.counts(), before)
        fresh = eb.preview(self.db, self.ctx, chosen, REASON)["value_cost"]
        self.assertNotEqual(fresh, v)
        self.assertEqual(eb.execute(self.db, self.ctx, chosen, REASON, value_cost=fresh)["value_cost"], fresh)

    def test_a_bad_preview_value_is_refused(self):
        for bad in (-1, 1.5, "400", True):
            with self.assertRaises(ValidationFailed) as e:
                eb.execute(self.db, self.ctx, self.lines((self.x1, 3)), REASON, value_cost=bad)
            self.assertEqual(e.exception.code, "value_invalid")
        self.assertEqual(self.bal(self.x1), 3)

    def test_no_cost_comparison_for_someone_who_may_not_see_costs(self):
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"})
        r = eb.execute(self.db, blind, self.lines((self.x1, 3)), REASON, value_cost=1)    # a guess tells nothing
        self.assertNotIn("value_cost", r)
        self.assertEqual(self.bal(self.x1), 0)

    def test_an_item_with_no_recorded_cost_is_said_apart(self):
        c = self.item("Gamma No Cost")
        xc = self.lot(c, "XC", -3, 2, cost=None)
        v = eb.preview(self.db, self.ctx, self.lines((xc, 2), (self.x3, 1)), REASON)
        self.assertEqual((v["value_cost"], v["no_cost_lots"]), (1250, 1))
        r = eb.execute(self.db, self.ctx, self.lines((xc, 2), (self.x3, 1)), REASON)
        self.assertEqual((r["value_cost"], r["no_cost_lots"], r["units"]), (1250, 1, 3))
        self.assertEqual(self.bal(xc), 0)


class TestRefusals(Shelf, DBTestCase):
    """Every impossible entry is refused in clear Arabic, and nothing is written."""

    def setUp(self):
        super().setUp()
        self.open_feature()
        self.a = self.item("Alpha Expired")
        self.x1 = self.lot(self.a, "X1", -10, 3)

    def refused(self, lines, reason=REASON, exc=(ValidationFailed, Conflict), code=None, ctx=None):
        before = self.counts()
        for call in (eb.preview, eb.execute):
            with self.assertRaises(exc) as e:
                call(self.db, ctx or self.ctx, lines, reason)
            self.assertRegex(str(e.exception), "[؀-ۿ]")              # an Arabic sentence
            if code:
                self.assertEqual(e.exception.code, code)
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.bal(self.x1), 3)

    def test_reason_is_required(self):
        for bad in (None, "", "   ", "abc", 5, ["منتهي الصلاحية"]):
            self.refused(self.lines((self.x1, 3)), reason=bad, exc=ValidationFailed, code="reason_required")
        self.refused(self.lines((self.x1, 3)), reason="م" * 201, exc=ValidationFailed, code="reason_too_long")

    def test_nothing_chosen(self):
        for bad in ([], None, "x", {"batch_id": self.x1, "qty": 3}):
            self.refused(bad, exc=ValidationFailed, code="nothing_selected")

    def test_bad_lines(self):
        self.refused(["x"], exc=ValidationFailed, code="lines_invalid")
        self.refused([{"qty": 3}], exc=ValidationFailed, code="lot_invalid")
        self.refused([{"batch_id": "", "qty": 3}], exc=ValidationFailed, code="lot_invalid")
        self.refused([{"batch_id": "x" * 65, "qty": 3}], exc=ValidationFailed, code="lot_invalid")

    def test_quantity_must_be_a_whole_positive_number(self):
        for bad in (0, -3, 2.5, 3.0, "3", True, None, Decimal("3")):
            self.refused(self.lines((self.x1, bad)), exc=ValidationFailed, code="qty_invalid")

    def test_the_same_lot_twice(self):
        self.refused(self.lines((self.x1, 3), (self.x1, 3)), exc=ValidationFailed, code="lot_twice")

    def test_too_many_lots(self):
        with mock.patch.object(eb, "MAX_LOTS", 1):
            b = self.item("Beta Expired")
            x2 = self.lot(b, "X2", -1, 1)
            self.refused(self.lines((self.x1, 3), (x2, 1)), exc=ValidationFailed, code="too_many_lots")

    def test_unknown_lot_and_another_pharmacys_lot(self):
        self.refused(self.lines(("no-such-lot", 3)), exc=ValidationFailed, code="lot_invalid")
        _, other = self.second_tenant()
        theirs = self.lot(cat.create_item(self.db, other, {"name_en": "Their Expired", "pack_size": 1,
                                                           "public_price": 500}), "T1", -5, 2, ctx=other)
        self.refused(self.lines((theirs, 2)), exc=ValidationFailed, code="lot_invalid")
        self.assertEqual(inv.batch_qty(self.db, other.org_id, other.branch_id,
                                       self.db.one("SELECT item_id FROM batches WHERE id=?", (theirs,))["item_id"],
                                       theirs), 2)

    def test_a_lot_of_another_branch(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)", ("br2", self.ctx.org_id, "فرع ثان"))
        there = replace(self.ctx, branch_id="br2")
        xb = self.lot(self.a, "XB", -4, 2, ctx=there)
        self.refused(self.lines((xb, 2)), exc=Conflict, code="lot_empty")       # nothing of it on this branch
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, "br2", self.a, xb), 2)
        self.assertNotIn(xb, [x["batch_id"] for x in eb.candidates(self.db, self.ctx)["lots"]])

    def test_hospital_lot(self):
        h = self.lot(self.a, "H1", -5, 2, owner="hospital")
        self.refused(self.lines((h, 2)), exc=Conflict, code="hospital_batch")

    def test_a_lot_that_has_not_expired(self):
        n = self.lot(self.a, "N1", 0, 2)                      # expires today: still sellable today
        self.refused(self.lines((n, 2)), exc=Conflict, code="not_expired")
        undated = self.lot(self.a, "U1", None, 2)
        self.refused(self.lines((undated, 2)), exc=Conflict, code="not_expired")

    def test_a_quantity_other_than_the_balance(self):
        self.refused(self.lines((self.x1, 2)), exc=Conflict, code="balance_changed")     # less: not this screen's job
        self.refused(self.lines((self.x1, 4)), exc=Conflict, code="balance_changed")     # more than the balance

    def test_a_hidden_item_for_someone_who_may_not_see_it(self):
        hid = self.item("Hidden Expired", hidden=1)
        xh = self.lot(hid, "XH", -3, 1)
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.refused(self.lines((xh, 1)), exc=ValidationFailed, code="lot_invalid", ctx=blind)


class TestScreenWiring(unittest.TestCase):
    """The screen, its route, its help, its English, and the double-press key on the client."""

    def test_app_js(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertIn("[/^#\\/expired-zero$/, viewExpiredZero]", js)
        self.assertIn('"expired-zero": ["تصفير المنتهي جماعي", "inventory.expired_bulk_zero"]', js)
        self.assertIn("/^\\/api\\/stock\\/expired-bulk-zero$/", js)          # ONCE_PATHS: the same press = same key
        body = js[js.index("async function viewExpiredZero()"):js.index("async function viewReports()")]
        self.assertIn("confirmInline(go)", body)                             # a two-press confirmation
        self.assertIn("/api/stock/expired-bulk-zero/preview", body)
        # Codex on #819: a preview answered after the choice changed never arms the confirmation
        self.assertIn("if (asked !== gen || !$(\"#ezPv\")) return;", body)
        self.assertEqual(body.count("gen++"), 2)
        for t in ("تصفير المنتهي جماعي", PERMISSIONS[eb.PERMISSION], "اعرض المعاينة", "نفّذ التصفير",
                  "سبب التصفير (إجباري)"):
            self.assertIn(json.dumps(t, ensure_ascii=False) + ": ", en, t)

    def test_server_double_submit_without_a_key(self):
        from app.api.app import auto_once
        self.assertTrue(auto_once("/api/stock/expired-bulk-zero"))
        self.assertFalse(auto_once("/api/stock/expired-bulk-zero/preview"))


class TestHTTP(Shelf, APICase):
    def setUp(self):
        super().setUp()
        self.a = self.item("Alpha Expired")
        self.x1 = self.lot(self.a, "X1", -10, 3)
        self.http_login()

    def test_closed_then_opened_then_zeroed_once_with_the_same_key(self):
        url = "/api/stock/expired-bulk-zero"
        body = {"lines": self.lines((self.x1, 3)), "reason": REASON}
        got = self.c.get(url, headers=H).json()
        self.assertEqual((got["enabled"], [x["batch_id"] for x in got["lots"]]), (False, [self.x1]))
        r = self.c.post(url, json=body, headers={**H, "Idempotency-Key": "k-closed"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["error"]["code"], "expired_bulk_off")
        r = self.c.put("/api/settings/expired-bulk-zero", json={"enabled": True}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(self.c.get("/api/settings/expired-bulk-zero", headers=H).json()["enabled"])
        p = self.c.post(url + "/preview", json=body, headers=H)
        self.assertEqual(p.status_code, 200, p.text)
        self.assertEqual((p.json()["lots"], p.json()["units"], p.json()["value_cost"]), (1, 3, 750))
        first = self.c.post(url, json=body, headers={**H, "Idempotency-Key": "k-zero-1"})
        self.assertEqual(first.status_code, 200, first.text)
        moves = self.counts()[0]
        again = self.c.post(url, json=body, headers={**H, "Idempotency-Key": "k-zero-1"})     # a double press
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.headers.get("Idempotent-Replay"), "true")
        self.assertEqual(again.json(), first.json())
        self.assertEqual(self.counts()[0], moves)
        new_key = self.c.post(url, json=body, headers={**H, "Idempotency-Key": "k-zero-2"})   # a later new press
        self.assertEqual(new_key.status_code, 409)
        self.assertEqual(new_key.json()["error"]["code"], "lot_empty")
        self.assertEqual(self.counts()[0], moves)
        self.assertEqual(self.bal(self.x1), 0)

    def test_no_key_double_submit_posts_once(self):
        self.c.put("/api/settings/expired-bulk-zero", json={"enabled": True}, headers=H)
        body = {"lines": self.lines((self.x1, 3)), "reason": REASON}
        first = self.c.post("/api/stock/expired-bulk-zero", json=body, headers=H)
        self.assertEqual(first.status_code, 200, first.text)
        moves = self.counts()[0]
        second = self.c.post("/api/stock/expired-bulk-zero", json=body, headers=H)
        self.assertEqual(second.headers.get("Idempotent-Replay"), "true")
        self.assertEqual(self.counts()[0], moves)

    def test_refusals_come_back_in_arabic(self):
        self.c.put("/api/settings/expired-bulk-zero", json={"enabled": True}, headers=H)
        for body, code in (({"lines": self.lines((self.x1, 3)), "reason": ""}, "reason_required"),
                           ({"lines": [], "reason": REASON}, "nothing_selected"),
                           ({"lines": self.lines((self.x1, 1.5)), "reason": REASON}, "qty_invalid"),
                           ({"lines": self.lines((self.x1, 2)), "reason": REASON}, "balance_changed")):
            r = self.c.post("/api/stock/expired-bulk-zero/preview", json=body, headers=H)
            self.assertIn(r.status_code, (409, 422), r.text)
            self.assertEqual(r.json()["error"]["code"], code)
            self.assertRegex(r.json()["error"]["message"], "[؀-ۿ]")
        for url, method in (("/api/stock/expired-bulk-zero", "post"), ("/api/stock/expired-bulk-zero/preview", "post"),
                            ("/api/settings/expired-bulk-zero", "put")):
            r = getattr(self.c, method)(url, json=["x"], headers=H)
            self.assertIn(r.status_code, (400, 422), url)
            self.assertRegex(r.json()["error"]["message"], "[\u0600-\u06ff]")
        r = self.c.post("/api/stock/expired-bulk-zero", json={"lines": self.lines((self.x1, 3)), "reason": REASON,
                                                                "value_cost": 1}, headers=H)
        self.assertEqual(r.json()["error"]["code"], "value_changed")
        self.assertEqual(self.bal(self.x1), 3)

    def test_only_the_owner_opens_it_over_http(self):
        people.add_user(self.db, self.ctx, username="mgr1", full_name="mgr1", password=PW, role_code="manager")
        from starlette.testclient import TestClient
        c = TestClient(self.app)
        self.http_login("mgr1", PW, client=c)
        r = c.put("/api/settings/expired-bulk-zero", json={"enabled": True}, headers=H)
        self.assertEqual(r.status_code, 403)
        self.assertFalse(eb.enabled(self.db, self.ctx.org_id))


if __name__ == "__main__":
    unittest.main()

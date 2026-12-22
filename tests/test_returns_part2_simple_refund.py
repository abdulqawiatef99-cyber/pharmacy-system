"""Part 2 of simple returns (owner 04/12/2026, projects-hub #35 point 2 and 3): the money goes back the way the
sale was paid, with no list; the list appears only when the sale was paid more than one way, and only with the
ways that really have room; a wrong choice is never shown, not even disabled; and one confirmation screen shows
the items going back to stock and where the money goes before anything is saved. Synthetic data only."""
import unittest
from dataclasses import replace
from pathlib import Path

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import accounts, people
from app.core.errors import Conflict
from app.purchasing.service import Purchasing
from app.sales import attachments as att
from tests.helpers import OWNER_PW
from tests.test_attachments import PNG
from tests.test_cashier_v2 import V2

H = {"X-Requested-With": "pharm"}
JS = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")


class PlanCase(V2):
    def plan(self, sid):
        return self.s.get(self.ctx, sid)["refund_plan"]


class TestThePlanFollowsThePayment(PlanCase):
    """The screen is told how the money goes back, so it never has to guess and never shows a wrong choice."""

    def test_a_cash_sale_goes_back_in_cash_with_no_list(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 4000}])
        p = self.plan(d["id"])
        self.assertEqual((p["mode"], p["method"], p["options"]), ("single", "cash", []))
        self.assertEqual(p["label"], "نقدًا من الخزينة")

    def test_a_card_sale_goes_back_to_the_card(self):
        d = self.draft()
        self.done(d, [{"method": "card", "amount": 4000, "channel_id": self.visa}])
        p = self.plan(d["id"])
        self.assertEqual((p["mode"], p["method"], p["options"]), ("single", "card", []))
        self.assertIsNone(p["channel_id"])                    # a card machine is not a wallet channel

    def test_a_credit_sale_goes_back_to_the_account(self):
        cust = self.s.create_customer(self.ctx, name="عميل آجل", credit_limit=100000)
        sid = self.s.create(self.ctx, cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        f = self.s.safety_check(self.ctx, sid)
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions={i: "ok" for i in range(len(f))})
        p = self.plan(sid)
        self.assertEqual((p["mode"], p["method"]), ("single", "credit"))
        self.assertEqual(p["label"], "على حساب العميل")

    def test_a_walk_in_cash_sale_never_offers_an_account(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 4000}])
        p = self.plan(d["id"])
        self.assertNotIn("credit", [o["value"] for o in p["options"]] + [p["method"]])


class TestTheListOnlyWhenMixed(PlanCase):
    def test_a_mixed_sale_lists_the_ways_that_have_room_and_nothing_else(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 1000}, {"method": "card", "amount": 3000, "channel_id": self.visa}])
        p = self.plan(d["id"])
        self.assertEqual(p["mode"], "mixed")
        self.assertEqual([o["value"] for o in p["options"]], ["original", "cash", "card"])
        self.assertEqual(p["selected"], "original")
        self.assertEqual([o["label"] for o in p["options"]],
                         ["حسب وسائل الدفع الأصلية", "نقدًا من الخزينة", "على البطاقة"])
        self.assertFalse([o for o in p["options"] if o.get("disabled")], "a wrong choice is not shown at all")

    def test_a_way_already_paid_back_leaves_the_list(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 2000}, {"method": "card", "amount": 2000, "channel_id": self.visa}])
        line = d["lines"][0]["id"]
        self.s.return_items(self.ctx, d["id"], {line: 1}, refund_method="cash", reason="مرتجع تجربة")   # 20.00 back in cash
        p = self.plan(d["id"])
        self.assertEqual([o["value"] for o in p["options"]], ["original", "card"])   # no cash left to give back
        self.assertEqual(p["mode"], "mixed")

    def test_everything_paid_back_leaves_one_plain_sentence(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 4000}])
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع كامل")
        p = self.plan(d["id"])
        self.assertEqual((p["mode"], p["options"]), ("none", []))
        self.assertEqual(p["note"], "الفلوس اللي اتدفعت في الفاتورة دي رجعت خلاص")

    def test_an_unsettled_delivery_has_no_choice_yet(self):
        # owner 05/12/2026: a delivery waits only while its courier holds CASH - this one is paid in cash
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"address": "شارع تجربة", "phone": "0100",
                                                                          "fee": 1000}})
        f = self.s.safety_check(self.ctx, sid)
        self.s.complete(self.ctx, sid, payments=[{"method": "cash", "amount": 5000}],
                        safety_decisions={i: "ok" for i in range(len(f))})
        p = self.plan(sid)
        self.assertEqual((p["mode"], p["options"]), ("blocked", []))
        self.assertIn("مااتقفلتش", p["note"])
        self.assertIn("شاشة البيع ← التوصيلات المفتوحة ← وصل المبلغ إلى الخزينة", p["note"])


class TestSavingWithoutAChoice(PlanCase):
    """The screen sends no choice at all when the sale was paid one way; the server works it out."""

    def test_a_cash_sale_saves_as_cash(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 4000}])
        r = self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="auto", reason="مرتجع")
        self.assertEqual(r["refund"], 2000)
        self.assertEqual([(p["method"], p["amount"]) for p in r["refund_payments"]], [("cash", 2000)])

    def test_a_mixed_sale_saves_by_the_original_tenders(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 1000}, {"method": "card", "amount": 3000, "channel_id": self.visa}])
        r = self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 2}, refund_method="auto", reason="مرتجع")
        self.assertEqual(r["refund"], 4000)
        self.assertEqual(sum(p["amount"] for p in r["refund_payments"]), 4000)
        self.assertEqual({p["method"] for p in r["refund_payments"]}, {"cash", "card"})
        rows = self.db.all("SELECT refund_method, total FROM sale_returns WHERE sale_id=?", (d["id"],))
        self.assertEqual(sum(x["total"] for x in rows), 4000)

    def test_nothing_left_to_give_back_says_why_and_writes_nothing(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 4000}])
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع كامل")
        before = self.db.one("SELECT count(*) c FROM sale_returns WHERE sale_id=?", (d["id"],))["c"]
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="auto", reason="مرتجع")
        self.assertEqual(e.exception.code, "refund_no_method")
        self.assertEqual(self.db.one("SELECT count(*) c FROM sale_returns WHERE sale_id=?", (d["id"],))["c"], before)


class TestOneConfirmationScreen(PlanCase):
    """The screen asks the server what the return would do, shows it, and only then saves: nothing is written
    by the preview, and the save has to match the figures the person confirmed."""

    def setUp(self):
        super().setUp()
        st = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                     backup_dir=self.tmp / "backups")
        self.c = TestClient(create_app(self.db, st, Purchasing(self.db, st)))
        r = self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 4000}])
        self.sid, self.line = d["id"], d["lines"][0]["id"]

    def post(self, body, key):
        return self.c.post(f"/api/sales/{self.sid}/return", json=body,
                           headers={**H, "Idempotency-Key": key})

    def test_the_preview_shows_the_items_and_the_money_and_writes_nothing(self):
        stock = self.db.one("SELECT coalesce(sum(qty_delta),0) q FROM stock_movements WHERE ref_id=?",
                            (self.sid,))["q"]
        r = self.post({"preview": True, "lines": {self.line: 1}, "refund_method": "auto"}, "p-1")
        self.assertEqual(r.status_code, 200, r.text)
        q = r.json()
        self.assertEqual((q["refund"], q["lines"]), (2000, {self.line: 1}))
        self.assertEqual([(p["method"], p["amount"]) for p in q["payments"]], [("cash", 2000)])
        self.assertEqual(self.db.one("SELECT count(*) c FROM sale_returns WHERE sale_id=?", (self.sid,))["c"], 0)
        self.assertEqual(self.db.one("SELECT returned_total t FROM sales WHERE id=?", (self.sid,))["t"], 0)
        self.assertEqual(self.db.one("SELECT coalesce(sum(qty_delta),0) q FROM stock_movements WHERE ref_id=?",
                                     (self.sid,))["q"], stock)

    def test_the_save_has_to_match_what_the_screen_showed(self):
        q = self.post({"preview": True, "lines": {self.line: 1}, "refund_method": "auto"}, "p-2").json()
        r = self.post({"lines": {self.line: 1}, "refund_method": "auto", "reason": "العميل غيّر رأيه",
                       "expected_refund": q["refund"] - 1}, "s-2")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "refund_changed"), r.text)
        self.assertEqual(self.db.one("SELECT count(*) c FROM sale_returns WHERE sale_id=?", (self.sid,))["c"], 0)

    def test_the_save_records_exactly_the_confirmed_figures(self):
        q = self.post({"preview": True, "lines": {self.line: 1}, "refund_method": "auto"}, "p-3").json()
        r = self.post({"lines": {self.line: 1}, "refund_method": "auto", "reason": "العميل غيّر رأيه",
                       "expected_refund": q["refund"]}, "s-3")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["refund"], q["refund"])
        rows = self.db.all("SELECT refund_method, total FROM sale_returns WHERE sale_id=?", (self.sid,))
        self.assertEqual([(x["refund_method"], x["total"]) for x in rows], [("cash", 2000)])


class TestTheFourCasesTheReviewerFound(PlanCase):
    """Review of part 2, findings 1-4: the cases where the new screen could not finish a return, or said the
    wrong reason. Each one reproduced on v3 and fixed in v4."""

    def test_a_card_sale_saves_without_a_choice(self):
        """Finding 1: the plan handed the card machine to the service as if it were a wallet channel."""
        d = self.draft()
        self.done(d, [{"method": "card", "amount": 4000, "channel_id": self.visa}])
        p = self.plan(d["id"])
        self.assertEqual((p["mode"], p["method"], p["channel_id"]), ("single", "card", None))
        r = self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="auto", reason="مرتجع")
        self.assertEqual([(x["method"], x["amount"]) for x in r["refund_payments"]], [("card", 2000)])

    def test_a_mixed_sale_with_a_wallet_saves_without_posting_a_channel(self):
        """Finding 2: the screen posted the wallet while «حسب وسائل الدفع الأصلية» was chosen."""
        with self.db.transaction():          # a wallet refunds before its transfer is reviewed, as the owner allowed
            self.db.execute("INSERT INTO org_settings (org_id, key, value)"
                            " VALUES (?, 'refund_unreviewed_wallet', '1') ON CONFLICT DO NOTHING", (self.ctx.org_id,))
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 1000}, {"method": "transfer", "amount": 3000, "channel_id": self.insta}])
        r = self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="original",
                                channel_id=None, reason="مرتجع")
        self.assertEqual(sum(x["amount"] for x in r["refund_payments"]), 2000)
        self.assertTrue({x["method"] for x in r["refund_payments"]} <= {"cash", "transfer"})

    def test_two_wallets_keeps_the_wallet_the_cashier_picked(self):
        """Finding 4: the pick was overwritten by the plan's empty channel."""
        with self.db.transaction():
            self.db.execute("INSERT INTO payment_channels (id, org_id, name, kind, is_active)"
                            " VALUES ('ch-probe-2', ?, 'محفظة تانية', 'transfer', 1)", (self.ctx.org_id,))
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'refund_unreviewed_wallet', '1')"
                            " ON CONFLICT DO NOTHING", (self.ctx.org_id,))
        d = self.draft()
        self.done(d, [{"method": "transfer", "amount": 2000, "channel_id": self.insta},
                      {"method": "transfer", "amount": 2000, "channel_id": "ch-probe-2"}])
        p = self.plan(d["id"])
        # two wallets (Codex on #601): split over both by default, or the one wallet the cashier picks
        self.assertEqual((p["mode"], [o["value"] for o in p["options"]]), ("mixed", ["original", "transfer"]))
        r = self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="transfer",
                                channel_id="ch-probe-2", reason="مرتجع")
        self.assertEqual([(x["method"], x["channel_id"]) for x in r["refund_payments"]],
                         [("transfer", "ch-probe-2")])

    def test_a_fresh_transfer_says_it_is_not_confirmed(self):
        """Finding 3: an unconfirmed wallet said «رجعت خلاص» — nothing had gone back at all."""
        d = self.draft()
        self.done(d, [{"method": "transfer", "amount": 4000, "channel_id": self.insta}])
        p = self.plan(d["id"])
        self.assertEqual(p["mode"], "blocked")
        self.assertIn("ماتأكدش وصوله", p["note"])
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="auto", reason="مرتجع")
        self.assertIn("ماتأكدش وصوله", str(e.exception))

    def test_the_screen_posts_a_wallet_only_for_a_wallet_refund(self):
        """Findings 1 and 2 on the screen itself: the body it builds decides the channel from the method."""
        at = JS.index('const picked = $("#rMethod")')
        body = JS[at:at + 600]
        self.assertIn("const refund_method = picked;", body)            # one way paid: the server decides (Codex #599)
        self.assertIn('wayIsWallet ? ($("#rWallet")?.value || null) : null', body)
        self.assertNotIn("s.refund_plan?.method || \"auto\"", body)


class TestTheReviewerLowItems(PlanCase):
    def test_the_preview_leaves_no_idempotency_row(self):
        """Low 1: a preview is not a money action, so it is neither replayed nor recorded."""
        import json as _json
        from dataclasses import replace as _replace
        from starlette.testclient import TestClient
        from app import config
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        from tests.helpers import OWNER_PW
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 4000}])
        st = _replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                      backup_dir=self.tmp / "backups")
        c = TestClient(create_app(self.db, st, Purchasing(self.db, st)))
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW},
               headers={"X-Requested-With": "pharm"})
        before = self.db.one("SELECT count(*) c FROM idempotency_keys")["c"]
        r = c.post(f"/api/sales/{d['id']}/return",
                   json={"preview": True, "lines": {d["lines"][0]["id"]: 1}, "refund_method": "auto"},
                   headers={"X-Requested-With": "pharm", "Idempotency-Key": "preview-1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.db.one("SELECT count(*) c FROM idempotency_keys")["c"], before)

    def test_the_kept_change_is_confirmed_on_the_same_screen(self):
        """Low 2: the change handed back in cash is money too, and it is guarded like the refund."""
        cust = self.s.create_customer(self.ctx, name="عميل باقي", credit_limit=100000)
        sid = self.s.create(self.ctx, cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        f = self.s.safety_check(self.ctx, sid)
        self.s.complete(self.ctx, sid, paid_cash=d["total"], change_to_credit=1000,
                        safety_decisions={i: "ok" for i in range(len(f))})
        q = self.s.return_quote(self.ctx, sid, {d["lines"][0]["id"]: 2}, refund_method="auto")
        self.assertEqual(q["change_back"], 1000)
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, sid, {d["lines"][0]["id"]: 2}, refund_method="auto",
                                reason="مرتجع كامل", expected_change_back=0)
        self.assertEqual(e.exception.code, "refund_changed")


class TestTheScreenItself(unittest.TestCase):
    """The row renders the server's plan: no list for a one-way sale, no disabled option at all, and the one
    confirmation screen before anything is saved."""

    def test_the_row_renders_the_plan_and_shows_no_disabled_option(self):
        start = JS.index("function refundRow(s, wallets)")
        body = JS[start:start + 2000]
        self.assertIn("s.refund_plan", body)
        self.assertNotIn("disabled", body)
        self.assertIn('plan.mode === "single"', body)
        self.assertIn('id="rWhy"', body)                     # a plain sentence, no choice

    def test_saving_sends_no_choice_when_there_is_no_list(self):
        at = JS.index('await api(`/api/sales/${id}/return`')
        self.assertIn('$("#rMethod")?.value || "auto"', JS[at - 500:at + 400])
        self.assertIn("confirmReturnScreen(s, lines, q)", JS[at - 200:at + 900])
        self.assertIn("expected_refund: q.refund", JS[at:at + 700])

    def test_a_one_way_wallet_sale_keeps_its_wallet_visible(self):
        """Finding 4 on the screen: with no list to change, the wallet select is not hidden on load."""
        at = JS.index("const showWallet = () =>")
        self.assertIn('$("#rMethod") ? $("#rMethod").value !== "transfer" : false', JS[at:at + 400])

    def test_the_confirmation_screen_names_the_stock_and_the_money(self):
        start = JS.index("function confirmReturnScreen(s, lines, q)")
        body = JS[start:start + 1400]
        for text in ("الأصناف اللي راجعة المخزون", "الفلوس رايحة فين", "تأكيد وحفظ"):
            self.assertIn(text, body)


class TestCodexOn599(PlanCase):
    """Codex on #599: a gift line still goes back to stock after the money ran out; and a one-way wallet sale whose
    wallet the server already picked saves with no list and no channel posted from the screen."""

    def setUp(self):
        super().setUp()
        from app.catalog import service as cat
        from app.inventory import service as inv
        self.gift = cat.create_item(self.db, self.ctx, {"name_en": "Gift Sample", "public_price": 500})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.gift, qty_delta=5, movement_type="opening")

    def test_a_gift_line_still_goes_back_after_the_money_ran_out(self):
        from app.inventory import service as inv
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        d = self.s.add_line(self.ctx, sid, self.gift, units=1, discount_bp=10000)
        paid = next(l for l in d["lines"] if l["discount_bp"] != 10000)
        gift = next(l for l in d["lines"] if l["discount_bp"] == 10000)
        self.done(d, [{"method": "cash", "amount": d["total"]}])
        self.s.return_items(self.ctx, sid, {paid["id"]: 2}, refund_method="auto", reason="مرتجع المدفوع")
        p = self.plan(sid)
        self.assertEqual((p["mode"], p["method"]), ("single", "cash"))
        self.assertIn("الأصناف بس ترجع المخزون", p["note"])
        before = inv.stock_for_item(self.db, self.ctx, self.gift)["total_qty"]
        r = self.s.return_items(self.ctx, sid, {gift["id"]: 1}, refund_method="auto", reason="الهدية رجعت")
        self.assertEqual(r["refund"], 0)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.gift)["total_qty"], before + 1)
        self.assertEqual(self.plan(sid)["mode"], "none")          # nothing left at all: the plain sentence again
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_one_wallet_left_saves_with_auto_and_no_channel_from_the_screen(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO payment_channels (id, org_id, name, kind, is_active)"
                            " VALUES ('ch-probe-3', ?, 'محفظة تانية', 'transfer', 1)", (self.ctx.org_id,))
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'refund_unreviewed_wallet', '1')"
                            " ON CONFLICT DO NOTHING", (self.ctx.org_id,))
        d = self.draft()
        self.done(d, [{"method": "transfer", "amount": 2000, "channel_id": self.insta},
                      {"method": "transfer", "amount": 2000, "channel_id": "ch-probe-3"}])
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="transfer",
                            channel_id=self.insta, reason="مرتجع أول")
        p = self.plan(d["id"])
        self.assertEqual((p["mode"], p["method"], p["channel_id"]), ("single", "transfer", "ch-probe-3"))
        r = self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="auto",
                                channel_id=None, reason="مرتجع تاني", _preview=True)
        self.assertEqual([(x["method"], x["channel_id"]) for x in r["refund_payments"]], [("transfer", "ch-probe-3")])

    def test_one_unit_worth_both_wallets_splits_over_both(self):
        """Codex on #601: 40.00 paid 20 + 20 from two wallets; one unit worth 40 goes back over both."""
        with self.db.transaction():
            self.db.execute("INSERT INTO payment_channels (id, org_id, name, kind, is_active)"
                            " VALUES ('ch-probe-4', ?, 'محفظة رابعة', 'transfer', 1)", (self.ctx.org_id,))
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'refund_unreviewed_wallet', '1')"
                            " ON CONFLICT DO NOTHING", (self.ctx.org_id,))
        d = self.draft(units=1)
        self.done(d, [{"method": "transfer", "amount": d["total"] // 2, "channel_id": self.insta},
                      {"method": "transfer", "amount": d["total"] - d["total"] // 2, "channel_id": "ch-probe-4"}])
        r = self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="auto", reason="مرتجع")
        self.assertEqual(r["refund"], d["total"])
        self.assertEqual({x["channel_id"] for x in r["refund_payments"]}, {self.insta, "ch-probe-4"})

    def test_a_free_invoice_still_takes_its_items_back(self):
        from app.inventory import service as inv
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.gift, units=1, discount_bp=10000)
        f = self.s.safety_check(self.ctx, sid)
        self.s.complete(self.ctx, sid, payments=[], safety_decisions={i: "ok" for i in range(len(f))})
        p = self.plan(sid)
        self.assertEqual(p["mode"], "single")
        self.assertIn("الأصناف بس ترجع المخزون", p["note"])
        before = inv.stock_for_item(self.db, self.ctx, self.gift)["total_qty"]
        r = self.s.return_items(self.ctx, sid, {d["lines"][0]["id"]: 1}, refund_method="auto", reason="هدية رجعت")
        self.assertEqual(r["refund"], 0)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.gift)["total_qty"], before + 1)
        self.assertEqual(self.plan(sid)["mode"], "none")

    def test_the_save_refuses_when_the_money_moved_to_another_way(self):
        """Codex on #601: two units, 20 cash + 20 card; the preview of one unit shows 20 on the card; another
        return of one unit lands in between; the first save must not pay 20 cash instead of the card."""
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 2000}, {"method": "card", "amount": 2000, "channel_id": self.visa}])
        line = d["lines"][0]["id"]
        q = self.s.return_quote(self.ctx, d["id"], {line: 1}, refund_method="auto")
        self.s.return_items(self.ctx, d["id"], {line: 1}, refund_method="auto", reason="مرتجع من جهاز تاني")
        before = self.db.one("SELECT count(*) c FROM sale_returns WHERE sale_id=?", (d["id"],))["c"]
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, d["id"], {line: 1}, refund_method="auto", reason="مرتجع",
                                expected_refund=q["refund"], expected_change_back=q["change_back"],
                                expected_payments=q["payments"])
        self.assertEqual(e.exception.code, "refund_changed")
        self.assertEqual(self.db.one("SELECT count(*) c FROM sale_returns WHERE sale_id=?", (d["id"],))["c"], before)

    def test_the_save_goes_through_when_nothing_moved(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 2000}, {"method": "card", "amount": 2000, "channel_id": self.visa}])
        line = d["lines"][0]["id"]
        q = self.s.return_quote(self.ctx, d["id"], {line: 1}, refund_method="auto")
        r = self.s.return_items(self.ctx, d["id"], {line: 1}, refund_method="auto", reason="مرتجع",
                                expected_refund=q["refund"], expected_change_back=q["change_back"],
                                expected_payments=q["payments"])
        self.assertEqual(r["refund"], q["refund"])

    def test_a_gift_goes_back_after_an_allowed_unreviewed_wallet_refund(self):
        """Codex on #601: the owner allows refunds before the transfer is reviewed; the paid item went back to
        the wallet; the gift line still goes back to stock at zero (no money from an unconfirmed transfer)."""
        from app.inventory import service as inv
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'refund_unreviewed_wallet', '1')"
                            " ON CONFLICT DO NOTHING", (self.ctx.org_id,))
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        d = self.s.add_line(self.ctx, sid, self.gift, units=1, discount_bp=10000)
        paid = next(l for l in d["lines"] if l["discount_bp"] != 10000)
        gift = next(l for l in d["lines"] if l["discount_bp"] == 10000)
        self.done(d, [{"method": "transfer", "amount": d["total"], "channel_id": self.insta}])
        self.s.return_items(self.ctx, sid, {paid["id"]: 2}, refund_method="auto", reason="مرتجع المدفوع")
        p = self.plan(sid)
        self.assertEqual(p["mode"], "single")
        self.assertIn("الأصناف بس ترجع المخزون", p["note"])
        before = inv.stock_for_item(self.db, self.ctx, self.gift)["total_qty"]
        r = self.s.return_items(self.ctx, sid, {gift["id"]: 1}, refund_method="auto", reason="الهدية رجعت")
        self.assertEqual(r["refund"], 0)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.gift)["total_qty"], before + 1)

    def rule(self, key, value):
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, ?, ?)"
                            " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value", (self.ctx.org_id, key, value))

    def test_a_transfer_marked_as_never_come_says_so_where_the_unreviewed_may_go_back(self):
        """Review of 923: it said the goods go back for nothing, offered the button, and the return was refused."""
        self.rule("refund_unreviewed_wallet", "1")
        d = self.draft()
        self.done(d, [{"method": "transfer", "amount": 4000, "channel_id": self.insta}])
        self.assertEqual(self.plan(d["id"])["mode"], "single")          # nobody looked at it: it may go back
        att.attach(self.db, self.tmp / "up", self.ctx, d["id"], PNG)
        aid = att.listing(self.db, self.ctx, d["id"])[0]["id"]
        att.review(self.db, self.ctx, aid, False, "الفلوس موصلتش")
        p = self.plan(d["id"])
        self.assertEqual(p["mode"], "blocked")
        self.assertIn("ماتأكدش وصوله", p["note"])

    def test_the_account_is_offered_whenever_its_limit_is_off(self):
        """Review of 923: the server takes any part on the account then, and the screen offered it only for the credit part."""
        cust = self.s.create_customer(self.ctx, name="عميل الحساب", credit_limit=100000)
        for paid in ({"paid_cash": 2000, "on_credit": 2000},
                     {"payments": [{"method": "cash", "amount": 1000}, {"method": "card", "amount": 3000, "channel_id": self.visa}]}):
            with self.subTest(paid=paid):
                self.rule("refund_cap_mixed_credit", "0")
                sid = self.s.create(self.ctx, cust)
                d = self.s.add_line(self.ctx, sid, self.pan, units=2)
                f = self.s.safety_check(self.ctx, sid)
                self.s.complete(self.ctx, sid, safety_decisions={i: "ok" for i in range(len(f))}, **paid)
                line = d["lines"][0]["id"]
                r = self.s.return_items(self.ctx, sid, {line: 1}, refund_method="credit", reason="مرتجع")
                self.assertEqual([(x["method"], x["amount"]) for x in r["refund_payments"]], [("credit", 2000)])
                offered = [o["value"] for o in self.plan(sid)["options"]]
                self.assertEqual(offered.count("credit"), 1, offered)
                self.rule("refund_cap_mixed_credit", "1")
                self.assertNotIn("credit", [o["value"] for o in self.plan(sid)["options"]])

    def test_a_transfer_that_never_came_puts_nothing_on_the_account(self):
        """Independent review of 923: 20.00 in cash and 20.00 by a transfer that never arrived. With the account's limit off
        the screen offered the account, and the whole 40.00 went on it."""
        def owed(cust):
            return self.db.one("SELECT coalesce(sum(amount), 0) b FROM customer_ledger WHERE customer_id=?", (cust,))["b"]
        for n, (unreviewed, came, arrived) in enumerate((("0", None, False), ("0", False, False), ("1", False, False),
                                                         ("1", None, True), ("0", True, True))):
            with self.subTest(unreviewed=unreviewed, came=came):
                self.rule("refund_unreviewed_wallet", unreviewed)
                self.rule("refund_cap_mixed_credit", "0")
                cust = self.s.create_customer(self.ctx, name=f"عميل التحويل {n}", credit_limit=100000)
                sid = self.s.create(self.ctx, cust)
                line = self.s.add_line(self.ctx, sid, self.pan, units=2)["lines"][0]["id"]
                f = self.s.safety_check(self.ctx, sid)
                self.s.complete(self.ctx, sid, safety_decisions={i: "ok" for i in range(len(f))}, payments=[
                    {"method": "cash", "amount": 2000}, {"method": "transfer", "amount": 2000, "channel_id": self.insta}])
                if came is not None:
                    att.attach(self.db, self.tmp / "up", self.ctx, sid, PNG)
                    att.review(self.db, self.ctx, att.listing(self.db, self.ctx, sid)[0]["id"], came, "" if came else "الفلوس موصلتش")
                self.assertEqual("credit" in [o["value"] for o in self.plan(sid)["options"]], arrived)
                self.s.return_items(self.ctx, sid, {line: 1}, refund_method="credit", reason="مرتجع")     # what came in cash
                self.assertEqual(owed(cust), -2000)
                if arrived:
                    self.s.return_items(self.ctx, sid, {line: 1}, refund_method="credit", reason="مرتجع")
                    self.assertEqual(owed(cust), -4000)
                    continue
                with self.assertRaises(Conflict) as e:
                    self.s.return_items(self.ctx, sid, {line: 1}, refund_method="credit", reason="مرتجع")
                self.assertEqual((e.exception.code, e.exception.details["max_refund"]), ("refund_exceeds_method", 0))
                self.assertEqual(owed(cust), -2000)

    def test_all_the_ways_together_never_give_more_than_came_and_is_owed(self):
        """Independent review of d4b7d990: 20.00 cash, 40.00 by a transfer that never arrived, 20.00 on his account, the
        account's limit off. 40.00 went on his account, and the drawer then gave 20.00 more: each way asked its own limit
        alone. The same after a wallet was paid back and its transfer was marked as never come."""
        looked = lambda sid, came: (att.attach(self.db, self.tmp / "up", self.ctx, sid, PNG),                 # noqa: E731
                                    att.review(self.db, self.ctx, att.listing(self.db, self.ctx, sid)[0]["id"], came, "" if came else "الفلوس موصلتش"))
        wallet = lambda amount: {"method": "transfer", "amount": amount, "channel_id": self.insta}            # noqa: E731
        cash, card = {"method": "cash", "amount": 2000}, {"method": "card", "amount": 2000, "channel_id": self.visa}
        people.set_pin(self.db, self.ctx, self.ctx.user_id, "482613")                  # card money from the drawer asks for a PIN first
        boss = accounts.with_approval(self.db, self.ctx, self.ctx.user_id, "482613", allow_self=True)
        # the switches, the payments, what went on the account, marked before the first return or after it, the first return
        cases = ((("0", "0"), [cash, wallet(4000)], 2000, "before", (2, "credit")),
                 (("0", "0"), [cash, wallet(2000)], 0, "before", (1, "credit")),
                 (("0", "0"), [card, wallet(2000)], 0, "before", (1, "credit")),
                 (("0", "0"), [cash, wallet(2000)], 0, "before", (1, "cash")),
                 (("1", "1"), [wallet(6000)], 2000, "after", (3, "transfer")),
                 (("1", "0"), [wallet(6000)], 2000, "after", (3, "transfer")))
        for n, ((unreviewed, cap), payments, owed, when, (units, first)) in enumerate(cases):
            with self.subTest(unreviewed=unreviewed, cap=cap, payments=payments, first=first):
                self.rule("refund_unreviewed_wallet", unreviewed)
                self.rule("refund_cap_mixed_credit", cap)
                sid = self.s.create(self.ctx, self.s.create_customer(self.ctx, name=f"عميل الطرق {n}", credit_limit=100000))
                total = sum(p["amount"] for p in payments) + owed
                line = self.s.add_line(self.ctx, sid, self.pan, units=total // 2000)["lines"][0]["id"]
                f = self.s.safety_check(self.ctx, sid)
                self.s.complete(self.ctx, sid, safety_decisions={i: "ok" for i in range(len(f))},
                                payments=payments + ([{"method": "credit", "amount": owed}] if owed else []))
                if when == "before":
                    looked(sid, False)
                self.s.return_items(self.ctx, sid, {line: units}, refund_method=first, reason="مرتجع",
                                    **({"channel_id": self.insta} if first == "transfer" else {}))
                if when == "after":
                    looked(sid, False)
                gone = lambda: self.db.one("SELECT sum(total) t FROM sale_returns WHERE sale_id=?", (sid,))["t"]     # noqa: E731
                before = gone()
                offered = [o["value"] for o in self.plan(sid)["options"]]
                self.assertFalse(set(offered) - {"original"}, offered)
                for way in ("cash", "card", "credit", "original", "auto"):
                    with self.assertRaises(Conflict, msg=way):
                        self.s.return_items(boss, sid, {line: 1}, refund_method=way, reason="مرتجع")
                self.assertEqual(gone(), before)

    def test_when_it_all_came_every_way_still_gives_all_of_it_back(self):
        for unreviewed, came in (("0", True), ("1", None), ("1", True)):
            with self.subTest(unreviewed=unreviewed, came=came):
                self.rule("refund_unreviewed_wallet", unreviewed)
                self.rule("refund_cap_mixed_credit", "0")
                sid = self.s.create(self.ctx, self.s.create_customer(self.ctx, name=f"عميل وصل {unreviewed}{came}", credit_limit=100000))
                line = self.s.add_line(self.ctx, sid, self.pan, units=4)["lines"][0]["id"]
                f = self.s.safety_check(self.ctx, sid)
                self.s.complete(self.ctx, sid, safety_decisions={i: "ok" for i in range(len(f))}, payments=[
                    {"method": "cash", "amount": 2000}, {"method": "transfer", "amount": 4000, "channel_id": self.insta}, {"method": "credit", "amount": 2000}])
                if came:
                    att.attach(self.db, self.tmp / "up", self.ctx, sid, PNG)
                    att.review(self.db, self.ctx, att.listing(self.db, self.ctx, sid)[0]["id"], True, "")
                for way in ("credit", "credit", "cash", "original"):
                    self.s.return_items(self.ctx, sid, {line: 1}, refund_method=way, reason="مرتجع")
                self.assertEqual(self.db.one("SELECT sum(total) t FROM sale_returns WHERE sale_id=?", (sid,))["t"], 8000)

    def test_without_the_setting_an_unconfirmed_wallet_still_blocks(self):
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.gift, units=1, discount_bp=5000)
        self.done(d, [{"method": "transfer", "amount": d["total"], "channel_id": self.insta}])
        self.assertEqual(self.plan(sid)["mode"], "blocked")


class TestTheSaveBodyIsStable(unittest.TestCase):
    def test_the_save_sends_only_way_wallet_and_amount(self):
        """Codex P1 on #601: the preview's parts carry fresh return ids; sending them made every retry a new body,
        so a lost answer got a new Idempotency-Key and could pay twice. Only method, wallet and amount go."""
        self.assertIn("expected_payments: moneyParts4Save(q.payments)", JS)
        at = JS.index("function moneyParts4Save(parts)")
        self.assertIn("({ method: p.method, channel_id: p.channel_id || null, amount: p.amount })", JS[at:at + 300])

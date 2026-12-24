"""A safety warning is passed by a written reason and by whoever has the right to go on, and the program says which of the
two is missing (the testers' day at the counter, 23/12/2026).

Before: a pharmacist signed in with his PIN (it carries nine of his rights, and not this one), or an assistant, wrote his
reason and was asked for the reason again, with the box emptied, without end; the only way on was two invoices, and then
nobody was warned. A reason of four letters went round the same circle for whoever does have the right. Now a complete
answer that only lacks the right is refused like every other right: his own password, or the PIN of whoever holds it.
Fictional ingredients and synthetic data only."""
import json
from datetime import timedelta
from decimal import Decimal

from starlette.testclient import TestClient

from app.catalog import service as cat
from app.core import approvals, people
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase, H
from tests.test_cashier_acceptance import T
from tests.clockpin import pinned_day

load_tests = pinned_day(T)

PW, WHY = "Staff-Pass-2026", "وصفة طبيب بالصنفين"


class Warned(APICase):
    """An open invoice with the same active ingredient twice: high, so it asks for a reason and for `safety.override`."""

    def setUp(self):
        super().setUp()
        approvals.clear()
        self.s = Sales(self.db)
        for uid, pin in ((self.ctx.user_id, "9753"),):
            people.set_pin(self.db, self.ctx, uid, pin)
        add = lambda u, n, role, pin: people.add_user(self.db, self.ctx, username=u, full_name=n, password=PW, role_code=role, pin=pin)
        self.mgr, self.pharmacist, self.asst = (add("mgr", "مدير", "manager", "2468"), add("mona", "منى", "pharmacist", "7319"),
                                                add("asst", "كريم", "assistant", "8642"))
        self.goods = []
        for name in ("Testium 500mg 20 tab", "Testium Extra 20 tab"):
            i = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 3000}, force=True)
            self.s.safety.set_item_ingredients(self.ctx, i, [("Testium", "500mg")])
            self.s.safety.verify_item_ingredients(self.ctx, i)
            with self.db.transaction():
                b = inv.get_or_create_batch(self.db, self.ctx, i, "B1", (T + timedelta(days=500)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=50, batch_id=b, movement_type="purchase", unit_cost=Decimal("5"))
            self.goods.append(i)
        CashDrawer(self.db).open(self.ctx, 0)
        self.n = 0

    def signed_in(self, user, pin=None):
        c = TestClient(self.app)
        if pin:
            r = c.post("/api/auth/pin", json={"user_id": user, "pin": pin}, headers=H)
            self.assertEqual(r.status_code, 200, r.text)
        else:
            self.http_login(user, PW, client=c)
        return c

    def invoice(self, c, items=None):
        sid = c.post("/api/sales", json={}, headers=H).json()["id"]
        for i in items or self.goods:
            sale = c.post(f"/api/sales/{sid}/lines", json={"item_id": i, "units": 1}, headers=H).json()
        found = c.post(f"/api/sales/{sid}/check", json={}, headers=H).json()["findings"]
        ask = [n for n, f in enumerate(found) if f["requires"] in ("override", "block")]
        return sid, sale, ask

    def finish(self, c, sid, sale, reasons, *, key=None, token=None):
        self.n += 1
        self.key = key or f"k{self.n}"
        return c.post(f"/api/sales/{sid}/complete", headers={**H, "Idempotency-Key": self.key, **({"X-Approval": token} if token else {})},
                      json={"payments": [{"method": "cash", "amount": sale["total"]}], "version": sale["version"],
                            "request_id": f"r-{sid}", "safety_decisions": reasons})

    def approve(self, c, refusal, who, pin):
        d = refusal.json()["error"]["details"]
        return c.post("/api/approvals/check", headers={**H, "X-Approver": who, "X-Approver-Pin": pin},
                      json={"permission": d["permission"], "method": "POST", "path": d["summary"]["target"], "challenge": d["challenge"]})

    def events(self, sid):
        return [(r["decision"], r["reason"]) for r in self.db.all(
            "SELECT decision, reason FROM safety_events WHERE context_id=? AND finding_code='duplicate_ingredient' ORDER BY rowid", (sid,))
                if r["decision"] != "shown"]


class TestTheWayOut(Warned):
    def test_an_assistant_is_asked_for_an_approval_and_not_for_the_reason_again(self):
        c = self.signed_in("asst")
        sid, sale, ask = self.invoice(c)
        r = self.finish(c, sid, sale, {str(ask[0]): WHY})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "approval_required"), r.text)
        self.assertEqual(r.json()["error"]["details"]["permission"], "safety.override")
        self.assertIn("Testium", json.dumps(r.json()["error"]["details"]["findings"]))        # what is passed over, for the box
        self.assertEqual(self.events(sid)[-1][0], "override_denied")                          # the try is still written
        token = self.approve(c, r, self.mgr, "2468").json()["token"]
        done = self.finish(c, sid, sale, {str(ask[0]): WHY}, key=self.key, token=token)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.events(sid)[-1], ("overridden", f"{WHY} (بموافقة مدير)"))     # and the log says who let it pass
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='sale.complete' AND entity_id=?", (sid,))
        self.assertEqual(json.loads(row["after_json"])["approved_by"], self.mgr)

    def test_a_pharmacist_with_his_pin_is_told_to_use_his_password_and_it_passes(self):
        c = self.signed_in(self.pharmacist, "7319")
        sid, sale, ask = self.invoice(c)
        r = self.finish(c, sid, sale, {str(ask[0]): WHY})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "pin_session_limited"), r.text)
        self.assertIn("كلمة المرور", r.json()["error"]["message"])
        self.assertTrue(r.json()["error"]["details"]["challenge"])                            # an approval is the second way
        self.assertEqual(self.finish(self.signed_in("mona"), sid, sale, {str(ask[0]): WHY}).status_code, 200)
        self.assertEqual(self.events(sid)[-1], ("overridden", WHY))

    def test_a_short_reason_is_told_how_long_it_has_to_be(self):
        for c in (self.signed_in("mona"), self.signed_in("asst")):         # the length first: a PIN for it would be for nothing
            sid, sale, ask = self.invoice(c)
            r = self.finish(c, sid, sale, {str(ask[0]): "تمام"})
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "safety_unresolved"), r.text)
            self.assertIn("5 حروف", r.json()["error"]["message"])

    def test_no_reason_at_all_asks_for_one_as_before(self):
        c = self.signed_in("asst")
        sid, sale, _ = self.invoice(c)
        r = self.finish(c, sid, sale, {})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "safety_unresolved"), r.text)
        self.assertTrue(r.json()["error"]["details"]["findings"])
        self.assertNotIn("challenge", r.json()["error"]["details"])
        self.assertEqual(self.db.one("SELECT status FROM sales WHERE id=?", (sid,))["status"], "draft")

    def test_a_critical_warning_takes_the_owner_and_ten_letters(self):
        src = self.s.safety.add_source(self.ctx, name="FICTIONAL TEST SOURCE", version="0", license="test only")
        rule = self.s.safety.create_rule(self.ctx, rule_type="max_qty", severity="critical", title="حد", explanation="تجربة",
                                         params={"item_id": self.goods[0], "max_base_units": 1}, source_id=src)
        self.s.safety.approve_rule(self.ctx, rule, self_approval_reason="مراجعة تجريبية بمرجع وهمي")
        c = self.signed_in("mona")
        sid, sale, ask = self.invoice(c, [self.goods[0], self.goods[0]])
        self.assertIn("10 حروف", self.finish(c, sid, sale, {str(ask[0]): "روشتة"}).json()["error"]["message"])
        why = "وصفة استشاري بالكمية دي"
        r = self.finish(c, sid, sale, {str(ask[0]): why})
        self.assertEqual(r.json()["error"]["details"]["permission"], "safety.override_critical", r.text)
        box = c.get("/api/approvers?permission=safety.override_critical", headers=H).json()
        self.assertEqual(([a["id"] for a in box["approvers"]], box["owner_only"]), ([self.ctx.user_id], True))
        self.assertNotIn("token", self.approve(c, r, self.mgr, "2468").json())                # a manager's PIN does not open it
        token = self.approve(c, r, self.ctx.user_id, "9753").json()["token"]
        self.assertEqual(self.finish(c, sid, sale, {str(ask[0]): why}, key=self.key, token=token).status_code, 200)

    def test_an_approval_for_something_else_does_not_pass_the_warning(self):
        people.set_discount(self.db, self.ctx, self.asst, 0)
        c = self.signed_in("asst")
        cust = self.s.create_customer(self.ctx, name="عميل آجل", credit_limit=100000)
        sid, sale, ask = self.invoice(c)
        sale = c.patch(f"/api/sales/{sid}", json={"customer_id": cust}, headers=H).json()
        body = {"payments": [{"method": "credit", "amount": sale["total"]}], "version": sale["version"], "request_id": "r",
                "safety_decisions": {str(ask[0]): WHY}}
        path, key = f"/api/sales/{sid}/complete", {"Idempotency-Key": "both"}
        r = c.post(path, json=body, headers={**H, **key})
        self.assertEqual(r.json()["error"]["details"]["permission"], "sales.credit", r.text)
        first = self.approve(c, r, self.mgr, "2468").json()["token"]
        r = c.post(path, json=body, headers={**H, **key, "X-Approval": first})
        self.assertEqual((r.status_code, r.json()["error"]["details"]["permission"]), (403, "safety.override"), r.text)
        self.assertEqual(self.db.one("SELECT status FROM sales WHERE id=?", (sid,))["status"], "draft")

    def test_what_the_law_forbids_has_no_way_out(self):
        from unittest import mock

        from app.safety.engine import Finding
        c = self.signed_in("asst")
        sid, sale, ask = self.invoice(c)
        banned = Finding("reg_quantity", "critical", "الحد علبة واحدة", [self.goods[0]], requires="forbid")
        real = Sales.safety_check
        with mock.patch.object(Sales, "safety_check", lambda s, *a: [*real(s, *a), banned]):
            r = self.finish(c, sid, sale, {str(ask[0]): WHY, str(ask[0] + 1): WHY, "9": WHY})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "safety_unresolved"), r.text)
        self.assertNotIn("challenge", r.json()["error"]["details"])


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, uid, pin, manager, mpin, why] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1366, height: 768 } });
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, n]) => fetch('/api/auth/pin', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ user_id: u, pin: n }) }), [uid, pin]);
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posDone');
  await p.keyboard.press('F9');
  await p.waitForSelector('#posSafety [data-dec]');
  await p.keyboard.type('طيب');                                          // three letters: the box says how many, and keeps them
  await p.locator('#posConfirm').click();
  await p.waitForFunction(() => /5 حروف/.test(document.querySelector('#toast')?.textContent || ''));
  const kept = await p.locator('#posSafety [data-dec]').inputValue();
  await p.locator('#posSafety [data-dec]').fill(why);
  await p.locator('#posConfirm').click();
  await p.waitForSelector('#pinLimitedDlg[open]');                       // his own right: his password, or an approval
  const said = await p.locator('#pinLimitedDlg').innerText();
  await p.locator('#pinLimitedDlg button[value=approve]').click();
  await p.waitForSelector('#approveDlg[open]');
  await p.locator('#approveDlg [name=who]').selectOption(manager);
  await p.locator('#approveDlg [name=pin]').fill(mpin);
  await p.locator('#approveDlg button[value=ok]').click();
  await p.waitForSelector('#saleDone', { timeout: 15000 });
  console.log(JSON.stringify({ kept, said }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheScreen(Warned):
    def test_the_reason_is_written_once_and_the_sale_ends(self):
        c = self.signed_in(self.pharmacist, "7319")
        sid, _, _ = self.invoice(c)
        out = run_node(self, SCRIPT, self.pharmacist, "7319", self.mgr, "2468", WHY)
        self.assertEqual(out["kept"], "طيب")
        self.assertIn("كلمة المرور", out["said"])
        self.assertEqual(self.db.one("SELECT status FROM sales WHERE id=?", (sid,))["status"], "completed")
        self.assertEqual(self.events(sid)[-1], ("overridden", f"{WHY} (بموافقة مدير)"))

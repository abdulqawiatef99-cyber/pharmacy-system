"""Plan item 14 (full review 15/12/2026, purchasing N3, P1): the first purchase of an item asked nothing about a 90%
discount or a 99-box bonus on 1 box, and approval spread the cost over every box. 1 box at 30.00 with 99 free
posted 0.30 a box instead of 30.00, and that cost then drove the average cost, the profit and the purchases plan.
With an earlier purchase the last-cost check catches the same lines, so only first purchases were open: every new
item, and every item whose cost came from the E-Stock archive.

`app/purchasing/sanity.py`, behind one switch in the purchase entry settings (`first_purchase_checks`), OFF by
default, that only the owner turns on or off (new purchase behaviour enters closed until the owner has tried it):
  1. the price check compares the price a box ARRIVES at, the line amount over paid + free boxes, with the public
     price (before: the amount over the paid boxes, so a bonus never moved it);
  2. free boxes above the paid boxes x `bonus_ratio` (default 1: more free than paid) are `unusual_bonus`: they pass
     only with a written reason, and the owner and the managers get a notice, like every other unusual_* check;
  3. a gap equal to the limit counts as unusual (90% against the default 90 passed before).
Off is the program's behaviour before this change, exactly. Synthetic data only; money in whole piasters."""
import json
import re
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from starlette.testclient import TestClient

from app.catalog import service as catalog
from app.core import notify, people
from app.core.errors import Forbidden, ValidationFailed
from app.purchasing import entry_settings, validation
from app.purchasing.service import Purchasing
from app.sales.service import local_today
from tests.test_api import APICase, H

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = "/api/settings/purchase-entry"
EXPIRY = (local_today() + timedelta(days=700)).isoformat()
PUBLIC = 4000                      # the synthetic item's public price: 40.00 a box (APICase: a pack of 2 units)
PW = "Staff-Pass-2026"
REASON = "عرض الشركة مكتوب على الفاتورة"
LABEL = "الخصم أو البونص غير المعتاد لا يمر إلا بسبب مكتوب، حتى في أول شراء للصنف (مقفول افتراضيًا، يفتحه المالك فقط)"
RATIO_LABEL = "أقصى بونص لكل علبة مدفوعة"
# every paid quantity, free quantity and discount the rule is read against, both switch positions
GRID = [(qty, bonus, disc) for qty in (1, 2, 10) for bonus in (0, 1, 9, 99) for disc in (0, 2500, 8990, 9000, 9500)]


def expected(qty, bonus, disc, on, pct=90, ratio=1):
    """The rule written out with whole piasters only, independent of the code under test.
    Off (develop): the PAID price a box against the public price, a gap MORE than pct%; no bonus question.
    On: the price a box ARRIVES at (paid + free boxes), a gap of pct% OR MORE; free above paid x ratio asks too."""
    amount = validation.half_up_div(qty * PUBLIC * (10000 - disc), 10000)      # the line rounds once (derive_line)
    boxes = qty + bonus if on else qty
    gap, limit = abs(amount - PUBLIC * boxes) * 100, PUBLIC * boxes * pct
    codes = ["unusual_public_price"] if (gap >= limit if on else gap > limit) else []
    if on and bonus > qty * ratio:
        codes.append("unusual_bonus")
    return sorted(codes)


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.purch = Purchasing(self.db, self.s)
        self.company = catalog.create_supplier(self.db, self.ctx, name="Synthetic First Buy Co",
                                               supplier_type="company")
        self.numbers = 0
        self.inv = self.new_invoice()

    def new_invoice(self):
        self.numbers += 1
        inv = self.purch.create_manual(self.ctx, supplier_id=self.company)
        self.purch.update_header(self.ctx, inv, {"invoice_no": f"SYN-FP-{self.numbers}"}, None)
        return inv

    def line(self, **changes):
        return {"item_id": self.pan, "qty": 2, "public_price": PUBLIC, "discount_bp": 2500,
                "expiry_date": EXPIRY, **changes}

    def _state(self, inv=None, **changes):
        return self.purch.add_line(self.ctx, inv or self.inv, self.line(**changes), None)

    def switch(self, on=True, ctx=None):
        return entry_settings.save(self.db, ctx or self.ctx, {"first_purchase_checks": on})

    @staticmethod
    def unusual(state, line_id=None):
        return sorted(i["code"] for i in state["issues"] if i["code"].startswith("unusual_")
                      and not i["acknowledged"] and (line_id is None or i["line_id"] == line_id))

    def accept_all(self, inv, state):
        line_id = state["lines"][0]["id"]
        for code in self.unusual(state):
            with self.assertRaises(ValidationFailed):                  # a reason has to be written
                self.purch.acknowledge(self.ctx, inv, code, "  ", line_id, None)
            state = self.purch.acknowledge(self.ctx, inv, code, REASON, line_id, None)
        return state

    def notices(self):
        return [dict(r) for r in self.db.all("SELECT * FROM notifications WHERE org_id=? AND kind=?",
                                             (self.ctx.org_id, "purchase_issue_accepted"))]

    def manager(self, username, settings_right=False):
        uid = people.add_user(self.db, self.ctx, username=username, full_name=username, password=PW,
                              role_code="manager")
        if settings_right:
            people.set_exception(self.db, self.ctx, uid, "settings.manage", "grant")
        return self.login(username, PW)

    def posted(self, inv):
        return self.db.one("SELECT qty_delta, unit_cost FROM stock_movements"
                           " WHERE ref_id=? AND movement_type='purchase'", (inv,))


class FirstPurchaseChecks(Base):
    """The switch on: the reviewer's two lines need a written reason, a normal first purchase asks nothing."""

    def setUp(self):
        super().setUp()
        self.switch(True)

    def test_ninety_percent_on_first_purchase_needs_reason(self):
        state = self._state(discount_bp=9000)
        self.assertFalse(state["can_approve"])
        self.assertEqual(self.unusual(state), ["unusual_public_price"])

    def test_bonus_99_on_1_needs_reason(self):
        state = self._state(qty=1, bonus_qty=99)
        self.assertFalse(state["can_approve"])
        self.assertEqual(self.unusual(state), ["unusual_bonus", "unusual_public_price"])
        bonus = next(i for i in state["issues"] if i["code"] == "unusual_bonus")
        self.assertEqual((bonus["level"], bonus["field"], bonus["message"]),
                         ("error", "bonus_qty", validation.MESSAGES["unusual_bonus"]))
        self.assertEqual(bonus["details"], {"qty": 1, "bonus": 99, "max_bonus": 1, "item_id": self.pan})

    def test_ninety_percent_with_a_written_reason_is_approved_and_the_owner_is_told(self):
        state = self.accept_all(self.inv, self._state(discount_bp=9000))
        self.assertTrue(state["can_approve"], state["issues"])
        self.assertEqual(len(self.notices()), 1)
        self.assertIn(REASON, self.notices()[0]["body"])
        self.purch.approve(self.ctx, self.inv, state["invoice"]["version"])
        self.assertEqual(self.purch.get(self.ctx, self.inv)["invoice"]["status"], "approved")
        # 2 boxes at 4.00 = 800 piasters over 4 units: the cost the written reason accepted, nothing rewritten
        self.assertEqual((self.posted(self.inv)["qty_delta"], Decimal(self.posted(self.inv)["unit_cost"])),
                         (4, Decimal("2")))

    def test_bonus_99_on_1_with_a_written_reason_is_approved_and_owner_and_managers_are_told(self):
        manager = self.manager("mgr-told")
        state = self.accept_all(self.inv, self._state(qty=1, bonus_qty=99))
        self.assertTrue(state["can_approve"], state["issues"])
        notes = self.notices()
        self.assertEqual(len(notes), 2)                                # the bonus and the price
        self.assertTrue(all(REASON in n["body"] for n in notes))
        self.assertTrue(any(validation.MESSAGES["unusual_bonus"] in n["body"] for n in notes))
        seen = [n for n in notify.listing(self.db, manager)["items"] if n["kind"] == "purchase_issue_accepted"]
        self.assertEqual(len(seen), 2)                                 # the manager sees both, like the owner
        self.purch.approve(self.ctx, self.inv, state["invoice"]["version"])
        self.assertEqual(self.purch.get(self.ctx, self.inv)["invoice"]["status"], "approved")
        # 3000 piasters over 100 boxes of 2 units: 0.15 a unit, as the reason accepted it
        self.assertEqual((self.posted(self.inv)["qty_delta"], Decimal(self.posted(self.inv)["unit_cost"])),
                         (200, Decimal("0.15")))

    def test_a_changed_bonus_needs_a_new_reason(self):
        state = self.accept_all(self.inv, self._state(qty=1, bonus_qty=99))
        self.assertTrue(state["can_approve"])
        changed = self.purch.update_line(self.ctx, self.inv, state["lines"][0]["id"], {"bonus_qty": 98}, None)
        self.assertFalse(changed["can_approve"])
        self.assertEqual(self.unusual(changed), ["unusual_bonus", "unusual_public_price"])

    def test_a_normal_first_purchase_asks_nothing(self):
        state = self._state(qty=10, bonus_qty=1)                       # 25%, 10 + 1
        self.assertEqual(self.unusual(state), [])
        self.assertTrue(state["can_approve"], state["issues"])
        same = self._state(self.new_invoice(), qty=5, bonus_qty=5)     # 1 + 1: as many free as paid is the limit
        self.assertEqual(self.unusual(same), [])
        self.assertTrue(same["can_approve"], same["issues"])

    def test_the_limit_itself_asks_and_just_under_it_passes(self):
        under = self._state(discount_bp=8990)                          # 4.04 a box: 89.9% under 40.00
        self.assertEqual(self.unusual(under), [])
        self.assertTrue(under["can_approve"], under["issues"])
        entry_settings.save(self.db, self.ctx, {"bonus_ratio": 9})     # only the price speaks below
        exact = self._state(self.new_invoice(), qty=1, bonus_qty=9, discount_bp=0)
        self.assertEqual(self.unusual(exact), ["unusual_public_price"])     # 40.00 over 10 boxes: exactly 90%

    def test_the_bonus_ratio_is_a_setting(self):
        self.assertEqual(entry_settings.get(self.db, self.ctx.org_id)["bonus_ratio"], 1)
        entry_settings.save(self.db, self.ctx, {"bonus_ratio": 3})
        self.assertEqual(self.unusual(self._state(qty=1, bonus_qty=3, discount_bp=0)), [])
        self.assertEqual(self.unusual(self._state(self.new_invoice(), qty=1, bonus_qty=4, discount_bp=0)),
                         ["unusual_bonus"])
        for bad in (0, 101, 1.5, "2", True, None):
            with self.assertRaises(ValidationFailed, msg=repr(bad)):
                entry_settings.save(self.db, self.ctx, {"bonus_ratio": bad})
        self.assertEqual(entry_settings.get(self.db, self.ctx.org_id)["bonus_ratio"], 3)

    def test_the_figures_are_whole_numbers(self):
        state = self._state(qty=1, bonus_qty=99)
        for issue in state["issues"]:
            if issue["code"] in ("unusual_bonus", "unusual_public_price"):
                for key, value in issue["details"].items():
                    self.assertIsInstance(value, (int, str), (issue["code"], key))
                    self.assertNotIsInstance(value, (bool, float), (issue["code"], key))
        price = next(i for i in state["issues"] if i["code"] == "unusual_public_price")
        self.assertEqual({k: price["details"][k] for k in ("amount", "qty", "bonus")},
                         {"amount": 3000, "qty": 1, "bonus": 99})


class SwitchOff(Base):
    """Off is the default, and is the program before this change, exactly; on is read against the same lines."""

    def test_off_by_default(self):
        self.assertIs(entry_settings.get(self.db, self.ctx.org_id)["first_purchase_checks"], False)
        self.assertIs(self.c.get(SETTINGS).json()["first_purchase_checks"], False)

    def test_switch_off_both_lines_pass_as_today(self):
        ninety = self._state(discount_bp=9000)
        self.assertEqual(self.unusual(ninety), [])
        self.assertTrue(ninety["can_approve"], ninety["issues"])
        inv = self.new_invoice()
        bonus = self._state(inv, qty=1, bonus_qty=99)
        self.assertEqual(self.unusual(bonus), [])
        self.assertTrue(bonus["can_approve"], bonus["issues"])
        self.purch.approve(self.ctx, inv, bonus["invoice"]["version"])
        self.assertEqual(self.posted(inv)["qty_delta"], 200)
        self.assertEqual(self.notices(), [])

    def test_switch_off_the_price_question_keeps_its_old_figures(self):
        """An acceptance written before this change covers the same figures: the details did not move."""
        state = self._state(qty=1, discount_bp=9500)                  # 95%: asked before this change too
        price = next(i for i in state["issues"] if i["code"] == "unusual_public_price")
        self.assertEqual(price["details"], {"public": PUBLIC, "official": PUBLIC, "amount": 200, "qty": 1,
                                            "item_id": self.pan})

    def test_line_by_line_off_is_the_old_rule_and_on_the_new_one(self):
        for on in (False, True):
            with self.subTest(switch=on):
                self.switch(on)
                inv = self.new_invoice()
                for qty, bonus, disc in GRID:
                    self._state(inv, qty=qty, bonus_qty=bonus, discount_bp=disc)
                state = self.purch.get(self.ctx, inv)
                self.assertEqual(len(state["lines"]), len(GRID))
                for line in state["lines"]:
                    key = (line["qty"], line["bonus_qty"], line["discount_bp"])
                    self.assertEqual(self.unusual(state, line["id"]), expected(*key, on), key)

    def test_a_cost_exactly_at_the_last_cost_limit_asks_only_with_the_switch_on(self):
        """The equal-to-the-limit rule is the same for the last-cost check (default 80%)."""
        first = self._state()                                          # 25%: 30.00 a box, 15.00 a unit
        self.purch.approve(self.ctx, self.inv, first["invoice"]["version"])
        for on, codes in ((False, []), (True, ["unusual_last_cost"])):
            with self.subTest(switch=on):
                self.switch(on)
                state = self._state(self.new_invoice(), discount_bp=8500)   # 6.00 a box, 3.00 a unit: exactly 80%
                self.assertEqual(self.unusual(state), codes)


class TheSwitchIsTheOwners(Base):
    def test_only_the_owner_turns_it_on_or_off_and_it_is_audited(self):
        mgr = self.manager("mgr-switch", settings_right=True)
        with self.assertRaises(Forbidden) as e:
            self.switch(True, ctx=mgr)
        self.assertEqual(e.exception.code, "owner_only")
        self.assertIn("للمالك فقط", str(e.exception))
        self.assertIs(entry_settings.get(self.db, self.ctx.org_id)["first_purchase_checks"], False)
        # the screen sends every setting on each save: the same value is no change, so the manager saves the rest
        self.assertEqual(entry_settings.save(self.db, mgr, {"first_purchase_checks": False, "qty_min": 30})["qty_min"],
                         30)
        self.switch(True)
        row = self.db.one("SELECT * FROM audit_log WHERE action='purchase.entry_settings' ORDER BY rowid DESC")
        self.assertEqual(row["user_id"], self.ctx.user_id)
        self.assertEqual((json.loads(row["before_json"])["first_purchase_checks"],
                          json.loads(row["after_json"])["first_purchase_checks"]), (False, True))
        with self.assertRaises(Forbidden):
            self.switch(False, ctx=mgr)                                # nor off
        self.assertIs(entry_settings.get(self.db, self.ctx.org_id)["first_purchase_checks"], True)
        for bad in ("true", 1, 0, None):
            with self.assertRaises(ValidationFailed, msg=repr(bad)):
                entry_settings.save(self.db, self.ctx, {"first_purchase_checks": bad})
        self.assertIs(entry_settings.get(self.db, self.ctx.org_id)["first_purchase_checks"], True)

    def test_the_three_figures_are_the_owners_too_while_the_switch_is_on(self):
        """Review 20/12/2026 (P2): the lock was on the switch and not on the figures that decide what it catches."""
        mgr = self.manager("mgr-figures", settings_right=True)
        # off: ordinary settings, a manager changes them as before, so nothing new when the switch is off
        self.assertEqual(entry_settings.save(self.db, mgr, {"public_delta_pct": 95})["public_delta_pct"], 95)
        entry_settings.save(self.db, self.ctx, {"public_delta_pct": 90})
        self.switch(True)
        for key, value in (("bonus_ratio", 100), ("public_delta_pct", 1000), ("last_cost_delta_pct", 1000),
                           ("public_delta_pct", 50)):
            with self.assertRaises(Forbidden) as e:
                entry_settings.save(self.db, mgr, {key: value})         # up or down, all three
            self.assertEqual(e.exception.code, "owner_only")
            self.assertIn("للمالك فقط", str(e.exception))
        saved = entry_settings.get(self.db, self.ctx.org_id)
        self.assertEqual((saved["bonus_ratio"], saved["public_delta_pct"], saved["last_cost_delta_pct"]), (1, 90, 80))
        self.assertIs(saved["first_purchase_checks"], True)
        # the screen sends every setting on each save: the same figures are no change, so the manager saves the rest
        self.assertEqual(entry_settings.save(self.db, mgr, {"bonus_ratio": 1, "public_delta_pct": 90,
                                                            "last_cost_delta_pct": 80, "qty_min": 30})["qty_min"], 30)
        # and the owner sets them, both ways
        self.assertEqual(entry_settings.save(self.db, self.ctx, {"bonus_ratio": 2})["bonus_ratio"], 2)
        self.assertEqual(entry_settings.save(self.db, self.ctx, {"public_delta_pct": 50})["public_delta_pct"], 50)

    def test_over_the_settings_route(self):
        self.assertEqual(self.c.put(SETTINGS, json={"first_purchase_checks": True}, headers=H).status_code, 200)
        self.assertIs(self.c.get(SETTINGS).json()["first_purchase_checks"], True)
        refused = self.c.put(SETTINGS, json={"first_purchase_checks": "false"}, headers=H)
        self.assertEqual(refused.status_code, 422, refused.text)
        self.manager("mgr-route", settings_right=True)
        other = TestClient(self.app)
        self.http_login("mgr-route", PW, client=other)
        r = other.put(SETTINGS, json={"first_purchase_checks": False}, headers=H)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "owner_only"))
        self.assertIs(self.c.get(SETTINGS).json()["first_purchase_checks"], True)

    def test_one_pharmacy_switch_does_not_open_another(self):
        self.switch(True)
        _, other = self.second_tenant()
        self.assertIs(entry_settings.get(self.db, other.org_id)["first_purchase_checks"], False)


class TheWords(unittest.TestCase):
    def test_every_new_text_has_english_and_no_english_inside_the_arabic(self):
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        screen = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        for text in (LABEL, RATIO_LABEL):
            self.assertTrue(text in screen, f"not on the settings screen: {text}")
        for text in (validation.MESSAGES["unusual_bonus"], entry_settings.SWITCH_OWNER_ONLY,
                     entry_settings.SWITCH_INVALID, LABEL, RATIO_LABEL):
            self.assertTrue(f'"{text}":' in en, f"no English in i18n-en.js: {text}")
            self.assertIsNone(re.search(r"[A-Za-z]", text), text)
        self.assertIn("unusual_bonus", validation.UNUSUAL)
        self.assertIn("unusual_bonus", validation.ACKNOWLEDGEABLE)


if __name__ == "__main__":
    unittest.main()

"""The whole-box rule in the purchases plan (owner's note, item 123): strips left and no whole box -> one box, off until
the owner turns it on. Invented data."""
from app.core import accounts
from app.core.errors import Forbidden, NotFound, ValidationFailed
from app.procurement import purchase_plan as pp
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase

LITTLE = dict.fromkeys(MONTHS12, 1)          # one strip a month: two strips cover the month and more


class TestRule(PlanBase):
    def strip_item(self, name="Zedocal", left=2, sold=LITTLE, **kw):
        i = self.item(name, pack_size=3, **kw)
        self.months(i, sold)
        self.stock(i, left)
        return i

    def on(self):
        pp.set_keep_box(self.db, self.ctx, enabled=True)

    def test_off_changes_nothing_and_on_adds_one_box(self):
        i = self.strip_item()
        self.assertNotIn(i, self.rows())
        self.on()
        r = self.rows()[i]
        self.assertEqual((r["qty"], r["open_box"]), ({"7": 1, "14": 1, "30": 1}, True))
        self.assertTrue(any("لا توجد علبة كاملة" in x for x in r["reasons"]))

    def test_a_bigger_need_is_not_reduced_nor_added_to(self):
        i = self.strip_item(sold=dict.fromkeys(MONTHS12, 30))
        before = self.rows()[i]["qty"]
        self.on()
        self.assertEqual(self.rows()[i]["qty"], before)
        self.assertGreater(before["30"], 1)

    def test_a_whole_box_on_the_shelf_or_coming_is_enough(self):
        a = self.strip_item("Aaa", left=3)
        b = self.strip_item("Bbb", left=2)
        self.on()
        self.assertNotIn(a, self.rows())
        self.assertIn(b, self.rows())
        pp.create_order(self.db, self.ctx, supplier_id=self.s1, lines=[{"item_id": b, "packs": 1}], now=TODAY)
        self.assertNotIn(b, self.rows())

    def test_who_the_general_rule_leaves_out(self):
        dear = self.strip_item("Dear", public_price=30000)
        rare = self.strip_item("Rare", sold={MONTHS12[-1]: 1})
        stopped = self.strip_item("Stopped", sold=dict.fromkeys(MONTHS12[:8], 1))
        single = self.item("Single", pack_size=1)
        self.months(single, LITTLE)
        self.stock(single, 40)
        self.on()
        self.assertEqual(set(self.rows()) & {dear, rare, stopped, single}, set())
        for i in (dear, rare):
            pp.set_keep_box_item(self.db, self.ctx, i, True)            # his own answer wins
        self.assertEqual(set(self.rows()) & {dear, rare, stopped, single}, {dear, rare})

    def test_one_item_can_be_left_out_and_put_back(self):
        i = self.strip_item()
        self.on()
        pp.set_keep_box_item(self.db, self.ctx, i, False)
        self.assertNotIn(i, self.rows())
        pp.set_keep_box_item(self.db, self.ctx, i, None)
        self.assertIsNone(self.rows()[i]["keep_box"])

    def test_who_may(self):
        i = self.strip_item()
        accounts.add_user(self.db, self.ctx, username="mgr2", full_name="m", password="Invented-Pass-2026",
                          role_code="manager")
        accounts.add_user(self.db, self.ctx, username="emp2", full_name="e", password="Invented-Pass-2026",
                          role_code="assistant")
        with self.assertRaises(Forbidden):
            pp.set_keep_box(self.db, self.login("mgr2", "Invented-Pass-2026"), enabled=True)
        with self.assertRaises(Forbidden):
            pp.set_keep_box_item(self.db, self.login("emp2", "Invented-Pass-2026"), i, True)
        _org, other = self.second_tenant()
        with self.assertRaises(NotFound):
            pp.set_keep_box_item(self.db, other, i, True)
        for bad in ("yes", 1, None):
            with self.assertRaises(ValidationFailed):
                pp.set_keep_box(self.db, self.ctx, enabled=bad)
        with self.assertRaises(ValidationFailed):
            pp.set_keep_box_item(self.db, self.ctx, i, "yes")

    def test_a_damaged_setting_reads_as_off(self):
        for bad in ("[]", "{", '{"enabled": 1, "items": 5}'):
            with self.db.transaction():
                self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                                " DO UPDATE SET value=excluded.value", (self.ctx.org_id, pp.KEEP_BOX_KEY, bad))
            self.assertEqual(pp.keep_box_setting(self.db, self.ctx.org_id), {"enabled": False, "items": {}})


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.goto(base + '/#/procurement');
  await p.waitForSelector('#prKeepTog');
  const out = { off: await p.locator('#prKeep').innerText(), before: await p.locator('.prKeepSel').count() };
  await p.click('#prKeepTog');
  await p.waitForSelector(`.prKeepSel[data-id="${item}"]`);
  out.on = await p.locator('#prKeep').innerText();
  await p.selectOption(`.prKeepSel[data-id="${item}"]`, '1');
  await p.waitForFunction((i) => document.querySelector(`.prQty[data-id="${i}"]`)?.value === '1'
    && document.querySelector(`.prKeepSel[data-id="${i}"]`)?.value === '1', item);
  out.ok = true;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestScreen(APICase):
    def test_the_owner_turns_it_on_and_answers_for_one_item(self):
        from app.catalog import service as cat
        i = cat.create_item(self.db, self.ctx, {"name_en": "Zedocal", "public_price": 5000, "pack_size": 3})
        with self.db.transaction():                                    # on the shortage list, so its row is there
            self.db.execute("UPDATE items SET shortage_at='2026-12-01T10:00:00.000Z' WHERE id=?", (i,))
        out = run_node(self, SCREEN, "owner", OWNER_PW, i)
        self.assertIn("مغلقة", out["off"])
        self.assertEqual(out["before"], 0)
        self.assertIn("تعمل", out["on"])
        self.assertEqual(pp.keep_box_setting(self.db, self.ctx.org_id), {"enabled": True, "items": {i: True}})
        self.http_login()
        self.assertEqual(self.c.post("/api/procurement/keep-box", json={"enabled": "x"}, headers=H).status_code, 422)

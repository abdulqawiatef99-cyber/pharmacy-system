"""Money moves in the drawer while its shift is being counted (26/12/2026): a sale from another device, between the count and the button. It went into the
difference, on the name of whoever closed, and nothing was said to him when his reason was typed already. Invented figures."""
from dataclasses import replace

from app.catalog import service as cat
from app.core import accounts, people
from app.core.errors import Conflict
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase, OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase


class TestACloseKnowsWhatMoved(DBTestCase):
    def setUp(self):
        super().setUp()
        self.d = CashDrawer(self.db)
        self.d.open(self.ctx, 50_000)
        self.d.movement(self.ctx, 40_000, "deposit", "نقدية تجربة")

    def shift(self):
        return self.db.one("SELECT status, expected_cash, counted_cash, difference, close_note FROM cash_shifts")

    def close(self, ctx=None, counted=89_500, **more):
        return self.d.close(ctx or self.ctx, counted, "ناقص خمسة", float_left=0 if ctx is None else None, float_ack=True, **more)

    def test_what_another_device_put_in_is_nobodys_shortage(self):
        seen = self.d.summary(self.ctx)
        self.assertEqual((seen["expected_cash"], seen["moves"], self.d.report(self.ctx, seen["id"])["moves"]), (90_000, 1, 1))
        self.d.movement(self.ctx, 10_000, "deposit", "بيع من جهاز آخر تجربة")
        for counted in (89_500, 100_000):                        # with a difference and without one: whoever may not see it learns nothing from the refusal
            with self.assertRaises(Conflict) as e:
                self.close(counted=counted, moves_seen=seen["moves"])
            self.assertEqual((e.exception.code, e.exception.details), ("shift_moved", {}))
        self.assertEqual(dict(self.shift()), {"status": "open", "expected_cash": None, "counted_cash": None, "difference": None, "close_note": None})
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='cash.shift_close'")["n"], 0)
        # he looks again, adds what came in, and what is written is what is really short
        self.close(counted=99_500, moves_seen=self.d.summary(self.ctx)["moves"])
        self.assertEqual((self.shift()["expected_cash"], self.shift()["difference"]), (100_000, -500))

    def test_an_older_screen_closes_as_before(self):
        self.d.movement(self.ctx, 10_000, "deposit", "بيع من جهاز آخر تجربة")
        self.close()
        self.assertEqual(self.shift()["difference"], -10_500)

    def test_a_cashier_who_may_not_see_the_figures(self):
        """he is told that money moved, and no figure: not in the refusal, not in the summary"""
        people.add_user(self.db, self.ctx, username="asst", full_name="Synthetic", password="Staff-Pass-2026", role_code="assistant")
        ctx = replace(accounts.resolve_session(self.db, accounts.login(self.db, "asst", "Staff-Pass-2026")["token"]), register_id=self.ctx.register_id)
        seen = self.d.summary(ctx)
        self.assertEqual((seen["moves"], seen["blind"], "expected_cash" in seen), (1, True, False))
        self.d.movement(self.ctx, 10_000, "deposit", "بيع من جهاز آخر تجربة")
        with self.assertRaises(Conflict) as e:
            self.close(ctx, moves_seen=seen["moves"])
        self.assertEqual((e.exception.code, e.exception.details), ("shift_moved", {}))
        self.close(ctx, moves_seen=self.d.summary(ctx)["moves"])
        self.assertEqual(self.shift()["status"], "closed")


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; p.on('pageerror', (e) => { out.error = e.message; }); p.on('dialog', (d) => d.accept());
  const elsewhere = (amount, key) => p.evaluate(async ([amount, key]) => (await fetch('/api/cash/movements', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm', 'Idempotency-Key': key },
    body: JSON.stringify({ kind: 'deposit', amount, note: 'بيع من جهاز آخر ' + key }) })).status, [amount, key]);
  const toast = async () => { await p.waitForFunction(() => !document.querySelector('#toast').hidden); return (await p.locator('#toast').innerText()).trim(); };
  const expected = async () => (await p.locator('.totals > div', { hasText: 'المتوقع في الخزينة' }).locator('b').innerText());
  const form = p.locator('#shClose'), box = (d) => p.locator(`[data-d="${d}"]`);
  await p.goto(base + '/#/shift'); await form.waitFor();
  out.expected = [await expected()];
  await box(20000).fill('4'); await box(5000).fill('1'); await box(2000).fill('2'); await box(500).fill('1');       // 895.00
  await form.locator('[name=note]').fill('ناقص خمسة'); await form.locator('[name=fl]').fill('100');
  out.other = await elsewhere(10000, 'one');
  await p.evaluate(() => { document.querySelector('#toast').hidden = true; });
  await form.locator('button.big').scrollIntoViewIfNeeded(); const at = await p.evaluate(() => scrollY);
  const old = await form.elementHandle(); await form.locator('button.big').click(); out.refused = await toast();
  await p.waitForFunction((el) => !el.isConnected, old); await form.waitFor(); await p.waitForFunction((y) => scrollY === y, at);     // he stays at his button
  out.expected.push(await expected());
  out.kept = [await box(20000).inputValue(), await box(5000).inputValue(), await box(2000).inputValue(), await box(500).inputValue(), await p.locator('#dTotal').innerText(),
    await form.locator('[name=note]').inputValue(), await form.locator('[name=fl]').inputValue()];
  if (shot) await p.screenshot({ path: shot, fullPage: true });
  await box(10000).fill('1');
  // the courier's cash comes in from the box of this very page: its figures follow, and it is no surprise at the close
  await p.locator('#shDeliv').click(); await p.locator('#dlvCash [data-dst=settled]').click();
  await p.waitForFunction(() => document.querySelector('#shDelivLine')?.textContent.includes('مفيش كاش مع المندوب'));
  out.expected.push(await expected()); out.after = await p.locator('#dTotal').innerText();
  await box(5000).fill('2'); await form.locator('button.big').click();
  await p.locator('#floatWhy button[value=ok]').click();                            // 100.00 is less than the float he wants: his own question, as ever
  await p.locator('h1', { hasText: 'تم إغلاق الشيفت' }).waitFor(); out.closed = (await p.locator('.narrowpanel .result').first().innerText()).trim();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

LEFT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/shift'); await p.locator('#shDeliv').click(); const settle = p.locator('#dlvCash [data-dst=settled]'); await settle.waitFor();
  let go; const held = new Promise((f) => { go = f; });
  await p.route('**/api/sales/*/delivery', async (r) => { await held; await r.continue(); });
  await p.evaluate(() => { const t = document.querySelector('#toast'); window.said = []; new MutationObserver(() => { if (!t.hidden) window.said.push(`${t.className}|${t.textContent}`); }).observe(t, { attributes: true, childList: true }); });
  await settle.click(); await p.evaluate(() => { location.hash = '#/home'; }); await p.waitForFunction(() => !document.querySelector('#shClose'));
  const read = p.waitForResponse((r) => r.url().endsWith('/api/deliveries')); go(); await read; await p.waitForTimeout(300);
  console.log(JSON.stringify({ said: [...new Set(await p.evaluate(() => window.said))] })); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestItOnTheScreen(APICase):
    def order_out(self):
        """an order with its courier, 50.00 in his hand"""
        s = Sales(self.db)
        order = s.create(self.ctx)
        s.add_line(self.ctx, order, cat.create_item(self.db, self.ctx, {"name_en": "Synthetic service", "pack_size": 1, "public_price": 5000, "is_service": 1}), packs=1)
        s.set_details(self.ctx, order, {"kind": "delivery", "delivery": {"address": "عنوان تجربة", "phone": "01000000000", "fee": 0}})
        s.complete(self.ctx, order, paid_cash=5000)

    def test_he_left_the_page_while_the_couriers_cash_was_saved(self):
        """it is saved, and nothing says that it failed"""
        CashDrawer(self.db).open(self.ctx, 50_000)
        self.order_out()
        self.assertEqual(run_node(self, LEFT, "owner", OWNER_PW)["said"], ["|تم التسجيل"])
        self.assertEqual(self.db.one("SELECT status FROM sale_deliveries")["status"], "settled")

    def test_he_is_told_and_what_he_counted_stays(self):
        d = CashDrawer(self.db)
        d.open(self.ctx, 50_000)
        d.movement(self.ctx, 40_000, "deposit", "نقدية تجربة")
        self.order_out()
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertNotIn("error", out)
        self.assertEqual((out["other"], out["expected"]), (200, ["900.00", "1,000.00", "1,050.00"]))
        self.assertIn("سُجّلت حركة نقدية في هذه الخزينة بعد أن فُتحت الشاشة", out["refused"])
        self.assertEqual(out["kept"], ["4", "1", "2", "1", "895.00", "ناقص خمسة", "100"])
        self.assertEqual(out["after"], "995.00")
        self.assertIn("عجز 5.00 ج", out["closed"])
        s = self.db.one("SELECT expected_cash, counted_cash, difference, float_left, close_note FROM cash_shifts")
        self.assertEqual(dict(s), {"expected_cash": 105_000, "counted_cash": 104_500, "difference": -500, "float_left": 10_000, "close_note": "ناقص خمسة"})

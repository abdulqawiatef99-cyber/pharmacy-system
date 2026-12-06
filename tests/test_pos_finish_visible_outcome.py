"""Track 6 (owner report, night 06/12/2026): pressing «إتمام البيع» sometimes closed the sale screen with no
confirmation and no receipt, and the first-run tour got in the way of the counter.

Two rules, checked here:
1. A sale that is saved always ends on something the cashier can see and check — the invoice number, the total,
   the change and the state of the receipt — and it stays on the screen after the toast's three seconds are gone.
   An exit that does not save the sale says why instead of returning quietly, and a screen that fails to redraw
   after a saved sale never turns into an error message.
2. The tour never takes a click meant for the counter: its bubble lets a click through to what is under it, it is
   never placed over «إتمام البيع» or the payment bar, and it steps aside the moment the invoice has a line.

Synthetic data only."""
import json
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

WEB = Path(__file__).resolve().parent.parent / "app" / "web"
JS = (WEB / "app.js").read_text(encoding="utf-8")
CSS = (WEB / "app.css").read_text(encoding="utf-8")


def _slice(start, end):
    return JS[JS.index(start):JS.index(end)]


class FinishOutcomeSource(unittest.TestCase):
    """The wiring, read from the screen's own source: red before the patch, green after it."""

    def test_a_saved_sale_ends_on_a_panel_not_only_a_toast(self):
        self.assertIn("function showSaleDone(", JS)
        fin = _slice("async function finishSale(findings, sid) {", "const checkoutPrinted = new Set();")
        self.assertIn("showSaleDone(", fin)
        # drawn after the screen is redrawn for the next invoice, so it sits on the screen the cashier sees
        self.assertLess(fin.index("await viewPos(true, sid)"), fin.index("showSaleDone("))

    def test_the_panel_names_the_invoice_and_the_receipt_state(self):
        self.assertIn('box.id = "saleDone"', JS)
        panel = _slice("function saleDoneClose()", "// what the panel says about the receipt")
        self.assertIn("فاتورة رقم", panel)
        self.assertIn("saleDoneRcpt", panel)
        self.assertIn('printDoc("receipt", sale.id', panel)        # never a receipt page of its own (direct-print v2)
        self.assertNotIn("/receipt/", panel)
        # the receipt line is filled from what the printer and the drawer actually answered
        dev = _slice("async function showCheckoutDevices(sale, given) {", "function checkoutDeviceNotice(")
        self.assertIn("saleDoneReceipt(", dev)
        self.assertIn("function saleDoneReceipt(", JS)

    def test_an_exit_that_does_not_save_says_why(self):
        # a barcode that failed to reach the invoice used to end the press with nothing on screen
        comp = _slice("async function complete(findings = null) {", "async function finishSale(findings, sid) {")
        self.assertIn("added.includes(false)", comp)
        self.assertIn("لم يتم البيع", comp)
        # and the button shows it is working instead of swallowing a second press
        self.assertIn('aria-busy', comp)
        self.assertIn('btn.disabled = true', comp)

    def test_a_redraw_failure_after_a_saved_sale_is_not_an_error(self):
        fin = _slice("async function finishSale(findings, sid) {", "const checkoutPrinted = new Set();")
        # the redraw is caught on its own: the sale is saved, the message must not say otherwise
        self.assertIn("تم البيع، لكن الشاشة لم تتحدث", fin)
        self.assertLess(fin.index("await viewPos(true, sid)"),
                        fin.index("تم البيع، لكن الشاشة لم تتحدث"))
        # and the panel is drawn in the finally, so it is there whether the redraw worked or not
        self.assertIn("finally {", fin[fin.index("تم البيع، لكن الشاشة لم تتحدث"):])


    def test_a_late_printer_answer_never_lands_on_another_sale(self):
        panel = _slice("function saleDoneClose()", "// what the panel says about the receipt")
        self.assertIn("box.dataset.sale = sale.id", panel)          # the panel knows which sale it is
        fn = _slice("function saleDoneReceipt(", "function showSaleDone(")
        self.assertIn("box.dataset.sale !== saleId", fn)            # and a mismatch is dropped
        dev = _slice("async function showCheckoutDevices(sale, given) {", "function checkoutDeviceNotice(")
        self.assertIn("saleDoneReceipt(receiptLine(dv?.receipt, dv?.drawer), sale.id)", dev)
        self.assertIn('saleDoneReceipt("مفيش معلومات عن الطباعة — اضغط «اطبع الإيصال» لو العميل عايزه", sale.id)', dev)

    def test_a_failed_redraw_leaves_the_finish_button_usable(self):
        comp = _slice("async function complete(findings = null) {", "async function finishSale(findings, sid) {")
        self.assertIn("b.disabled = SALE ? !(SALE.lines.length || pendingPosAdds(SALE.id).length) : false", comp)

    def test_the_scans_own_reason_is_kept_for_the_finish_press(self):
        add = _slice("function trackPosAdd(work) {", "function scanAddQty(r, unit) {")
        self.assertIn("POS.addFail = er.message", add)
        comp = _slice("async function complete(findings = null) {", "async function finishSale(findings, sid) {")
        self.assertIn("POS.addFail ||", comp)

    def test_no_device_answer_after_the_poll_never_says_no_receipt_was_asked(self):   # D5
        dev = _slice("async function showCheckoutDevices(sale, given) {", "function checkoutDeviceNotice(")
        self.assertIn("if (!dv) {", dev)                     # the 60 s poll can end with no answer at all
        self.assertNotIn("!dv && !sale.devices_pending", dev)
        self.assertLess(dev.index("if (!dv) {"), dev.index("saleDoneReceipt(receiptLine("))
        guard = dev[dev.index("if (!dv) {"):dev.index("saleDoneReceipt(receiptLine(")]
        self.assertIn('checkoutDeviceNotice(sale, "unknown", "unknown")', guard)   # the drawer result is not lost

    def test_the_drawer_warning_is_never_gated_on_the_panel_being_absent(self):   # D4
        dev = _slice("function checkoutDeviceNotice(", "function bindPosExtras() {")
        self.assertNotIn("!panel && drawer", dev)            # every caller has the panel on screen already
        self.assertIn('drawer === "unsupported"', dev)

    def test_a_reason_that_ends_in_a_full_stop_does_not_double_it(self):
        comp = _slice("async function complete(findings = null) {", "async function finishSale(findings, sid) {")
        self.assertIn('replace(/[\\s.،,]+$/u, "")', comp)

    def test_the_panel_goes_when_the_counter_moves_on(self):
        self.assertIn("function saleDoneClose(", JS)
        add = _slice("async function addPosLine(item, packs, units, scanned, note = \"\") {",
                     "// UX-27 PR2 (owner 26/11)")
        self.assertIn("saleDoneClose()", add)


class TourNeverBlocksTheCounter(unittest.TestCase):
    def test_the_bubble_lets_a_click_through_to_what_is_under_it(self):
        bub = CSS[CSS.index(".tour-bub {"):CSS.index(".tour-bub h3")]
        self.assertIn("pointer-events: none", bub)
        self.assertRegex(CSS, r"\.tour-bub (button|a)[^{]*\{[^}]*pointer-events: auto")

    def test_it_is_never_placed_over_the_counter_controls(self):
        place = _slice("function tourPlace() {", 'addEventListener("resize"')
        for sel in ("#posDone", ".pos-bar", "#posConfirm", "#posCart"):
            self.assertIn(sel, place)


SCRIPT_DONE = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
  """ + LOGIN + r"""
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.keyboard.press('Escape');                      // the first-run tour: out of the way, as a cashier does
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  await p.locator('#posDone').click();
  await p.waitForSelector('#saleDone', { timeout: 15000 });
  const first = await p.evaluate(() => ({
    text: (document.querySelector('#saleDone')?.innerText || '').replace(/\s+/g, ' ').trim(),
    rcpt: (document.querySelector('#saleDoneRcpt')?.textContent || '').trim(),
    toast: (document.querySelector('#toast')?.textContent || '').trim(),
    cart: document.querySelectorAll('table.cart [data-minus]').length,
  }));
  await p.waitForTimeout(6000);                          // longer than the toast's three seconds
  const later = await p.evaluate(() => ({
    still: !!document.querySelector('#saleDone'),
    text: (document.querySelector('#saleDone')?.innerText || '').replace(/\s+/g, ' ').trim(),
    toastHidden: !!document.querySelector('#toast')?.hidden,
  }));
  console.log(JSON.stringify({ first, later }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SCRIPT_TOUR = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
  """ + LOGIN + r"""
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#tourBub', { timeout: 10000 });
  const out = { pointer: [], blocked: [], afterScan: null };
  out.pointer.push(await p.evaluate(() => getComputedStyle(document.querySelector('#tourBub')).pointerEvents));
  for (let i = 0; i < 12; i++) {
    const r = await p.evaluate(() => {
      const bub = document.querySelector('#tourBub'), btn = document.querySelector('#posDone');
      if (!bub || !btn) return null;
      const b = btn.getBoundingClientRect();
      const top = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
      return { title: document.querySelector('#tourT')?.textContent || '', blocked: !!(top && bub.contains(top)) };
    });
    if (!r) break;
    if (r.blocked) out.blocked.push(r.title);
    const more = await p.evaluate(() => { const n = document.querySelector('#tourBub [data-tour-go="1"]'); if (!n) return false; n.click(); return true; });
    if (!more) break;
    await p.waitForTimeout(120);
  }
  // with a line in the invoice and the tour still up, the counter's own controls are still the ones under the mouse
  await p.goto(base + '/#/pos');
  try { await p.waitForSelector('#tourBub', { timeout: 5000 }); } catch { /* seen already: fine */ }
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  await p.waitForTimeout(300);
  out.afterScan = await p.evaluate(() => {
    const btn = document.querySelector('#posDone'), bub = document.querySelector('#tourBub');
    const b = btn.getBoundingClientRect();
    const top = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return { lines: document.querySelectorAll('table.cart [data-minus]').length,
             finishReachable: !!top && !(bub && bub.contains(top)) };
  });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def _open_shift(case):
    case.http_login()
    r = case.c.post("/api/cash/open", json={"opening_cash": 10000}, headers={"X-Requested-With": "pharm"})
    case.assertEqual(r.status_code, 201, r.text)


def _item_with_stock(case, name, code, qty=20, price=2500):
    it = cat.create_item(case.db, case.ctx, {"name_en": name, "public_price": price})
    cat.add_barcode(case.db, case.ctx, it, code)
    with case.db.transaction():
        b = inv.get_or_create_batch(case.db, case.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
        inv.post_movement(case.db, case.ctx, item_id=it, qty_delta=qty, batch_id=b, movement_type="purchase",
                          unit_cost=Decimal("5"))
    return it


@needs_browser
class FinishOutcomeInBrowser(APICase):
    def test_a_finished_sale_stays_visible_and_checkable(self):
        _item_with_stock(self, "Finish Item", "6221043010401")
        _open_shift(self)
        out = run_node(self, SCRIPT_DONE, "owner", OWNER_PW, "6221043010401")
        first, later = out["first"], out["later"]
        self.assertIn("تم البيع", first["text"])
        self.assertRegex(first["text"], r"فاتورة رقم\s*\d+")
        self.assertTrue(first["rcpt"], "the panel says nothing about the receipt")
        self.assertNotRegex(first["rcpt"], r"جاري")            # the device answer is in by the time it is read
        self.assertEqual(first["cart"], 0)                     # the sale did go through
        # the toast is gone after three seconds; the panel the cashier can check is still there
        self.assertTrue(later["still"], "the confirmation disappeared with the toast")
        self.assertIn("تم البيع", later["text"])


@needs_browser
class TourInBrowser(APICase):
    def test_the_tour_never_takes_the_finish_click(self):
        _item_with_stock(self, "Tour Item", "6221043010402")
        _open_shift(self)
        out = run_node(self, SCRIPT_TOUR, "owner", OWNER_PW, "6221043010402")
        self.assertEqual(out["pointer"], ["none"])             # a click on the bubble reaches what is under it
        self.assertEqual(out["blocked"], [])                   # and it is never over «إتمام البيع»
        self.assertEqual(out["afterScan"]["lines"], 1)
        self.assertTrue(out["afterScan"]["finishReachable"], "the tour covered the finish button mid-sale")


SCRIPT_TWO = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
  """ + LOGIN + r"""
  // the first sale's printer answer is held back five seconds; the second sale's answer comes straight away.
  // Both answers differ, so the panel's line tells which sale it belongs to.
  let calls = 0;
  await p.route('**/devices', async (route) => {
    const mine = ++calls;
    if (mine === 1) await new Promise((r) => setTimeout(r, 5000));
    const r = await route.fetch();
    let j = {}; try { j = await r.json(); } catch { /* not json */ }
    if (j && j.devices) j.devices = { ...j.devices, receipt: 'sent', drawer: mine === 1 ? 'failed' : 'sent', message: 'لا توجد طابعة' };
    await route.fulfill({ response: r, body: JSON.stringify(j) });
  });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.keyboard.press('Escape');
  const sell = async () => {
    await p.locator('#posQ').focus();
    await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
    await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
    await p.locator('#posDone').click();
    await p.waitForSelector('#saleDone', { timeout: 15000 });
    return p.evaluate(() => document.querySelector('#saleDone .sale-done-t')?.innerText || '');
  };
  const first = await sell();
  await p.evaluate(() => document.querySelector('#saleDoneX')?.click());   // the cashier moves on at once
  const second = await sell();
  await p.waitForTimeout(6000);                                            // the first sale's answer lands now
  const after = await p.evaluate(() => ({
    title: document.querySelector('#saleDone .sale-done-t')?.innerText || '',
    rcpt: document.querySelector('#saleDoneRcpt')?.textContent || '',
  }));
  console.log(JSON.stringify({ first, second, after }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TwoSalesInsideThePendingWindow(APICase):
    def test_a_late_printer_answer_never_lands_on_the_next_sale(self):
        _item_with_stock(self, "Window Item", "6221043010404")
        _open_shift(self)
        out = run_node(self, SCRIPT_TWO, "owner", OWNER_PW, "6221043010404")
        self.assertIn("فاتورة رقم 2", out["after"]["title"])      # the panel on screen is sale 2's
        self.assertIn("اتفتح", out["after"]["rcpt"])              # and it kept sale 2's own answer
        self.assertNotIn("افتح الدرج", out["after"]["rcpt"])      # sale 1's late refusal never landed on it

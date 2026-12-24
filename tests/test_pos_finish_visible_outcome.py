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
import subprocess
import tempfile
import time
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


    def test_the_waiting_press_is_bound_to_its_invoice(self):
        comp = _slice("async function complete(findings = null) {", "async function finishSale(findings, sid) {")
        self.assertIn("POS.again = { id: SALE?.id,", comp)
        self.assertIn("SALE.id === waited.id", comp)
        self.assertIn('now.status !== "draft"', comp)
        self.assertIn("SALE?.id !== waited.id", comp)                 # checked again after the read
        self.assertIn("SALE?.id === waited.id && SALE.version === waited.version", comp)   # and when it runs
        self.assertIn("if (POS.again && !POS.againOk) POS.again = false;", comp)       # replay only after a refusal

    def test_a_hung_request_times_out_instead_of_hanging_the_screen(self):
        api = _slice("async function api(", "// One request per press")
        self.assertIn("new AbortController()", api)
        self.assertIn("signal: ctl.signal", api)
        self.assertIn("setTimeout(() => ctl.abort(), wait)", api)     # the timer that actually fires
        self.assertIn("clearTimeout(timer)", api)                     # cleared on every path, not left behind
        self.assertIn("if (ctl.signal.aborted) throw apiTimeout(wait, sig, opts);", api)
        self.assertIn('err.code = "timeout"', JS)
        self.assertIn("const wait = apiWait(method, apiPath);", api)

    def test_the_budgets_cover_the_work_that_really_takes_time(self):
        # the mapping itself, run: a path missing from a pattern, or a budget changed, shows up here
        code = _slice("const API_FAST_MS", "// quiet403:")
        self.assertIn("function apiWait(method, apiPath)", code)
        cases = [
            ("GET", "/api/sales/12/devices", 10000),          # the panel's poll: an answer not here in 10 s is not coming
            ("GET", "/api/sales", 30000),                     # an ordinary call at the counter
            ("POST", "/api/sales", 30000),
            ("GET", "/api/system/update", 30000),             # the update status is a plain read
            ("GET", "/api/reports/daily", 180000),            # a report over a period
            ("POST", "/api/print/labels", 180000),            # printing on a printer
            ("POST", "/api/purchases/import", 180000),
            ("POST", "/api/hospital-store/import", 180000),
            ("POST", "/api/counts/c9/approve", 180000),       # approving a count rewrites the stock
            ("GET", "/api/contracts/c7/report", 180000),      # a contract's report over a period, not under /api/reports
            ("POST", "/api/items/i1/pack-fix", 30000),        # one item's own lots: an ordinary write, not slow work
            ("POST", "/api/setup/restore", 900000),           # a restore can be gigabytes
            ("POST", "/api/settings/device-restore/apply", 900000),
            ("POST", "/api/system/update", 900000),           # an update downloads and installs a package
        ]
        script = code + "\nconst CASES = " + json.dumps([[m, p] for m, p, _ in cases]) + ";\n" \
                 "console.log(JSON.stringify(CASES.map(([m, p]) => apiWait(m, p))));\n"
        path = Path(tempfile.mkdtemp()) / "budgets.js"
        path.write_text(script, encoding="utf-8")
        out = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [ms for _, _, ms in cases])

    def test_a_failed_device_read_replaces_the_preparing_line(self):
        dev = _slice("async function showCheckoutDevices(sale, given) {", "function checkoutDeviceNotice(")
        # the poll is guarded: a read that fails is "no answer", and the line below already says so
        self.assertIn("try {", dev[:dev.index("while (!dv && Date.now() < end)")])
        self.assertIn("catch { dv = null; }", dev)
        self.assertLess(dev.index("catch { dv = null; }"), dev.index('saleDoneReceipt("مفيش معلومات عن الطباعة'))

    def test_a_late_printer_answer_never_lands_on_another_sale(self):
        panel = _slice("function saleDoneClose()", "// what the panel says about the receipt")
        self.assertIn("box.dataset.sale = sale.id", panel)          # the panel knows which sale it is
        fn = _slice("function saleDoneReceipt(", "function showSaleDone(")
        self.assertIn("box.dataset.sale !== saleId", fn)            # and a mismatch is dropped
        dev = _slice("async function showCheckoutDevices(sale, given) {", "function checkoutDeviceNotice(")
        self.assertIn("saleDoneReceipt(receiptLine(dv?.receipt, dv?.drawer, dv?.browser_on_purpose), sale.id)", dev)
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

    def test_the_drawer_warning_is_never_gated_on_the_panel_being_absent(self):   # D4
        dev = _slice("function checkoutDeviceNotice(", "function bindPosExtras() {")
        self.assertNotIn("!panel && drawer", dev)            # every caller has the panel on screen already
        self.assertIn('drawer === "unsupported"', dev)

    def test_a_browser_answer_with_no_printer_is_not_a_green_tick(self):
        # with no printer set up the server answers receipt="browser" too (app/printing/service.py, no_printer),
        # so only the owner's own choice may be shown as a printed receipt (reviewer, 06/12)
        fn = _slice("function receiptLine(", "const checkoutPrinted = new Set();")
        self.assertIn("function receiptLine(receipt, drawer, browserOnPurpose)", fn)
        self.assertIn("\u26a0 الطابعة غير مضبوطة", fn)
        self.assertLess(fn.index("browserOnPurpose ?"), fn.index("\u26a0 الطابعة غير مضبوطة"))
        dev = _slice("async function showCheckoutDevices(sale, given) {", "function checkoutDeviceNotice(")
        self.assertIn("dv?.browser_on_purpose", dev)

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


SCRIPT_REFUSAL = r"""
const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const [base, user, pw, dir, code] = process.argv.slice(1);
""" + LOGIN + r"""
  // what the screen and the server say, never the words of a toast: a toast can be replaced by the next press's
  // own message, which is what made this test pass or fail by timing (reviewer, 06/12)
  let completes = 0;
  await p.route('**/api/sales/*/complete', async (route) => { completes += 1; await route.continue(); });
  // the reload after a refusal is slow here, as it is on a busy till: the second press lands inside that window
  await p.route('**/api/sales/*', async (route) => {
    const u = route.request().url();
    if (route.request().method() === 'GET' && /\/api\/sales\/[^/?]+$/.test(u)) await new Promise((r) => setTimeout(r, 2500));
    await route.continue();
  });
  const due = () => p.evaluate(() => (document.querySelector('.sum.due b')?.textContent || '').replace(/\s+/g, ''));
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  const before = await due();
  fs.writeFileSync(dir + '/ready', '1');
  for (let i = 0; i < 200 && !fs.existsSync(dir + '/go'); i++) await p.waitForTimeout(50);
  await p.keyboard.press('F9');                                  // refused: the price moved behind the screen
  // the press that waits is made while the till says it is working - the same moment the owner presses twice, and
  // the one instant that does not depend on how fast the refusal and its reload are on this machine
  await p.waitForSelector('#posDone[aria-busy]', { timeout: 10000 });
  const atPress = await p.evaluate(() => ({ busy: !!document.querySelector('#posDone[aria-busy]'),
                                            disabled: !!document.querySelector('#posDone')?.disabled }));
  await p.keyboard.press('F9');                                  // the cashier presses again, at once
  // settled: the total on the screen is the server's, and no completion has been sent for a while
  await p.waitForFunction(() => (document.querySelector('.sum.due b')?.textContent || '').replace(/\s+/g, '') === '44.00',
                          null, { timeout: 20000 }).catch(() => { /* read below and reported */ });
  let seen = -1;
  for (let i = 0; i < 40 && completes !== seen; i++) { seen = completes; await p.waitForTimeout(150); }
  const completesAtRest = completes;              // before the last press, which is meant to send one
  const state = await p.evaluate(() => ({
    due: (document.querySelector('.sum.due b')?.textContent || '').replace(/\s+/g, ''),
    sold: !!document.querySelector('#saleDone'),
    busy: !!document.querySelector('#posDone[aria-busy]'),
    disabled: !!document.querySelector('#posDone')?.disabled,
    toast: (document.querySelector('#toast')?.textContent || '').replace(/\s+/g, ' ').trim(),
  }));
  await p.keyboard.press('F9');                    // the cashier reads the new total, then presses again
  const sold = await p.waitForSelector('#saleDone', { timeout: 15000 }).then(() => true).catch(() => false);
  await p.waitForTimeout(300);
  const panel = await p.evaluate(() => (document.querySelector('#saleDone')?.innerText || '').replace(/\s+/g, ' ').trim());
  console.log(JSON.stringify({ before, atPress, completesAtRest, state, sold, panel }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class SecondPressAfterARefusal(APICase):
    def sold(self):
        r = self.db.one("SELECT total FROM sales WHERE org_id=? AND status='completed'", (self.ctx.org_id,))
        return r["total"] if r else None

    def test_a_press_that_waited_through_a_changed_invoice_does_not_sell_and_says_so(self):
        from datetime import date, timedelta
        from decimal import Decimal
        from app.inventory import service as inv
        _open_shift(self)
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1",
                                        (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("5"))
            # the box he scans is the one on the bill: its code was on no item here, and such a scan stops the first press by itself now
            self.db.execute("INSERT INTO item_barcodes (org_id, barcode, item_id) VALUES (?,'6221043010401',?)", (self.ctx.org_id, self.pan))
        batch = b
        flags = self.tmp / "flags"
        flags.mkdir()

        def behind():
            for _ in range(600):
                if (flags / "ready").exists():
                    with self.db.transaction():           # a purchase moved the batch price
                        self.db.execute("UPDATE batches SET public_price=4400 WHERE org_id=? AND id=?",
                                        (self.ctx.org_id, batch))
                    (flags / "go").write_text("1")
                    return
                time.sleep(0.05)
        out = run_node(self, SCRIPT_REFUSAL, "owner", OWNER_PW, str(flags), "6221043010401", behind=behind)
        self.assertEqual(out["before"], "40.00", out)          # the total the cashier pressed on
        # the press that waited sent no completion at all: the invoice it was pressed on had moved
        self.assertTrue(out["atPress"]["busy"], out)          # the second press landed while the till was working
        self.assertEqual(out["completesAtRest"], 1, out)
        self.assertFalse(out["state"]["sold"], out)            # and it sold nothing
        # the total on the screen is the server's, and the till is idle again: the cashier can read and press
        self.assertEqual(out["state"]["due"], "44.00", out)
        self.assertFalse(out["state"]["busy"], out)
        self.assertFalse(out["state"]["disabled"], out)
        # and the next press sells that total
        self.assertTrue(out["sold"], out)
        self.assertEqual(self.sold(), 4400)
        self.assertIn("44.00", out["panel"])


SCRIPT_REFUSAL_NO_RELOAD = r"""
const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const [base, user, pw, dir, code] = process.argv.slice(1);
""" + LOGIN + r"""
  // the reload after the refusal answers with the invoice exactly as it was BEFORE the price moved - the version
  // too, as a stale answer does - so the screen keeps the old invoice while the server has the new one
  let completes = 0;
  await p.route('**/api/sales/*/complete', async (route) => { completes += 1; await route.continue(); });
  let pre = null, armed = false, stale = false, reads = 0;
  await p.route('**/api/sales/*', async (route) => {
    const req = route.request(), u = req.url();
    if (req.method() === 'GET' && /\/api\/sales\/[^/?]+$/.test(u)) {
      reads += 1;
      if (armed && !stale && pre) {
        stale = true;
        await new Promise((r) => setTimeout(r, 2500));        // the reload is slow, as it is on a busy till
        return route.fulfill({ status: 200, contentType: 'application/json', body: pre });
      }
      const r = await route.fetch();
      let body = ''; try { body = await r.text(); } catch { /* not json */ }
      if (!armed && body) pre = body;                         // the invoice before the price moved
      return route.fulfill({ response: r, body });
    }
    await route.continue();
  });
  const due = () => p.evaluate(() => (document.querySelector('.sum.due b')?.textContent || '').replace(/\s+/g, ''));
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  const before = await due();
  fs.writeFileSync(dir + '/ready', '1');
  for (let i = 0; i < 200 && !fs.existsSync(dir + '/go'); i++) await p.waitForTimeout(50);
  armed = true;
  await p.keyboard.press('F9');                                  // refused: the price moved behind the screen
  await p.waitForSelector('#posDone[aria-busy]', { timeout: 10000 });
  const atPress = await p.evaluate(() => ({ busy: !!document.querySelector('#posDone[aria-busy]'),
                                            disabled: !!document.querySelector('#posDone')?.disabled }));
  await p.keyboard.press('F9');                                  // the cashier presses again, at once
  await p.waitForFunction(() => (document.querySelector('.sum.due b')?.textContent || '').replace(/\s+/g, '') === '44.00',
                          null, { timeout: 20000 }).catch(() => { /* read below and reported */ });
  let seen = -1;
  for (let i = 0; i < 40 && completes !== seen; i++) { seen = completes; await p.waitForTimeout(150); }
  const completesAtRest = completes;
  const state = await p.evaluate(() => ({
    due: (document.querySelector('.sum.due b')?.textContent || '').replace(/\s+/g, ''),
    sold: !!document.querySelector('#saleDone'),
    busy: !!document.querySelector('#posDone[aria-busy]'),
    disabled: !!document.querySelector('#posDone')?.disabled,
    toast: (document.querySelector('#toast')?.textContent || '').replace(/\s+/g, ' ').trim(),
  }));
  await p.keyboard.press('F9');                    // the cashier reads the new total, then presses again
  const sold = await p.waitForSelector('#saleDone', { timeout: 15000 }).then(() => true).catch(() => false);
  await p.waitForTimeout(300);
  const panel = await p.evaluate(() => (document.querySelector('#saleDone')?.innerText || '').replace(/\s+/g, ' ').trim());
  console.log(JSON.stringify({ reads, stale, before, atPress, completesAtRest, state, sold, panel }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class SecondPressWhenTheReloadFailed(APICase):
    """The reload after a refusal can come back with the old total; the waiting press must not be replayed onto it."""

    def sold(self):
        r = self.db.one("SELECT total FROM sales WHERE org_id=? AND status='completed'", (self.ctx.org_id,))
        return r["total"] if r else None

    def test_a_reload_with_the_old_total_never_replays_it(self):
        from datetime import date, timedelta
        from decimal import Decimal
        from app.inventory import service as inv
        from app.sales.service import Sales
        _open_shift(self)
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1",
                                        (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("5"))
        sales = Sales(self.db)
        sid = sales.create(self.ctx)
        sales.add_line(self.ctx, sid, self.pan, packs=1)
        batch = b
        flags = self.tmp / "flags2"
        flags.mkdir()

        def behind():
            for _ in range(600):
                if (flags / "ready").exists():
                    with self.db.transaction():
                        self.db.execute("UPDATE batches SET public_price=4400 WHERE org_id=? AND id=?",
                                        (self.ctx.org_id, batch))
                    (flags / "go").write_text("1")
                    return
                time.sleep(0.05)
        # the box is on the invoice when the screen opens: nothing is scanned (a code of no item would stop the first press by itself)
        out = run_node(self, SCRIPT_REFUSAL_NO_RELOAD, "owner", OWNER_PW, str(flags), "", behind=behind)
        # the screen never got the new total, but the server has it: the waiting press must not be replayed at 40.00
        self.assertTrue(out["stale"], out)              # the reload really did come back with the old invoice
        self.assertEqual(out["before"], "40.00", out)
        self.assertTrue(out["atPress"]["busy"], out)          # the second press landed while the till was working
        self.assertEqual(out["completesAtRest"], 1, out)      # no completion was sent at the old total
        self.assertFalse(out["state"]["sold"], out)
        self.assertEqual(out["state"]["due"], "44.00", out)   # the server's total replaced the stale one
        self.assertFalse(out["state"]["busy"], out)
        self.assertFalse(out["state"]["disabled"], out)
        # and the next press sells the total the server has
        self.assertTrue(out["sold"], out)
        self.assertEqual(self.sold(), 4400)
        self.assertIn("44.00", out["panel"])


SCRIPT_SPLIT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  // invoice 100.00 paid 60 card + 40 cash, and the customer hands 50 in cash: the change is 10
  await p.locator('#splitOn').click();
  await p.waitForSelector('#partAdd');
  await p.locator('[data-pa="0"]').fill('40');
  await p.locator('[data-pa="0"]').dispatchEvent('change');
  await p.waitForSelector('#partAdd');
  await p.locator('#partAdd').click();
  await p.waitForSelector('[data-pa="1"]');
  await p.locator('[data-pa="1"]').fill('60');
  await p.locator('[data-pa="1"]').dispatchEvent('change');
  const tender = await p.locator('#payGiven').count();
  if (tender) { await p.locator('#payGiven').fill('50'); await p.locator('#payGiven').dispatchEvent('input'); }
  await p.keyboard.press('F9');
  await p.waitForSelector('#saleDone', { timeout: 15000 });
  await p.waitForTimeout(300);
  const panel = await p.evaluate(() => (document.querySelector('#saleDone')?.innerText || '').replace(/\s+/g, ' ').trim());
  console.log(JSON.stringify({ tender, panel }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class ChangeOnASplitSale(APICase):
    def test_the_change_is_computed_on_the_cash_part_not_the_invoice_total(self):
        _item_with_stock(self, "Split Item", "6221043010407", price=10000)
        _open_shift(self)
        out = run_node(self, SCRIPT_SPLIT, "owner", OWNER_PW, "6221043010407")
        self.assertEqual(out["tender"], 1, out)             # the split screen can record what the customer handed
        self.assertIn("دفع 50.00", out["panel"], out)
        self.assertIn("الباقي 10.00", out["panel"], out)    # 50 handed - 40 due in cash, not 50 - 100


SCRIPT_REPLAY = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  let first = true;
  // the first completion fails for no reason of the invoice's: nothing changed, so the waiting press may be replayed
  await p.route('**/api/sales/*/complete', async (route) => {
    if (first) {
      first = false;
      await new Promise((r) => setTimeout(r, 1500));
      return route.fulfill({ status: 503, contentType: 'application/json',
                             body: JSON.stringify({ error: { code: 'temporary', message: 'تعذّر إتمام البيع الآن — جرّب تاني' } }) });
    }
    await route.continue();
  });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  await p.keyboard.press('F9');                              // fails, the invoice untouched
  await p.waitForTimeout(400);
  await p.keyboard.press('F9');                              // the press that waited
  const sold = await p.waitForSelector('#saleDone', { timeout: 15000 }).then(() => true).catch(() => false);
  await p.waitForTimeout(300);
  const panel = await p.evaluate(() => (document.querySelector('#saleDone')?.innerText || '').replace(/\s+/g, ' ').trim());
  console.log(JSON.stringify({ sold, panel }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class UnchangedInvoiceReplay(APICase):
    def sold(self):
        r = self.db.one("SELECT total FROM sales WHERE org_id=? AND status='completed'", (self.ctx.org_id,))
        return r["total"] if r else None

    def test_a_press_that_waited_through_an_unchanged_invoice_still_sells(self):
        _item_with_stock(self, "Replay Item", "6221043010411")
        _open_shift(self)
        out = run_node(self, SCRIPT_REPLAY, "owner", OWNER_PW, "6221043010411")
        self.assertTrue(out["sold"], out)                  # nothing moved, so the press that waited is honoured
        self.assertEqual(self.sold(), 2500)
        self.assertIn("تم البيع", out["panel"])


SCRIPT_OTHER_DRAFT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  // the first completion is slow, so the second press is made while it is still working (the night of 06/12)
  let completes = 0;
  await p.route('**/api/sales/*/complete', async (route) => {
    completes += 1;
    if (completes === 1) await new Promise((r) => setTimeout(r, 1500));
    await route.continue();
  });
  await p.goto(base + '/#/pos');                    // two open invoices, same item, same total, same version
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  await p.keyboard.press('F9');
  await p.waitForSelector('#posDone[aria-busy]', { timeout: 10000 });
  await p.keyboard.press('F9');                     // the press that waits: it belongs to the first invoice only
  await p.waitForSelector('#saleDone', { timeout: 15000 }).catch(() => {});
  await p.waitForTimeout(4000);                     // time for a wrong replay onto the other invoice to happen
  console.log(JSON.stringify({ completes }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class WaitingPressNeverSellsAnotherDraft(APICase):
    def test_the_press_that_waited_is_dropped_once_its_invoice_is_sold(self):
        from app.sales.service import Sales
        it = _item_with_stock(self, "Other Draft Item", "6221043010413")
        _open_shift(self)
        sales = Sales(self.db)
        for _ in range(2):                                  # the case Codex found (P1 #674)
            sid = sales.create(self.ctx)
            sales.add_line(self.ctx, sid, it, packs=1)
        vers = {r["version"] for r in self.db.all("SELECT version FROM sales WHERE org_id=? AND status='draft'",
                                                   (self.ctx.org_id,))}
        self.assertEqual(len(vers), 1)                      # same version: the replay check alone cannot tell them apart
        out = run_node(self, SCRIPT_OTHER_DRAFT, "owner", OWNER_PW)
        done = self.db.one("SELECT COUNT(*) AS n FROM sales WHERE org_id=? AND status='completed'",
                           (self.ctx.org_id,))["n"]
        self.assertEqual(done, 1, out)                      # one sale sold; the other invoice is untouched
        self.assertEqual(out["completes"], 1, out)


SCRIPT_TAB_SWITCH = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  // the first completion fails for no reason of the invoice's, and the replay's read of the invoice is slow: the
  // cashier moves to the other open invoice inside that read (Codex P1 on #674, second round)
  let completes = 0, slowRead = false;
  await p.route('**/api/sales/*/complete', async (route) => {
    completes += 1;
    if (completes === 1) {
      await new Promise((r) => setTimeout(r, 1200));
      slowRead = true;
      return route.fulfill({ status: 503, contentType: 'application/json',
                             body: JSON.stringify({ error: { code: 'temporary', message: 'تعذّر إتمام البيع الآن — جرّب تاني' } }) });
    }
    await route.continue();
  });
  await p.route('**/api/sales/*', async (route) => {
    const u = route.request().url();
    if (slowRead && route.request().method() === 'GET' && /\/api\/sales\/[^/?]+$/.test(u)) {
      slowRead = false;
      await new Promise((r) => setTimeout(r, 2500));
    }
    await route.continue();
  });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  await p.keyboard.press('F9');
  await p.waitForSelector('#posDone[aria-busy]', { timeout: 10000 });
  await p.keyboard.press('F9');                     // the press that waits, on the first invoice
  await p.waitForSelector('#posDone:not([aria-busy])', { timeout: 10000 });
  await p.waitForTimeout(300);                      // the replay's read of the invoice is under way now
  await p.locator('[data-tab]:not(.on)').first().click();      // the cashier moves to the other invoice
  await p.waitForTimeout(5000);
  console.log(JSON.stringify({ completes }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class WaitingPressNeverFollowsATabSwitch(APICase):
    def test_a_tab_switch_during_the_replay_read_sells_nothing(self):
        from app.sales.service import Sales
        it = _item_with_stock(self, "Tab Switch Item", "6221043010414")
        _open_shift(self)
        sales = Sales(self.db)
        for _ in range(2):
            sid = sales.create(self.ctx)
            sales.add_line(self.ctx, sid, it, packs=1)
        out = run_node(self, SCRIPT_TAB_SWITCH, "owner", OWNER_PW)
        done = self.db.one("SELECT COUNT(*) AS n FROM sales WHERE org_id=? AND status='completed'",
                           (self.ctx.org_id,))["n"]
        self.assertEqual(done, 0, out)                      # the waiting press never landed on the other invoice
        self.assertEqual(out["completes"], 1, out)          # only the first (failed) completion was ever sent


SCRIPT_ADD_FAILS = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  // the invoice already has a line; a second barcode is resolving when F9 is pressed twice, and its addition
  // fails: the till says «لم يتم البيع», and the press that waited must not sell the partial invoice (Codex P1 #674)
  let completes = 0, release;
  const scan = new Promise((resolve) => { release = resolve; });
  p.on('request', (r) => { if (r.url().endsWith('/complete')) completes += 1; });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  await p.route('**/api/items?**', async (r) => { await scan; await r.continue(); });
  await p.route('**/api/sales/*/lines', (r) => r.fulfill({
    status: 409, json: { error: { code: 'insufficient_stock', message: 'Synthetic stock changed' } } }));
  const lookup = p.waitForRequest('**/api/items?**');
  await p.fill('#posQ', code);
  await p.press('#posQ', 'Enter');
  await lookup;
  await p.keyboard.press('F9');
  await p.waitForSelector('#posDone[aria-busy]', { timeout: 10000 });
  await p.keyboard.press('F9');                     // the press that waits
  release();
  await p.waitForFunction(() => (document.querySelector('#toast')?.textContent || '').includes('لم يتم البيع'),
                          null, { timeout: 10000 }).catch(() => {});
  await p.waitForTimeout(4000);                     // time for a wrong replay to sell the partial invoice
  console.log(JSON.stringify({ completes }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class WaitingPressDroppedWhenAnAdditionFails(APICase):
    def test_a_failed_addition_never_lets_the_waiting_press_sell_the_rest(self):
        from app.sales.service import Sales
        it = _item_with_stock(self, "Partial Item", "6221043010415")
        _item_with_stock(self, "Failing Item", "6221043010416")
        _open_shift(self)
        sales = Sales(self.db)
        sid = sales.create(self.ctx)
        sales.add_line(self.ctx, sid, it, packs=1)
        out = run_node(self, SCRIPT_ADD_FAILS, "owner", OWNER_PW, "6221043010416")
        done = self.db.one("SELECT COUNT(*) AS n FROM sales WHERE org_id=? AND status='completed'",
                           (self.ctx.org_id,))["n"]
        self.assertEqual(done, 0, out)                      # the partial invoice was not sold
        self.assertEqual(out["completes"], 0, out)


SCRIPT_EDIT_FAILS = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  // a quantity change is saving when F9 is pressed twice, and the save fails: the invoice is not what the cashier
  // asked for, so the press that waited must not sell it at the old quantity (Codex P1 #674, round 4)
  let completes = 0, release;
  const hold = new Promise((resolve) => { release = resolve; });
  p.on('request', (r) => { if (r.url().endsWith('/complete')) completes += 1; });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('table.cart [data-plus]', { timeout: 10000 });
  await p.route('**/api/sales/*/lines/*', async (r) => {
    if (r.request().method() !== 'PATCH') return r.continue();
    await hold;
    return r.fulfill({ status: 409, json: { error: { code: 'insufficient_stock', message: 'Synthetic stock changed' } } });
  });
  await p.locator('table.cart [data-plus]').first().click();
  await p.keyboard.press('F9');
  await p.waitForSelector('#posDone[aria-busy]', { timeout: 10000 });
  await p.keyboard.press('F9');                     // the press that waits
  release();
  await p.waitForTimeout(5000);                     // time for a wrong replay at the old quantity
  console.log(JSON.stringify({ completes }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class WaitingPressDroppedWhenAnEditFails(APICase):
    def test_a_failed_edit_never_lets_the_waiting_press_sell_the_old_invoice(self):
        from app.sales.service import Sales
        it = _item_with_stock(self, "Edit Item", "6221043010417")
        _open_shift(self)
        sales = Sales(self.db)
        sid = sales.create(self.ctx)
        sales.add_line(self.ctx, sid, it, packs=1)
        out = run_node(self, SCRIPT_EDIT_FAILS, "owner", OWNER_PW)
        done = self.db.one("SELECT COUNT(*) AS n FROM sales WHERE org_id=? AND status='completed'",
                           (self.ctx.org_id,))["n"]
        self.assertEqual(done, 0, out)                      # nothing sold at the quantity the cashier did not ask for
        self.assertEqual(out["completes"], 0, out)


SCRIPT_SPLIT_LABEL = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  const label = () => p.evaluate(() => (document.querySelector('.pos-tender label')?.textContent || '').replace(/\s+/g, ' ').trim());
  const single = await label();
  await p.locator('#splitOn').click();
  await p.waitForSelector('#partAdd');
  const split = await label();
  console.log(JSON.stringify({ single, split }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class SplitTenderLabel(APICase):
    def test_the_split_box_says_cash_and_the_single_cash_box_does_not(self):
        _item_with_stock(self, "Label Item", "6221043010412", price=10000)
        _open_shift(self)
        out = run_node(self, SCRIPT_SPLIT_LABEL, "owner", OWNER_PW, "6221043010412")
        self.assertIn("كاش", out["split"], out)            # the split box is cash only, and says so
        self.assertNotIn("كاش", out["single"], out)        # the single cash box is unchanged


SCRIPT_DEVICES_HANG = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  // the sale is saved and the device read never answers at all: the panel must say the answer is missing instead of
  // waiting on it for good (a request with no reply used to hang the await, so the 60 s loop never even ran)
  let deviceCalls = 0;
  await p.route('**/devices', () => { deviceCalls += 1; return new Promise(() => {}); });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.keyboard.press('Escape');                      // the first-run tour: out of the way, as a cashier does
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  const t0 = Date.now();
  await p.locator('#posDone').click();
  await p.waitForSelector('#saleDone', { timeout: 15000 });
  const ready = await p.waitForFunction(() => {
    const t = document.querySelector('#saleDoneRcpt')?.textContent || '';
    return t.includes('مفيش معلومات عن الطباعة');
  }, null, { timeout: 16000 }).then(() => true).catch(() => false);
  const at = Date.now() - t0;
  const rcpt = await p.evaluate(() => (document.querySelector('#saleDoneRcpt')?.textContent || '').trim());
  console.log(JSON.stringify({ deviceCalls, ready, at, rcpt }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

@needs_browser
class DeviceReadHangs(APICase):
    def test_a_device_read_that_never_answers_does_not_leave_the_panel_waiting(self):
        _item_with_stock(self, "Device Hang Item", "6221043010419")
        _open_shift(self)
        out = run_node(self, SCRIPT_DEVICES_HANG, "owner", OWNER_PW, "6221043010419")
        self.assertGreaterEqual(out["deviceCalls"], 1, out)                 # the read was really attempted
        self.assertTrue(out["ready"], out)                                  # the line changed on its own
        self.assertIn("مفيش معلومات عن الطباعة", out["rcpt"], out)          # to the honest state
        self.assertNotIn("جاري", out["rcpt"], out)                          # not «… جاري تجهيز الإيصال» for good
        self.assertLess(out["at"], 20000, out)                              # and it gave up inside its own budget


SCRIPT_DEVICES_SLOW = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  // a device answer that takes six seconds is an answer: the panel must show what it says, not the missing-answer line
  await p.route('**/devices', async (route) => {
    await new Promise((r) => setTimeout(r, 6000));
    const r = await route.fetch();
    let j = {}; try { j = await r.json(); } catch { /* not json */ }
    if (j && j.devices) j.devices = { ...j.devices, receipt: 'sent', drawer: 'sent' };
    await route.fulfill({ response: r, body: JSON.stringify(j) });
  });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.keyboard.press('Escape');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  await p.locator('#posDone').click();
  await p.waitForSelector('#saleDone', { timeout: 15000 });
  const ready = await p.waitForFunction(() => {
    const t = document.querySelector('#saleDoneRcpt')?.textContent || '';
    return t.includes('الإيصال اتبعت للطابعة') || t.includes('مفيش معلومات');
  }, null, { timeout: 20000 }).then(() => true).catch(() => false);
  const rcpt = await p.evaluate(() => (document.querySelector('#saleDoneRcpt')?.textContent || '').trim());
  console.log(JSON.stringify({ ready, rcpt }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class DeviceReadSlowButAnswers(APICase):
    def test_a_slow_device_answer_is_not_cut_by_the_poll_budget(self):
        _item_with_stock(self, "Device Slow Item", "6221043010421")
        _open_shift(self)
        out = run_node(self, SCRIPT_DEVICES_SLOW, "owner", OWNER_PW, "6221043010421")
        self.assertTrue(out["ready"], out)
        self.assertIn("الإيصال اتبعت للطابعة", out["rcpt"], out)   # the printer's own answer, six seconds in
        self.assertNotIn("مفيش معلومات", out["rcpt"], out)         # not treated as a missing answer


SCRIPT_DEVICES_FAIL = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  // the sale is saved, and every device read fails: the panel must not stay on «… جاري تجهيز الإيصال» (Codex P2 #674)
  let calls = 0;
  await p.route('**/devices', (route) => {
    calls += 1;
    return route.fulfill({ status: 500, contentType: 'application/json',
                           body: JSON.stringify({ error: { code: 'internal_error', message: 'Synthetic device failure' } }) });
  });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.keyboard.press('Escape');                      // the first-run tour: out of the way, as a cashier does
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  await p.locator('#posDone').click();
  await p.waitForSelector('#saleDone', { timeout: 15000 });
  const first = await p.evaluate(() => ({
    rcpt: (document.querySelector('#saleDoneRcpt')?.textContent || '').trim(),
    toast: (document.querySelector('#toast')?.textContent || '').trim(),
    panel: (document.querySelector('#saleDone')?.innerText || '').replace(/\s+/g, ' ').trim(),
  }));
  await p.waitForTimeout(6000);                          // the toast is still up; the panel is what the cashier keeps
  const later = await p.evaluate(() => ({
    rcpt: (document.querySelector('#saleDoneRcpt')?.textContent || '').trim(),
    still: !!document.querySelector('#saleDone'),
  }));
  console.log(JSON.stringify({ calls, first, later }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class DeviceReadFails(APICase):
    def test_a_failed_device_read_never_leaves_the_panel_preparing_the_receipt(self):
        _item_with_stock(self, "Device Fail Item", "6221043010418")
        _open_shift(self)
        out = run_node(self, SCRIPT_DEVICES_FAIL, "owner", OWNER_PW, "6221043010418")
        self.assertGreaterEqual(out["calls"], 1, out)                  # the device read was actually attempted
        self.assertIn("تم البيع", out["first"]["panel"], out)          # the sale is saved and the panel says so
        self.assertIn("مفيش معلومات عن الطباعة", out["first"]["rcpt"], out)   # the line says the answer is missing
        self.assertNotIn("جاري", out["first"]["rcpt"], out)            # not «… جاري تجهيز الإيصال» forever
        self.assertIn("غير متاحة", out["first"]["toast"], out)         # and the cashier is told the outcome is unknown
        self.assertTrue(out["later"]["still"], out)                    # the panel is still on the screen
        self.assertIn("مفيش معلومات عن الطباعة", out["later"]["rcpt"], out)   # with the same, true line
        self.assertNotIn("جاري", out["later"]["rcpt"], out)

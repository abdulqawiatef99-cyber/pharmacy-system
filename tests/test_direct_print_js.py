"""Owner 5 Dec: receipts, return slips, shift reports and supplier-return slips print from inside the program,
straight to the receipt printer. The screen code is run in Node with a faked server (no browser needed):
  * printer answers ok  -> toast, no page, no dialog
  * no receipt printer  -> a dialog with the message, a way to open the settings and a secondary «print on a page»;
                           NOTHING opens on its own; the page opens only when that button is pressed
  * printer refused     -> the same dialog with «try again»
  * "browser" chosen on purpose in the settings -> the page prints (the owner's own choice)
Each entry point A1-A12 (the list sent to the owner) is also pinned in the source."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")


def cut(start, end):
    a = JS.index(start)
    return JS[a:JS.index(end, a) + len(end)]


# printInFrame, the PRINT_DOCS table, printDoc, printChoiceDialog and the delegated click handler
CORE = cut("function printInFrame(url) {", "\n});\n")
OFFER = cut("const checkoutPrinted = new Set();", "\n}\nasync function showCheckoutDevices")[:-len("async function showCheckoutDevices")]

HARNESS = r"""
const frames = [], toasts = [], dialogs = [], calls = [];
let answer = () => ({});                       // the faked server: (path, opts) -> value, or throws
const location = { hash: "" };
const esc = (x) => String(x);
const fakeDoc = {
  handlers: {},
  body: { appendChild(f) { frames.push(f.src); }, append(d) { dialogs.push(d); } },
  getElementById(id) { return id === "printChoice" ? dialogs.filter((d) => !d.removed).pop() || null : null; },
  createElement(tag) {
    const el = { tag, style: {}, listeners: {}, remove() { this.removed = true; },
      addEventListener(n, f) { this.listeners[n] = f; }, showModal() { this.open = true; this.modal = true; }, show() { this.open = true; this.modal = false; },
      querySelector() { return { focus() {} }; } };
    return el;
  },
  addEventListener(n, f) { this.handlers[n] = f; },
};
const document = fakeDoc;
function toast(m, bad) { toasts.push([m, !!bad]); }
async function api(path, opts = {}) { calls.push([opts.method || "GET", path, opts.body]); return answer(path, opts); }
async function withBusy(btn, fn) { return fn(); }
const press = (dlg, value) => { dlg.returnValue = value; dlg.listeners.close(); };
const fail = (code, message, details) => () => { const e = new Error(message); e.code = code; e.details = details; throw e; };
"""


def run(body):
    if not shutil.which("node"):
        raise unittest.SkipTest("node is not installed")
    code = HARNESS + CORE + "\n" + OFFER + "\n(async () => {\n" + body + "\n})().catch((e) => { console.error(e); process.exit(1); });"
    r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise AssertionError(r.stderr[-2000:])
    return json.loads(r.stdout.strip().splitlines()[-1])


KINDS = [("receipt", "/api/print/receipt/", "/receipt/"), ("return", "/api/print/return-receipt/", "/return-receipt/"),
         ("shift", "/api/print/shift-report/", "/shift-report/"), ("supplier-return", "/api/print/supplier-return/", "/supplier-return/"),
         ("shift-slip", "/api/print/shift-slip/", "/shift-slip/")]


class TestPrintDocPaths(unittest.TestCase):
    def test_a_working_printer_gets_the_job_and_no_page_or_dialog_opens(self):
        for kind, api, page in KINDS:
            out = run(f'const r = await printDoc("{kind}", "X1"); console.log(JSON.stringify({{ r, frames, dialogs: dialogs.length, calls, toasts }}));')
            self.assertEqual(out["r"], "printer", kind)
            self.assertEqual(out["calls"], [["POST", api + "X1", {}]], kind)
            self.assertEqual((out["frames"], out["dialogs"]), ([], 0), kind)
            self.assertTrue(out["toasts"][0][0].startswith("✓ أُرسل"), kind)

    def test_no_printer_asks_and_opens_nothing_until_the_cashier_chooses_a_page(self):
        for kind, api, page in KINDS:
            out = run(f"""
answer = fail("no_printer", "لم تُختر طابعة الإيصال", {{ reason: "not_set", browser_on_purpose: false }});
const r = await printDoc("{kind}", "X1");
const opened = frames.length, d = dialogs[0], html = d.innerHTML;
press(d, "page");
console.log(JSON.stringify({{ r, opened, html, after: frames.slice() }}));""")
            self.assertEqual(out["r"], "asked", kind)
            self.assertEqual(out["opened"], 0, f"{kind}: a page opened on its own")
            self.assertIn("لم تُختر طابعة الإيصال", out["html"])
            self.assertIn('value="settings"', out["html"])               # a way to open the settings
            self.assertIn('value="page"', out["html"])                   # the page is a deliberate, secondary button
            self.assertIn("لم تُفتح أي صفحة", out["html"])
            self.assertEqual(out["after"], [page + "X1"], kind)          # only after pressing it

    def test_settings_button_goes_to_the_program_screen_and_opens_no_page(self):
        out = run("""answer = fail("no_printer", "x", { reason: "not_set" });
await printDoc("receipt", "X1"); press(dialogs[0], "settings");
console.log(JSON.stringify({ hash: location.hash, frames }));""")
        self.assertEqual(out, {"hash": "#/system", "frames": []})

    def test_a_refusing_printer_offers_try_again_and_the_page_never_on_its_own(self):
        out = run("""let n = 0;
answer = () => { if (n++ === 0) return fail("print_failed", "الطابعة لا تستجيب")(); return {}; };
await printDoc("shift", "S9");
const first = { frames: frames.length, html: dialogs[0].innerHTML };
press(dialogs[0], "retry"); await new Promise((r) => setTimeout(r, 5));
console.log(JSON.stringify({ first, calls: calls.length, frames: frames.length, toast: toasts.at(-1) }));""")
        self.assertEqual(out["first"]["frames"], 0)
        self.assertIn('value="retry"', out["first"]["html"])
        self.assertIn("الطابعة لا تستجيب", out["first"]["html"])
        self.assertEqual((out["calls"], out["frames"]), (2, 0))             # the retry reached the printer, still no page
        self.assertTrue(out["toast"][0].startswith("✓ أُرسل"))

    def test_browser_chosen_on_purpose_prints_the_page_without_asking(self):
        for kind, api, page in KINDS:
            out = run(f"""answer = fail("no_printer", "x", {{ reason: "browser", browser_on_purpose: true }});
const r = await printDoc("{kind}", "X1"); console.log(JSON.stringify({{ r, frames, dialogs: dialogs.length }}));""")
            self.assertEqual(out, {"r": "page", "frames": [page + "X1"], "dialogs": 0}, kind)

    def test_other_errors_are_a_red_toast_not_a_page(self):
        # a real refusal (no such return, no permission) is not a printer problem: it stays the red toast, and the
        # print dialog with its «أعد المحاولة» would only fail again
        out = run("""answer = fail("not_found", "المرتجع غير موجود");
const r = await printDoc("return", "nope"); console.log(JSON.stringify({ r, frames, dialogs: dialogs.length, toasts }));""")
        self.assertEqual(out, {"r": "error", "frames": [], "dialogs": 0, "toasts": [["المرتجع غير موجود", True]]})

    def test_an_answer_that_could_not_be_read_is_a_print_that_did_not_happen(self):
        # a close whose print answered with a body the screen could not read: the close stood
        out = run("""answer = () => { const e = new Error("رد غير مفهوم من البرنامج (كود 502)");
  e.code = "unreadable_response"; return Promise.reject(e); };
const r = await printDoc("shift", "S1"); console.log(JSON.stringify({ r, frames, dialogs: dialogs.length, toasts,
  html: dialogs[0]?.innerHTML || "" }));""")
        self.assertEqual((out["r"], out["frames"], out["dialogs"], out["toasts"]), ("asked", [], 1, []))
        self.assertIn("رد غير مفهوم", out["html"])
        self.assertIn('value="retry"', out["html"])

    def test_the_cash_given_reaches_the_printer_for_a_sale_receipt_retry(self):
        out = run("""await printDoc("receipt", "X1", { given: 5000 }); console.log(JSON.stringify(calls));""")
        self.assertEqual(out, [["POST", "/api/print/receipt/X1", {"given": 5000}]])

    def test_buttons_with_data_print_route_to_the_right_paper(self):
        out = run("""const seen = [];
for (const k of ["receipt", "return", "shift", "supplier-return"]) {
  const btn = { dataset: { print: k, id: "I-" + k } };
  fakeDoc.handlers.click({ target: { closest: () => btn }, preventDefault() {} });
}
fakeDoc.handlers.click({ target: { closest: () => null }, preventDefault() {} });     // any other click: nothing
await new Promise((r) => setTimeout(r, 5));
console.log(JSON.stringify(calls.map((c) => c[1])));""")
        self.assertEqual(out, ["/api/print/receipt/I-receipt", "/api/print/return-receipt/I-return",
                               "/api/print/shift-report/I-shift", "/api/print/supplier-return/I-supplier-return"])


class TestCheckoutOffer(unittest.TestCase):
    """A1 and A4: the sale's receipt did not reach a printer."""

    def offer(self, dv, given=0):
        return run(f"""offerReceiptPage("S1", {json.dumps(dv)}, {given});
const d = dialogs[0];
console.log(JSON.stringify({{ frames: frames.slice(), dialogs: dialogs.length, html: d ? d.innerHTML : "" }}));""")

    def test_no_printer_at_checkout_shows_the_message_not_a_page(self):
        out = self.offer({"receipt": "browser", "browser_on_purpose": False, "message": "لم تُختر طابعة الإيصال"}, 5000)
        self.assertEqual((out["frames"], out["dialogs"]), ([], 1))
        self.assertIn("طابعة الإيصال غير مضبوطة", out["html"])
        self.assertIn('value="settings"', out["html"])
        self.assertIn('value="page"', out["html"])

    def test_a_refused_receipt_at_checkout_shows_try_again_not_a_page(self):
        out = self.offer({"receipt": "failed", "message": "الطابعة لا تستجيب"})
        self.assertEqual((out["frames"], out["dialogs"]), ([], 1))
        self.assertIn('value="retry"', out["html"])

    def test_browser_by_choice_prints_the_page_with_the_cash_given(self):
        out = self.offer({"receipt": "browser", "browser_on_purpose": True}, 5000)
        self.assertEqual((out["frames"], out["dialogs"]), (["/receipt/S1?given=5000"], 0))

    def test_sent_or_none_does_nothing_and_a_sale_is_offered_once(self):
        for st in ("sent", "none"):
            out = self.offer({"receipt": st})
            self.assertEqual((out["frames"], out["dialogs"]), ([], 0))
        out = run("""const dv = { receipt: "failed", message: "x" }; offerReceiptPage("S1", dv); offerReceiptPage("S1", dv);
console.log(JSON.stringify({ n: dialogs.length }));""")
        self.assertEqual(out["n"], 1)


class TestEveryEntryPointIsWired(unittest.TestCase):
    """A1-A12 of the owner's list, pinned in the source."""

    def test_no_receipt_like_page_is_linked_or_opened_directly(self):
        for page in ("/receipt/", "/return-receipt/", "/shift-report/", "/supplier-return/"):
            self.assertNotRegex(JS, r'href="' + re.escape(page), page)           # no <a> to a printable page
        self.assertEqual(JS.count("window.open("), 1)                             # only the WhatsApp refill link (not a print)
        self.assertEqual(len(re.findall(r"printInFrame\(", JS)), 10)              # definition, labels, 3 deliberate page uses, 5 of the expired returns' A4 papers
        uses = [m.group(0) for m in re.finditer(r"[^\n]*printInFrame\([^\n]*", JS)]
        self.assertEqual(sum("labels?items" in u for u in uses), 1)               # labels are outside this change
        self.assertEqual(sum("printInFrame(pageUrl)" in u for u in uses), 3)      # on purpose (printDoc, offer) / by the dialog button
        self.assertEqual(sum(bool(re.search(r"printInFrame\(`/(expired-request/|expired-register\?|early-request\?)", u)) for u in uses), 5)      # letters on A4 (decision 715): no receipt printer draws them
        # owner 20/12/2026: the short hand-over slip is no longer a page at all — it prints on the receipt printer
        # like the other papers (the page drew «؟» through the printer's own driver), so nothing opens it directly
        self.assertEqual(sum("shift-slip" in u for u in uses), 0)

    def test_each_entry_point(self):
        pins = {
            "A1 checkout": "offerReceiptPage(sale.id, dv, given);",
            "A2 reprint last": 'try { await printDoc("receipt", last.id); }',
            "A3 settings print last": 'printDoc("receipt", last.id);\n  });\n  $("#lbTest")',
            "A4 exchange": "offerReceiptPage(r.sale_id, dv);",
            "A5 sale detail": 'data-print="receipt" data-id="${esc(s.id)}"',
            "A6 return row": 'data-print="return" data-id="${esc(r.id)}"',
            "A7 after closing a shift": 'printDoc("shift", r.id);',
            "A8 closed shift screen": '<button type="button" class="btn" data-print="shift"',
            "A9 shift history": '<button type="button" class="btn small secondary" data-print="shift"',
            "A10 after a supplier return": 'printDoc("supplier-return", r.id);',
            "A11 supplier return list": '<button type="button" class="btn small secondary" data-print="supplier-return"',
            "A12 supplier return detail": '<button type="button" class="btn secondary" data-print="supplier-return"',
            "A13 hand-over slip (shift screen)": 'withBusy(slip, () => printDoc("shift-slip", slip.dataset.slip, { modal: true }))',
            "A14 hand-over slip (after closing)": 'else printDoc("shift-slip", r.id);',
        }
        for name, pin in pins.items():
            self.assertIn(pin, JS, name)
        self.assertEqual(len(pins), 14)

    def test_the_new_endpoints_are_routed(self):
        app = (Path(__file__).resolve().parent.parent / "app" / "api" / "app.py").read_text(encoding="utf-8")
        for r in ("/api/print/receipt/{id}", "/api/print/return-receipt/{id}", "/api/print/shift-report/{id}",
                  "/api/print/supplier-return/{id}", "/api/print/shift-slip/{id}"):
            self.assertIn(f'Route("{r}"', app)


class TestChoiceDialogBehaviour(unittest.TestCase):
    """The choice dialog must never swallow the next press (test_shift_update2): asked without a press it is a corner
    card, not a modal; asked for a pressed button it is modal; there is only ever one; cancel prints nothing."""

    def test_asked_without_a_press_it_does_not_block_the_screen(self):
        out = run('answer = fail("no_printer", "لا توجد طابعة", {}); await printDoc("shift", "S1");'
                  'console.log(JSON.stringify({ n: dialogs.length, modal: dialogs[0].modal, soft: dialogs[0].className }));')
        self.assertEqual((out["n"], out["modal"], out["soft"]), (1, False, "soft"))

    def test_asked_for_a_pressed_button_it_is_modal(self):
        out = run('answer = fail("no_printer", "لا توجد طابعة", {}); await printDoc("shift", "S1", { modal: true });'
                  'console.log(JSON.stringify({ modal: dialogs[0].modal, soft: dialogs[0].className || "" }));')
        self.assertEqual((out["modal"], out["soft"]), (True, ""))

    def test_a_retry_keeps_the_kind_of_dialog_it_started_with(self):
        out = run('answer = fail("print_failed", "رفضت الطابعة", {}); await printDoc("return", "R1", { modal: true });'
                  'press(dialogs[0], "retry"); await new Promise((r) => setTimeout(r, 20));'
                  'console.log(JSON.stringify({ modals: dialogs.map((d) => d.modal), removed: dialogs[0].removed }));')
        self.assertEqual(out["modals"], [True, True])
        self.assertTrue(out["removed"])

    def test_a_second_ask_replaces_the_first_and_cancel_opens_no_page(self):
        out = run('answer = fail("no_printer", "لا توجد طابعة", {}); await printDoc("shift", "S1"); await printDoc("shift", "S2");'
                  'const first = dialogs[0].removed; press(dialogs[1], "cancel");'
                  'console.log(JSON.stringify({ first, n: dialogs.length, last: dialogs[1].removed, frames }));')
        self.assertEqual((out["first"], out["n"], out["last"], out["frames"]), (True, 2, True, []))


if __name__ == "__main__":
    unittest.main()

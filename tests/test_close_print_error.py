"""An invented shift close: «تم إغلاق الشيفت / ✓ الخزينة مطابقة» on the screen, and a red «خطأ في الاتصال» under it.

The shift had closed and saved. The only request after it is the closing report's print, and the program answered
that failure with a connection error: the server HAD answered, with a status the screen could not read as one of its
own errors. A print that fails is a print that did not happen — the screen now says so, in those words, with the
status it got, and offers the page. It never claims the connection failed, and never lets a red toast sit next to a
close that succeeded. Synthetic data only."""
import unittest

from app.api.app import create_app
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase


class _PrintFails:
    """The real app, except that the closing report's print answers with a failure the screen cannot read as its
    own (a body-less 502, as a proxy or a half-restarted print service returns)."""
    body = b""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/api/print/shift-report/"):
            await send({"type": "http.response.start", "status": 502,
                        "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(self.body)).encode())]})
            await send({"type": "http.response.body", "body": self.body})
            return
        await self.app(scope, receive, send)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/shift');
  await p.waitForSelector('#shClose');
  p.on('dialog', (d) => d.accept());               // the count confirmation before saving
  await p.fill('#shClose [data-d="10000"]', '1');  // 100.00 counted
  await p.click('#shClose button.btn.big');
  await p.waitForSelector('#shNew', { timeout: 8000 });
  const closed = await p.locator('.narrowpanel h1').innerText();
  let toast = '', red = false, dialog = false;
  for (let i = 0; i < 40 && !dialog; i++) {        // the print request settles right after the close
    await p.waitForTimeout(100);
    dialog = await p.locator('#printChoice').count() > 0;
    toast = await p.locator('#toast').innerText();
    red = await p.locator('#toast').getAttribute('class') === 'error';
  }
  const out = { closed, dialog, toast, red,
                dialogText: dialog ? await p.locator('#printChoice').innerText() : '' };
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class PrintFailureAfterAClosedShift(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.call_open = self.c.post("/api/cash/open", json={"opening_cash": 10000},
                                     headers={"X-Requested-With": "pharm"})
        self.assertEqual(self.call_open.status_code, 201, self.call_open.text)
        # The owner's float target for this test is the drawer's own 100.00, so the close leaves the float whole and
        # goes straight through: this test is about a print that fails after a close that succeeded, not about the
        # rule for a short float (that rule has its own tests). Invented amounts.
        target = self.c.post("/api/cash/float-target", json={"target": {"10000": 10000}},
                             headers={"X-Requested-With": "pharm"})
        self.assertEqual(target.status_code, 200, target.text)
        self.app = _PrintFails(self.app)

    def test_the_print_failure_is_a_print_failure_and_the_close_stands(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertIn("تم إغلاق الشيفت", out["closed"])          # the close itself succeeded and said so
        self.assertTrue(out["dialog"], out)                      # the print's own dialog, not a bare toast
        self.assertIn("لم يُطبع", out["dialogText"])
        self.assertNotIn("خطأ في الاتصال", out["toast"])          # the words the owner saw under a closed shift
        self.assertNotIn("خطأ في الاتصال", out["dialogText"])
        self.assertIn("502", out["dialogText"])                  # what actually came back


class PrintErrorWording(unittest.TestCase):
    """The one place the words come from, checked without a browser."""

    def test_the_unreadable_answer_is_not_called_a_connection_error(self):
        from pathlib import Path
        js = Path(__file__).resolve().parent.parent / "app" / "web" / "app.js"
        src = js.read_text(encoding="utf-8")
        api_body = src[src.index("async function api("):src.index("async function withBusy(")]
        code = "\n".join(l for l in api_body.splitlines() if not l.strip().startswith("//"))   # what it says, not what it explains
        self.assertIn("رد غير مفهوم من البرنامج", api_body)
        self.assertNotIn("خطأ في الاتصال", code)
        self.assertIn('"unreadable_response"', api_body)         # the unreadable answer is marked as such
        print_body = src[src.index("async function printDoc("):src.index("function printChoiceDialog(")]
        catch = print_body[print_body.index("} catch (er) {"):]
        self.assertIn('["no_printer", "print_failed", "unreadable_response"].includes(er.code)', catch)
        self.assertIn("printChoiceDialog(", catch)               # those three go to the print dialog
        self.assertIn("toast(er.message, true)", catch)           # a real refusal stays the red toast it was

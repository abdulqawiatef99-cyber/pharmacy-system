"""The owner's rule (07/12) on the shift screen itself: a close below the float needs the confirmation AND the
reason, and a note already written for another reason is no substitute for the confirmation.

The defect this comes from: the cashier typed a note for a counting difference, the float came up short, and the
close went through with no dialog and no confirmation recorded — the note was read as if it were the confirmation.
Now the dialog opens on every close that leaves the next shift short, whatever the note says, and the note is kept
as the reason. Invented amounts and an invented note; the float target is the app's own default."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  await p.goto(base + '/#/shift');
  await p.waitForSelector('#shClose');
  p.on('dialog', (d) => d.accept());                      // the count confirmation before saving
  await p.fill('#shClose [data-d="10000"]', '1');         // 100.00 counted: the float for the next shift is short
  await p.fill('#shClose [name=note]', 'فرق عد');          // a note written for another reason
  await p.click('#shClose button.btn.big');
  await p.waitForSelector('#floatWhy[open]', { timeout: 8000 });
  out.title = await p.locator('#floatWhy h2').innerText();
  out.prefilled = await p.locator('#floatWhy [name=why]').inputValue();
  out.shortLine = await p.locator('#floatWhy p.muted').first().innerText();
  await p.screenshot({ path: '/tmp/floatwhy-dialog.png' });   // the dialog as the cashier sees it, numbers and all
  await p.locator('#floatWhy button[value=ok]').click();
  await p.waitForSelector('#shNew', { timeout: 8000 });
  out.closed = await p.locator('.narrowpanel h1').innerText();
  out.panel = await p.locator('.narrowpanel').innerText();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

NOTE = "فرق عد"


@needs_browser
class FloatShortConfirmationOnTheScreen(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        opened = self.c.post("/api/cash/open", json={"opening_cash": 10000},
                             headers={"X-Requested-With": "pharm"})
        self.assertEqual(opened.status_code, 201, opened.text)

    def test_the_note_typed_for_another_reason_still_gets_the_dialog(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertIn("تأكيد", out["title"])                  # the confirmation, not a second request for words
        self.assertEqual(out["prefilled"], NOTE, out)          # the note that was already written is kept
        self.assertIn("الناقص 1,050.00", out["shortLine"])      # both numbers, not just the word: what is short
        self.assertIn("المطلوب 1,150.00", out["shortLine"])     # and what the next shift needs
        self.assertIn("تم إغلاق الشيفت", out["closed"])
        self.assertIn("الفكة للشيفت الجاي ناقصة", out["panel"])
        shift = self.db.one("SELECT id, close_note, status FROM cash_shifts")
        self.assertEqual(shift["status"], "closed")
        self.assertEqual(shift["close_note"], NOTE)            # the reason on the shift is the note, not a blank
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.float_short'")
        self.assertIn('"ack": true', row["after_json"])        # the confirmation is on the record with the reason
        self.assertIn(NOTE, row["after_json"])

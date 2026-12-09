"""Review closed-report, P2-3: the screen draws no entry form unless the count is known to be open.

A count that was approved or cancelled takes no entries, but its screen still drew the whole entry UI: the search
box, the camera, «التالي الذي لم يُجرد بعد», and the item form with «حفظ» on it, plus «إلغاء الجرد». Saving there
answered «الجرد مغلق», and the screen invited work that could never be saved.

The screen now reads the count's own status with the first page of its list, the page it needs anyway, before it
draws anything. A closed count draws its list and its report only: no form, no «حفظ», no «إلغاء الجرد», and a line
saying the count is closed. A count whose state could not be read is not «open» either (independent review, P2):
that answer used to fall through to the open screen, so a failed read drew the form on a closed count. It now draws
no form, says what went wrong, and offers the read again, and the same open count draws its form once the read
answers. An open count keeps every part it had.

v3: the texts this patch adds are written in the words docs/GLOSSARY.md allows («لا يوجد», «غير», «هذا», «فقط»),
and the English dictionary carries each of them.

Real Chromium, synthetic data only; no pharmacy's own names, amounts or quantities.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, open, approved, cancelled, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  let visit = 0;
  // a full page load per count: the router answers a hash change without reloading, and the previous screen's
  // «تم جرد X من Y» would answer for the next one
  const openScreen = async (sid) => {
    await p.goto(base + '/?n=' + (++visit) + '#/counts/' + sid);
    await p.waitForFunction(() => {
      const el = document.querySelector('#cntProg');
      return el && !el.hidden;
    });
  };
  // what one count's screen draws, once its list has answered
  const look = async (sid) => {
    await openScreen(sid);
    return {
      search: await p.locator('#cntQ').count(),
      cancel: await p.locator('#cntCancel').count(),
      next: await p.locator('#cntNext').count(),
      save: await p.locator('#cntSave').count(),
      notice: await p.locator('section.panel p.badge').first().innerText({ timeout: 2000 }).catch(() => ''),
      rows: await p.locator('#cntList tr[data-ci]').count(),
    };
  };
  out.open = await look(open);
  out.approved = await look(approved);
  out.cancelled = await look(cancelled);
  // an open count still takes an entry: the search finds the item and «حفظ» is drawn
  await openScreen(open);
  await p.locator('#cntQ').fill(code);
  await p.keyboard.press('Enter');
  await p.waitForSelector('#cntSave');
  out.open_save_after_search = await p.locator('#cntSave').count();
  // a row of a closed count's list opens no form either
  await openScreen(approved);
  await p.locator('#cntList tr[data-ci]').first().click();
  await p.waitForTimeout(300);
  out.closed_save_after_row_click = await p.locator('#cntSave').count();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# the same open count, but its first read of the list fails: no answer is not «open»
UNREAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, open, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  let fail = true;
  await p.route(/\/api\/counts\/[^/]+\/items/, (route) => (fail ? route.abort() : route.continue()));
  await p.goto(base + '/?n=1#/counts/' + open);
  // the screen settles: the read again where the state is unknown, the form where the screen fell through to «open»
  await p.waitForFunction(() => document.querySelector('#cntRetry') || document.querySelector('#cntQ'),
    { timeout: 10000 }).catch(() => {});
  out.unread = {
    search: await p.locator('#cntQ').count(),
    cancel: await p.locator('#cntCancel').count(),
    next: await p.locator('#cntNext').count(),
    save: await p.locator('#cntSave').count(),
    retry: await p.locator('#cntRetry').count(),
    notice: (await p.locator('section.panel p.badge').first().innerText({ timeout: 2000 }).catch(() => '')).replace(/\s+/g, ' ').trim(),
  };
  // the read answers this time: the same open count draws its form and takes an entry
  fail = false;
  if (await p.locator('#cntRetry').count()) {
    await p.locator('#cntRetry').click();
    await p.waitForSelector('#cntQ', { timeout: 10000 });
  }
  out.after_retry = {
    search: await p.locator('#cntQ').count(),
    cancel: await p.locator('#cntCancel').count(),
    next: await p.locator('#cntNext').count(),
    retry: await p.locator('#cntRetry').count(),
  };
  await p.locator('#cntQ').fill(code);
  await p.keyboard.press('Enter');
  await p.waitForSelector('#cntSave');
  out.after_retry_save = await p.locator('#cntSave').count();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


# the screen's first read fails and the read it makes on its own answers: the screen is drawn again from that answer,
# so the line about the count's state, the form and the list are one answer's
SECOND_READ = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, open, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  let n = 0;
  // the first read fails both of its attempts (api retries a GET once), and the read the screen makes on its own answers
  await p.route(/\/api\/counts\/[^/]+\/items/, (route) => (++n <= 2 ? route.abort() : route.continue()));
  await p.goto(base + '/?n=1#/counts/' + open);
  await p.waitForSelector('#cntQ', { timeout: 10000 }).catch(() => {});
  out.requests = n;
  out.search = await p.locator('#cntQ').count();
  out.retry = await p.locator('#cntRetry').count();
  out.cancel = await p.locator('#cntCancel').count();
  out.notice = (await p.locator('section.panel p.badge').first().innerText({ timeout: 2000 }).catch(() => '')).replace(/\s+/g, ' ').trim();
  if (out.search) {
    await p.locator('#cntQ').fill(code);
    await p.keyboard.press('Enter');
    await p.waitForSelector('#cntSave', { timeout: 5000 }).catch(() => {});
    out.save = await p.locator('#cntSave').count();
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Counts(APICase):
    """One pharmacy, one item, and a count over it in each state."""

    def setUp(self):
        super().setUp()
        from app.catalog import service as cat
        from app.inventory.counting import Counting
        self.it = cat.create_item(self.db, self.ctx, {"name_en": "Closed Count Item 20 tab", "public_price": 1000})
        cat.add_barcode(self.db, self.ctx, self.it, "6221043010397")
        self.cnt = Counting(self.db)
        # an approved count: its one item was counted as nothing on the shelf, and it holds no stock, so the
        # approval has no difference to post and no reason to ask for
        self.approved = self.cnt.create(self.ctx, title="جرد معتمد", scope="items", item_ids=[self.it])
        self.cnt.record(self.ctx, self.approved, item_id=self.it, qty=0)
        self.cnt.approve(self.ctx, self.approved)
        self.cancelled = self.cnt.create(self.ctx, title="جرد ملغي", scope="items", item_ids=[self.it])
        self.cnt.cancel(self.ctx, self.cancelled)
        self.opened = self.cnt.create(self.ctx, title="جرد مفتوح", scope="items", item_ids=[self.it])


@needs_browser
class TestClosedCountScreen(Counts):
    def test_a_closed_count_draws_no_form_no_save_and_no_cancel(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, self.opened, self.approved, self.cancelled, "6221043010397")
        # the open count keeps its screen
        self.assertEqual(out["open"]["search"], 1)
        self.assertEqual(out["open"]["cancel"], 1)
        self.assertEqual(out["open"]["next"], 1)
        self.assertEqual(out["open_save_after_search"], 1)
        # a closed count draws no entry form, no «حفظ» and no «إلغاء الجرد», and says it is closed
        for name in ("approved", "cancelled"):
            seen = out[name]
            self.assertEqual(seen["search"], 0, name)
            self.assertEqual(seen["next"], 0, name)
            self.assertEqual(seen["cancel"], 0, name)
            self.assertEqual(seen["save"], 0, name)
            self.assertIn("مقفول", seen["notice"], name)
            self.assertGreater(seen["rows"], 0, name)      # its list is still there to read
        self.assertEqual(out["closed_save_after_row_click"], 0)

    def test_a_read_that_failed_draws_no_form_and_offers_the_read_again(self):
        out = run_node(self, UNREAD, "owner", OWNER_PW, self.opened, "6221043010397")
        # no answer: no form, no «حفظ», no «إلغاء الجرد», and the error with the read again beside it
        self.assertEqual(out["unread"]["search"], 0)
        self.assertEqual(out["unread"]["save"], 0)
        self.assertEqual(out["unread"]["cancel"], 0)
        self.assertEqual(out["unread"]["next"], 0)
        self.assertEqual(out["unread"]["retry"], 1)
        self.assertIn("تعذر قراءة حالة الجرد", out["unread"]["notice"])
        # the same open count draws its form and takes an entry once the read answers
        self.assertEqual(out["after_retry"]["search"], 1)
        self.assertEqual(out["after_retry"]["cancel"], 1)
        self.assertEqual(out["after_retry"]["next"], 1)
        self.assertEqual(out["after_retry"]["retry"], 0)
        self.assertEqual(out["after_retry_save"], 1)

    def test_the_read_the_screen_makes_on_its_own_draws_the_screen_from_its_own_answer(self):
        """Review of v3: the read that failed left the note «حالة الجرد غير معروفة» on the screen, and the second read
        the screen makes for its list could still answer, drawing rows under a note that says the state is unknown
        and no form. The screen is now drawn again from that answer, so the note, the form and the list agree."""
        out = run_node(self, SECOND_READ, "owner", OWNER_PW, self.opened, "6221043010397")
        self.assertEqual(out["requests"], 3, "the failed read (two attempts) and the one the screen makes on its own")
        self.assertEqual(out["search"], 1, "the note about the count's state stayed over a list that had answered")
        self.assertEqual(out["retry"], 0)
        self.assertNotIn("تعذر قراءة حالة الجرد", out["notice"])
        self.assertEqual(out["cancel"], 1)
        self.assertEqual(out["save"], 1, "the count drawn from that answer takes no entry")


I18N_PROBE = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const ctx = { window: {} }; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const dict = ctx.window.I18N_EN;
const cut = (a, b) => js.slice(js.indexOf(a), js.indexOf(b));
const code = cut("const AR = /", "const SKIP = new Set");
const setup = js.slice(js.indexOf("    const dict = window.I18N_EN || {};"), js.indexOf("  I18N.on = true; h.lang"));
const prog = `const I18N = { on: true, map: null, re: null };\n${code}\nfunction init(window){\n${setup.replace(/^\s*}\s*$/m, "")}\n}\ninit(window);\nglobalThis.trString = trString;`;
const c2 = { window: { I18N_EN: dict } }; vm.createContext(c2);
vm.runInContext(prog, c2);
console.log(JSON.stringify({ out: c2.trString(process.argv[3]) }));
"""


class TestTheNewTextsFollowTheGlossary(unittest.TestCase):
    """Owner 09/12: every text this patch adds is written in the words docs/GLOSSARY.md allows, and the English
    dictionary carries it. The list is the one tests/test_rejection_messages.py enforces on the screens' own words."""

    # the texts this patch adds to the screen, exactly as they are drawn
    SCREEN = [
        "هذا الجرد معتمد ومقفول. الشاشة للعرض فقط، ولا يوجد تسجيل ولا إلغاء.",
        "هذا الجرد ملغي ومقفول. الشاشة للعرض فقط، ولا يوجد تسجيل ولا إلغاء.",
        "الجرد مقفول: لا يوجد تسجيل فيه",
        "حالة الجرد غير معروفة: اضغط «إعادة المحاولة»",
        "إعادة المحاولة",
    ]
    def test_no_added_text_carries_a_banned_word(self):
        from tests.test_rejection_messages import banned_hits
        bad = {text: banned_hits(text) for text in self.SCREEN if banned_hits(text)}
        assert not bad, f"banned words in the texts this patch adds: {bad}"

    def test_each_added_text_is_drawn_and_has_its_english(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertEqual([t for t in self.SCREEN if t not in js], [], "a text this patch draws is not on the screen")
        self.assertEqual([t for t in self.SCREEN if f'"{t}":' not in en], [], "a text has no English key")

    def test_the_failed_reads_line_is_english_in_english_mode(self):
        """The reason after the colon is a sentence of its own, so the line as it is drawn must come out English, not
        a translated tail under an Arabic head. Independent review of v3: the key written with a «0» in it never
        matched the text at run time, so the head stayed Arabic on the English screen."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")
        line = "تعذر قراءة حالة الجرد: لا يوجد اتصال بالخادم"
        r = subprocess.run([node, "-e", I18N_PROBE, str(ROOT / "app" / "web" / "app.js"),
                            str(ROOT / "app" / "web" / "i18n-en.js"), line],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        out = json.loads(r.stdout.strip().splitlines()[-1])["out"]
        self.assertEqual(out, "Could not read the count's state: No connection to the server")
        self.assertIsNone(re.search(r"[\u0600-\u06FF]", out or ""), f"the line still carries Arabic: {out}")

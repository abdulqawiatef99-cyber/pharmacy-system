"""The count screen, in real Chromium: an entry's answer that arrives after the cashier moved to another count.

The entry is a POST, and `api()` drops only a GET answer when the screen has moved on (`onThisScreen()`), so a late
answer went on to read COUNT_ITEM — which viewCountSession sets to null on the count it opens — and threw
`Cannot read properties of null (reading 'name_en')` into the red toast while the entry itself was saved. A late
*failure* was worse: `already_counted`, `repeat_add`, `count_reason_required` and `count_big_difference` opened a
confirm or a prompt on the other count's screen, and answering it re-sent the other screen's item and quantity to the
count the cashier had left.

Now save() remembers the screen it was sent from and leaves a late answer alone, success or failure, when the count
in front of the cashier is another one: no toast, no question, no second POST, and the screen untouched. On the count
the cashier stays on, every message and the retry are unchanged.
"""
from app.catalog import service as cat
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid1, sid2, code1, code2] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const dialogs = [];                          // every confirm/prompt the screen opened, and what was answered
  p.on('dialog', (d) => {
    dialogs.push({ type: d.type(), message: d.message() });
    d.accept(d.type() === 'prompt' ? 'سبب واضح' : undefined);
  });
  const posts = [];                            // every entry POST, with the count it went to
  p.on('request', (r) => {
    if (r.method() === 'POST' && r.url().includes('/entries')) posts.push({ url: r.url(), body: r.postData() });
  });
  const pick = async (code) => {
    await p.locator('#cntQ').fill(code);
    await p.keyboard.press('Enter');
    await p.waitForSelector('#cntQty');
  };
  // the first count's own search field stays until the second one is drawn: typing before that types into the count
  // he is leaving, and the answer is dropped with it. So the move is over when the field is a new one, not the old
  const moveTo = async (sid) => {
    await p.evaluate((id) => { document.querySelector('#cntQ').dataset.left = '1'; location.hash = '#/counts/' + id; }, sid);
    await p.waitForFunction(() => { const q = document.querySelector('#cntQ'); return !!q && !q.dataset.left; });
  };
  const toast = async () => ({
    hidden: await p.locator('#toast').isHidden(),
    cls: await p.evaluate(() => document.querySelector('#toast').className),
    text: await p.evaluate(() => document.querySelector('#toast').textContent),
  });

  // 1. a save whose answer lands after the cashier moved to another count
  await p.goto(base + '/#/counts/' + sid1);
  await p.waitForSelector('#cntQ');
  await pick(code1);
  await p.locator('#cntQty').fill('7');
  // the server answers 1.5 s late, so the cashier is on the second count when the answer arrives
  await p.route('**/api/counts/*/entries', async (route) => {
    await new Promise((r) => setTimeout(r, 1500));
    await route.continue();
  });
  const sent1 = p.waitForRequest((r) => r.url().includes('/entries') && r.method() === 'POST');
  const answered1 = p.waitForResponse((r) => r.url().includes('/entries'));
  await p.locator('#cntQty').press('Enter');
  await sent1;
  await moveTo(sid2);
  out.hash_now = await p.evaluate(() => location.hash);
  out.save_status = (await answered1).status();
  await p.waitForTimeout(800);                 // the late answer is read here
  out.toast = await toast();
  out.cnt_item_after = await p.evaluate(() => document.querySelector('#cntItem').innerHTML.trim());
  out.posts_after_save = posts.length;
  out.dialogs_after_save = dialogs.length;
  await p.unroute('**/api/counts/*/entries');

  // 2. a save the server refuses (a reason is needed above 10,000) whose answer lands after the move: the question
  //    belongs to the count the cashier left, so it must not be asked on the second count's screen, and answering
  //    it must not send the second screen's item and quantity to the first count
  await p.goto(base + '/#/counts/' + sid1);
  await p.waitForSelector('#cntQ');
  await pick(code1);
  await p.locator('#cntQty').fill('15000');
  dialogs.length = 0;
  await p.route('**/api/counts/*/entries', async (route) => {
    await new Promise((r) => setTimeout(r, 2500));
    await route.continue();
  });
  const sent2 = p.waitForRequest((r) => r.url().includes('/entries') && r.method() === 'POST');
  const answered2 = p.waitForResponse((r) => r.url().includes('/entries'));
  await p.locator('#cntQty').press('Enter');
  await sent2;
  const posts_before = posts.length;           // only what a late answer adds from here counts
  await moveTo(sid2);
  await pick(code2);                           // the screen the cashier moved to has its own item and quantity
  await p.locator('#cntQty').fill('4');
  out.refused_status = (await answered2).status();
  await p.waitForTimeout(1200);                // the late refusal is read here
  out.refused_dialogs = dialogs.length;
  out.refused_dialog_first = dialogs[0] ? `${dialogs[0].type}: ${dialogs[0].message}` : '';
  out.refused_posts = posts.length - posts_before;
  out.refused_toast = await toast();
  out.refused_item_kept = (await p.evaluate(() => document.querySelector('#cntItem').innerHTML))
    .toLowerCase().includes('second item');
  await p.unroute('**/api/counts/*/entries');

  // 3. the same save on the count the cashier stays on: the green toast and the emptied panel, unchanged
  await p.evaluate(() => { document.querySelector('#toast').hidden = true; });
  await p.locator('#cntQty').fill('3');
  const answered3 = p.waitForResponse((r) => r.url().includes('/entries'));
  await p.locator('#cntQty').press('Enter');
  out.stay_status = (await answered3).status();
  await p.waitForSelector('#cntItem:empty', { state: 'attached' });
  out.stay_toast = await toast();
  out.stay_cnt_item = await p.evaluate(() => document.querySelector('#cntItem').innerHTML.trim());

  // 4. the same refusal on the count the cashier stays on: the reason is asked, and the answer saves the entry
  dialogs.length = 0;
  await pick(code2);
  await p.locator('#cntQty').fill('15000');
  const answered4 = p.waitForResponse((r) => r.url().includes('/entries'));
  await p.locator('#cntQty').press('Enter');
  out.stay_refused_status = (await answered4).status();
  await p.locator('dialog[open] button[value=replace]').click();        // it was counted a moment ago: that is asked first
  await p.waitForSelector('#cntItem:empty', { state: 'attached' });
  out.stay_refused_dialogs = dialogs.length;
  out.stay_refused_dialog_first = dialogs[0] ? `${dialogs[0].type}: ${dialogs[0].message}` : '';
  out.stay_refused_toast = await toast();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestLateEntryAnswer(APICase):
    def test_a_late_answer_after_moving_to_another_count(self):
        it1 = cat.create_item(self.db, self.ctx, {"name_en": "First Item", "public_price": 1000})
        cat.add_barcode(self.db, self.ctx, it1, "6221043010397")
        it2 = cat.create_item(self.db, self.ctx, {"name_en": "Second Item", "public_price": 1000})
        cat.add_barcode(self.db, self.ctx, it2, "6221043010398")
        cnt = Counting(self.db)
        s1 = cnt.create(self.ctx, title="جرد أول", scope="items", item_ids=[it1])
        s2 = cnt.create(self.ctx, title="جرد تاني", scope="items", item_ids=[it2])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, s1, s2, "6221043010397", "6221043010398")

        # 1. the save landed, and the count the cashier moved to was not touched and said nothing about it
        self.assertEqual(out["save_status"], 200)
        self.assertEqual(out["hash_now"], f"#/counts/{s2}")
        self.assertTrue(out["toast"]["hidden"],
                        f"a message was shown for a save that landed: {out['toast']['cls']} {out['toast']['text']}")
        self.assertEqual(out["cnt_item_after"], "")
        self.assertEqual(out["posts_after_save"], 1, "the save was sent more than once")
        self.assertEqual(out["dialogs_after_save"], 0, "a question was asked on another count's screen")

        # 2. the late refusal asked nothing on the other count's screen, sent nothing, and changed nothing
        self.assertEqual(out["refused_status"], 409)
        self.assertEqual(out["refused_dialogs"], 0,
                         f"a question was asked on another count's screen: {out['refused_dialog_first']}")
        self.assertEqual(out["refused_posts"], 0, "a retry was sent to the count the cashier had left")
        self.assertTrue(out["refused_toast"]["hidden"],
                        f"a message was shown for a refusal: {out['refused_toast']['cls']} {out['refused_toast']['text']}")
        self.assertTrue(out["refused_item_kept"], "the other count's screen was cleared")

        # 3. on the count the cashier stays on: the same green toast and the same emptied panel
        self.assertEqual(out["stay_status"], 200)
        self.assertFalse(out["stay_toast"]["hidden"], "the saved entry said nothing on its own count")
        self.assertEqual(out["stay_toast"]["cls"], "")
        self.assertTrue(out["stay_toast"]["text"].startswith("تم:"), out["stay_toast"]["text"])
        self.assertIn("Second Item", out["stay_toast"]["text"])
        self.assertIn("3", out["stay_toast"]["text"])
        self.assertEqual(out["stay_cnt_item"], "")

        # 4. on the count the cashier stays on, the refusal still asks its question and the answer still saves
        self.assertEqual(out["stay_refused_status"], 409)
        self.assertGreaterEqual(out["stay_refused_dialogs"], 1, "the reason was not asked on its own count")
        self.assertTrue(out["stay_refused_dialog_first"].startswith("prompt:"), out["stay_refused_dialog_first"])
        self.assertIn("10,000", out["stay_refused_dialog_first"])
        self.assertFalse(out["stay_refused_toast"]["hidden"])
        self.assertEqual(out["stay_refused_toast"]["cls"], "")
        self.assertTrue(out["stay_refused_toast"]["text"].startswith("تم:"), out["stay_refused_toast"]["text"])

        # the server: the first count holds its own entry only, and nothing the second screen sent
        first = self.db.all("SELECT item_id, qty FROM count_entries WHERE session_id=? AND superseded_by IS NULL", (s1,))
        self.assertEqual([(r["item_id"], r["qty"]) for r in first], [(it1, 7)],
                         "the count the cashier left was written to")
        second = self.db.all("SELECT item_id, qty FROM count_entries WHERE session_id=? AND superseded_by IS NULL", (s2,))
        self.assertEqual([(r["item_id"], r["qty"]) for r in second], [(it2, 15000)])

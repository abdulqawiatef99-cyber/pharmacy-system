"""The count screen, in real Chromium: the cancel button (with its confirm) and the «ملوش رصيد؟ سجّله بتشغيلة» fields."""
from app.db import new_id  # noqa: F401
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid1, sid2, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const dialogs = [];
  p.on('dialog', (d) => { dialogs.push(d.message()); d.accept(); });
  // 1. cancel an open count from its screen
  await p.goto(base + '/#/counts/' + sid1);
  await p.waitForSelector('#cntCancel');
  await p.locator('#cntCancel').click();
  await p.waitForFunction(() => location.hash === '#/counts');
  out.after_cancel_hash = await p.evaluate(() => location.hash);
  out.confirm_texts = dialogs.length;
  // 2. an item with no balance: lot + expiry, three fields and Enter
  await p.goto(base + '/#/counts/' + sid2);
  await p.waitForSelector('#cntQ');
  await p.locator('#cntQ').fill(code);
  await p.keyboard.press('Enter');
  await p.waitForSelector('#cntFound');
  out.found_fields_hidden_before = await p.locator('#cntFoundBox').isHidden();
  await p.locator('#cntFound').click();
  await p.locator('#cntQty').fill('4');
  await p.locator('#cntBatch').fill('ab12');
  await p.locator('#cntExp').fill('1128');
  const [res] = await Promise.all([p.waitForResponse((r) => r.url().endsWith('/entries')), p.keyboard.press('Enter')]);
  out.entry_status = res.status();
  // the same lot once more: its line is one, so the new number replaces it. «أضِفها» there would ask the same question again and again
  await p.waitForSelector('#cntSave', { state: 'detached' });
  await p.locator('#cntQ').fill(code); await p.keyboard.press('Enter');
  await p.waitForSelector('#cntFound'); await p.locator('#cntFound').click();
  for (const [box, typed] of [['#cntQty', '6'], ['#cntBatch', 'ab12'], ['#cntExp', '1128']]) await p.locator(box).fill(typed);
  await p.keyboard.press('Enter'); await p.waitForSelector('dialog[open] .cnt-twice');
  out.again = await p.locator('dialog[open] button').evaluateAll((all) => all.map((x) => x.value));
  await Promise.all([p.waitForResponse((r) => r.url().endsWith('/entries') && r.ok()), p.locator('dialog[open] button[value=replace]').click()]);
  await p.waitForSelector('#cntSave', { state: 'detached' });
  await p.waitForSelector('#cntVar');
  await p.locator('#cntVar').click();
  await p.waitForSelector('#cntVarBox table');
  out.diff_cell = (await p.locator('#cntVarBox tbody tr').first().innerText()).replace(/\s+/g, ' ');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestCountScreen(APICase):
    def test_cancel_button_and_found_item_fields(self):
        from app.catalog import service as cat
        from app.inventory.counting import Counting
        it = cat.create_item(self.db, self.ctx, {"name_en": "Found Item", "public_price": 1000})
        cat.add_barcode(self.db, self.ctx, it, "6221043010397")
        cnt = Counting(self.db)
        s1 = cnt.create(self.ctx, title="للإلغاء")
        s2 = cnt.create(self.ctx, title="للتسجيل", scope="items", item_ids=[it])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, s1, s2, "6221043010397")
        self.assertEqual(out["after_cancel_hash"], "#/counts")
        self.assertEqual(out["confirm_texts"], 1)
        self.assertEqual(self.db.one("SELECT status FROM count_sessions WHERE id=?", (s1,))["status"], "cancelled")
        self.assertTrue(out["found_fields_hidden_before"])
        self.assertEqual(out["entry_status"], 200)
        self.assertEqual(out["again"], ["replace", ""])
        self.assertIn("AB12", out["diff_cell"])
        self.assertIn("11/2028", out["diff_cell"])
        self.assertIn("جديدة", out["diff_cell"])
        self.assertEqual(self.db.one("SELECT status FROM count_sessions WHERE id=?", (s2,))["status"], "open")

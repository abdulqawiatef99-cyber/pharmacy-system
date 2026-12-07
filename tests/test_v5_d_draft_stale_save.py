"""The purchase-plan save is checked against the copy it started from (owner, 05/12): two PCs on one plan, the
second saves, the first saves on top of it and the second's work disappears with nothing on screen to say so.
The save now carries the rev it read, the server refuses an older copy with a plain Arabic refusal, and the screen
says the save did not happen and keeps its own copy. Synthetic data."""
import json

from app.catalog import service as cat
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase, H

ITEM = "Insulin pen"


def draft_body(lines, based_on=None):
    body = {"lines": lines}
    if based_on is not None:
        body["based_on"] = based_on
    return body


class DraftCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sup = self.db.one("SELECT id FROM suppliers WHERE org_id=?", (self.ctx.org_id,))["id"]
        self.item = cat.create_item(self.db, self.ctx, {"name_en": ITEM, "public_price": 20000})

    def put(self, lines, based_on=None):
        return self.c.put("/api/procurement/draft", json=draft_body(lines, based_on), headers=H)

    def draft(self):
        r = self.c.get("/api/procurement/draft", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def one_line(self, packs=2, name=None):
        line = {"packs": packs, "supplier_id": self.sup}
        if name:
            line["supplier_name"] = name
        return {self.item: line}


class TestTheDraftSaveIsCheckedAgainstItsCopy(DraftCase):
    def test_a_save_from_an_older_copy_is_refused_and_the_newer_list_stays(self):
        first = self.put(self.one_line(2))
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["rev"], 1)
        second = self.put({}, based_on=1)                      # the other PC clears the list
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["rev"], 2)
        stale = self.put(self.one_line(5), based_on=1)          # this PC still holds the copy it read before that
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(stale.json()["error"]["code"], "stale_draft", stale.text)
        now = self.draft()
        self.assertEqual(now["lines"], {}, "the older copy overwrote the newer list")
        self.assertEqual(now["rev"], 2)

    def test_the_same_screen_saves_twice_in_a_row(self):
        r1 = self.put(self.one_line(1))
        self.assertEqual(r1.status_code, 200, r1.text)
        r2 = self.put(self.one_line(3), based_on=r1.json()["rev"])
        self.assertEqual(r2.status_code, 200, r2.text)
        r3 = self.put(self.one_line(4), based_on=r2.json()["rev"])
        self.assertEqual(r3.status_code, 200, r3.text)
        now = self.draft()
        self.assertEqual(now["lines"][self.item]["packs"], 4)
        self.assertEqual(now["rev"], 3)

    def test_a_screen_that_sends_no_copy_is_taken_as_before(self):
        self.assertEqual(self.put(self.one_line(1)).status_code, 200)
        self.assertEqual(self.put(self.one_line(2)).status_code, 200)
        self.assertEqual(self.draft()["lines"][self.item]["packs"], 2)

    def test_a_bad_copy_value_is_refused_not_crashed(self):
        self.assertEqual(self.put(self.one_line(1)).status_code, 200)
        r = self.c.put("/api/procurement/draft", json=draft_body(self.one_line(2), "x"), headers=H)
        self.assertEqual(r.status_code, 422, r.text)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, mode] = process.argv.slice(1);
  const b = await chromium.launch();
  const session = async () => {
    const ctx = await b.newContext();
    const p = await ctx.newPage();
    const errs = [];
    p.on('pageerror', (e) => errs.push('pageerror: ' + String(e)));
    await p.goto(base + '/');
    await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
        body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
    p.errs = errs;
    return p;
  };
  const toastText = (p) => p.evaluate(() => {
    const t = document.querySelector('#toast');
    return t && !t.hidden ? t.textContent.trim() : '';
  });
  const openPlan = async (p) => {
    await p.goto(base + '/#/procurement');
    await p.waitForSelector('#prOrder .prDel', { timeout: 10000 });
    await p.waitForTimeout(400);
  };
  const rename = async (p, name) => {
    await p.fill('#prOrder .prName', name);
    await p.dispatchEvent('#prOrder .prName', 'change');     // the supplier-name box saves the list with it
  };
  const out = {};
  if (mode === 'two') {
    const p1 = await session(); await openPlan(p1);
    const p2 = await session(); await openPlan(p2);          // both read the same copy of the plan
    await p2.click('#prOrder .prDel');                       // the other PC clears the list
    await p2.waitForTimeout(1600);
    out.p2Toast = await toastText(p2);
    await rename(p1, 'اسم من الجهاز الأول');                  // this PC saves the copy it read before that
    await p1.waitForTimeout(2200);
    out.p1Toast = await toastText(p1);
    out.p1Order = await p1.evaluate(() => (document.querySelector('#prOrder')?.innerText || '').trim());
    out.errs = [...p1.errs, ...p2.errs];
  } else if (mode === 'recover') {
    const p1 = await session(); await openPlan(p1);
    const p2 = await session(); await openPlan(p2);
    await rename(p2, 'اسم الجهاز التاني');                   // the other PC saves first
    await p2.waitForTimeout(1600);
    await p1.click('#prOrder .prDel');                       // this PC's copy is now out of date: refused
    await p1.waitForTimeout(1800);
    out.p1Toast = await toastText(p1);
    out.noticeShown = await p1.evaluate(() => !!document.querySelector('#prTakeServer'));
    out.noticeText = await p1.evaluate(() => (document.querySelector('#prStale')?.innerText || '').trim());
    await p1.click('#prTakeServer');                         // the person takes the server's list
    await p1.waitForTimeout(1200);
    out.noticeGone = await p1.evaluate(() => !document.querySelector('#prTakeServer'));
    out.orderAfterTake = await p1.evaluate(() => (document.querySelector('#prOrder')?.innerText || '').trim());
    out.takenName = await p1.inputValue('#prOrder .prName');   // the server's copy carries the other PC's name
    await rename(p1, 'اسم الجهاز الأول');                    // and from there the screen saves again
    await p1.waitForTimeout(1800);
    out.p1Toast2 = await toastText(p1);
    out.errs = [...p1.errs, ...p2.errs];
  } else {
    const p1 = await session(); await openPlan(p1);
    await rename(p1, 'الاسم الأول');
    await p1.waitForTimeout(1600);
    await rename(p1, 'الاسم التاني');                         // the same screen saves twice in a row
    await p1.waitForTimeout(1600);
    out.p1Toast = await toastText(p1);
    out.p1Order = await p1.evaluate(() => (document.querySelector('#prOrder')?.innerText || '').trim());
    out.errs = p1.errs;
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTwoPcsOnOnePlan(DraftCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.put(self.one_line(2)).status_code, 200)     # the plan both PCs will open

    def test_the_other_pcs_work_is_not_silently_overwritten(self):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, "two")
        self.assertEqual(got["errs"], [], got)
        now = self.draft()
        self.assertEqual(now["lines"], {}, "the first PC's older copy overwrote the clear made on the other PC: "
                         + json.dumps(got, ensure_ascii=False))
        self.assertIn("نسخة أحدث", got["p1Toast"],
                      "the save was refused and the screen did not say so: " + json.dumps(got, ensure_ascii=False))
        self.assertIn(ITEM.upper(), got["p1Order"].upper(),
                      "the screen dropped its own unsaved copy instead of keeping it: " + json.dumps(got, ensure_ascii=False))

    def test_the_person_can_take_the_servers_list_and_the_screen_saves_again(self):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, "recover")
        self.assertEqual(got["errs"], [], got)
        self.assertIn("نسخة أحدث", got["p1Toast"],
                      "the save was refused and the screen did not say so: " + json.dumps(got, ensure_ascii=False))
        self.assertTrue(got["noticeShown"], "the refusal left no way out on the screen: "
                        + json.dumps(got, ensure_ascii=False))
        self.assertTrue(got["noticeGone"], "the way out stayed on the screen after the server's list was taken: "
                        + json.dumps(got, ensure_ascii=False))
        self.assertIn(ITEM.upper(), got["orderAfterTake"].upper(),
                      "the screen did not show the server's list: " + json.dumps(got, ensure_ascii=False))
        self.assertEqual(got["takenName"], "اسم الجهاز التاني",
                         "the screen did not show the server's list: " + json.dumps(got, ensure_ascii=False))
        now = self.draft()
        self.assertEqual(now["rev"], 3, "the save after taking the server's list did not land: "
                         + json.dumps(got, ensure_ascii=False))
        self.assertEqual(now["lines"][self.item]["supplier_name"], "اسم الجهاز الأول",
                         "the save after taking the server's list did not land: "
                         + json.dumps(got, ensure_ascii=False))

    def test_one_screen_saving_twice_in_a_row_is_not_a_conflict(self):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, "one")
        self.assertEqual(got["errs"], [], got)
        now = self.draft()
        self.assertEqual(now["lines"][self.item]["supplier_name"], "الاسم التاني",
                         "the second save of one screen did not land: " + json.dumps(got, ensure_ascii=False))
        self.assertNotIn("نسخة أحدث", got["p1Toast"],
                         "one screen saving twice in a row was refused as a conflict: " + json.dumps(got, ensure_ascii=False))

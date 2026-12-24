"""Plan item 9, Instinct's reviewers on dc36ff45 (P1 and P2): the claim screen shows the line «مبيعات من مخزن المستشفى
اتدفعت عند الكاشير: حق المستشفى», the owner alone switches it there, and both Excel files carry it, so the summary's
parts add up to its total. Real Chromium; synthetic sales.

The period: a hospital-store invoice of 2 units at 20.00 (cost 12.00 each) paid in cash at the counter, and one strip
from the pharmacy's stock (20.00, cost 15.00) on the hospital's account. Off: the claim is 17.50 and the screen warns
that the hospital's 32.00 is not counted. On: 17.50 - 32.00 = -14.50, a credit in the hospital's favor.
"""
from datetime import timedelta

from app.core import people
from app.core.clock import local_day_bounds, local_today
from app.reports import hikma_claim as hk
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_estock_history import PW
from tests.test_money_wiring import WiringCase

TITLE = "مبيعات من مخزن المستشفى اتدفعت عند الكاشير: حق المستشفى"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, from, to, toggle] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({width: 1366, height: 900});
  const sent = [];                     // the sheets each Excel button sends; the file itself is not needed here
  await p.route('**/api/export/xlsx', (r) => r.fulfill({status: 200, contentType: 'application/octet-stream', body: 'x'}));
  await p.goto(base + '/#/hikma-claim');
  await p.locator('#hkLine p').first().waitFor();
  const dmy = iso => iso.split('-').reverse().join('/');
  const show = async () => {
    await p.locator('#hkGo:not([disabled])').waitFor();
    await p.locator('#hkF').fill(dmy(from));
    await p.locator('#hkT').fill(dmy(to));
    const report = p.waitForResponse(r => r.url().includes('/api/reports/hikma-claim?') && r.url().includes(`from=${from}&to=${to}`));
    await p.locator('#hkGo').click();
    const res = await report;
    if (!res.ok()) throw Error(await res.text());
    await p.locator('#hkGo:not([disabled])').waitFor();
    await p.locator('#hkOut .totals').waitFor();
    return await res.json();
  };
  const out = {};
  const r0 = await show();
  out.off = { line: await p.locator('#hkLine').innerText(), buttons: await p.locator('#hkLineTog').count(),
              warnings: await p.locator('#hkOut p.t-warn').allTextContents(), due: r0.due };
  if (toggle === 'yes') {
    const put = p.waitForResponse(r => r.url().endsWith('/api/settings/hikma-claim/counter-line') && r.request().method() === 'PUT');
    await p.locator('#hkLineTog').click();                      // every claim is counted by it: the first press only asks
    out.asked = await p.locator('#hkLineTog').innerText();
    await p.waitForTimeout(400); out.stillOff = await p.evaluate(async () => (await (await fetch('/api/settings/hikma-claim/counter-line')).json()).counter_store_line);
    await p.locator('#hkLineTog').click();
    const answer = await put;
    if (!answer.ok()) throw Error(await answer.text());
    await p.locator('#hkLine p.t-ok').waitFor();
    const r1 = await show();
    out.on = { line: await p.locator('#hkLine').innerText(), headings: await p.locator('#hkOut h2').allTextContents(),
               deducted: await p.locator('#hkOut p').filter({hasText: 'يُخصم: حق المستشفى'}).locator('b').allTextContents(),
               credit: await p.locator('#hkOut p').filter({hasText: 'رصيد لصالح المستشفى'}).locator('b').allTextContents(),
               due: r1.due, parts: [r1.pharmacy.due, r1.hospital.due, r1.previous_returns.due, r1.counter_store.due,
                                    r1.counter_store.back] };
    for (const id of ['#hkXH', '#hkXI']) {
      const [req] = await Promise.all([p.waitForRequest(r => r.url().endsWith('/api/export/xlsx')), p.locator(id).click()]);
      sent.push(req.postDataJSON());
    }
    out.files = sent.map(f => f.sheets.map(s => ({ name: s.name, rows: s.rows, total: s.total || null })));
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestCounterLineOnTheScreen(WiringCase):
    def setUp(self):
        super().setUp()
        self.end = local_today().replace(day=1) - timedelta(days=1)
        self.start = self.end.replace(day=1)
        self.cust = self.call("POST", "/api/customers", 201,
                              json={"name": "Synthetic Hikma counter", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", self.cust)
        self.item = self._item()
        lot = self.stock(self.item, 10, "12", batch="HOSP-1")
        cash = self.sell(self.item, payments=[{"method": "cash", "amount": 4000}], customer=self.cust, units=2)
        credit = self.sell(self.pan, payments=[{"method": "credit", "amount": 2000}], customer=self.cust, units=1)
        with self.db.transaction():
            for sale in (cash, credit):
                self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (local_day_bounds(self.start)[0],
                                                                               sale["id"]))
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (lot,))

    def _item(self):
        from app.catalog import service as cat
        return cat.create_item(self.db, self.ctx, {"name_en": "Synthetic hospital vial", "pack_size": 1,
                                                   "public_price": 2000})

    def show(self, user="owner", pw=OWNER_PW, toggle=False):
        return run_node(self, SCRIPT, user, pw, self.start.isoformat(), self.end.isoformat(), "yes" if toggle else "no")

    def test_the_owner_turns_it_on_and_the_parts_add_up(self):
        out = self.show(toggle=True)
        off = out["off"]
        self.assertIn("مقفول", off["line"])
        self.assertIn("قبل ما تشغّله", off["line"])
        self.assertEqual((off["buttons"], off["due"]), (1, 1750))
        self.assertTrue(any("مش محسوب في المطالبة" in w and "32.00" in w for w in off["warnings"]), off["warnings"])
        self.assertIn("متأكد", out["asked"])
        self.assertIs(out["stillOff"], False)
        on = out["on"]
        self.assertIn("شغال", on["line"])
        self.assertIn(TITLE, on["headings"])
        self.assertEqual((on["deducted"], on["credit"], on["due"]), (["32.00"], ["14.50"], -1450))
        self.assertEqual(on["parts"], [1750, 0, 0, 3200, 0])
        self.assertTrue(hk.counter_line_on(self.db, self.ctx.org_id))
        hospital, internal = out["files"]
        for f in (hospital, internal):
            summary = next(s for s in f if s["name"] == "الملخص")["rows"]
            names = [r[0] for r in summary]
            k = names.index("إجمالي مستحقات الفترة")
            self.assertEqual(sum(r[1] for r in summary[:k]), summary[k][1], summary)
            self.assertEqual(summary[k][1], -1450)
        self.assertIn(["يُخصم: " + TITLE, -3200], next(s for s in internal if s["name"] == "الملخص")["rows"])
        # the same 32.00 in the hospital's own words: what was paid for its goods, less what dispensing them comes to
        self.assertEqual([r for r in next(s for s in hospital if s["name"] == "الملخص")["rows"] if "صرفها" in r[0] or "دُفع" in r[0]],
                         [["يُخصم: أدوية من مخزن المستشفى دُفع ثمنها في الصيدلية", -4000], ["مقابل صرفها", 800]])
        sheet = {name: next(s for s in f if s["name"] == name) for f, name in ((hospital, "مدفوع في الصيدلية"),
                                                                              (internal, "حق المستشفى عند الكاشير"))}
        self.assertEqual(sheet["مدفوع في الصيدلية"]["total"], ["الإجمالي", None, None, 4000])                 # no cost
        self.assertEqual(sheet["حق المستشفى عند الكاشير"]["total"][:4], ["الإجمالي", None, 4000, 2400])      # the cost

    def test_a_manager_sees_the_state_and_no_switch(self):
        uid = people.add_user(self.db, self.ctx, username="mgr1", full_name="مدير", password=PW, role_code="manager")
        for perm in ("costs.read", "settings.manage"):
            people.set_exception(self.db, self.ctx, uid, perm, "grant")
        out = self.show(user="mgr1", pw=PW)
        self.assertIn("مقفول", out["off"]["line"])
        self.assertNotIn("قبل ما تشغّله", out["off"]["line"])
        self.assertEqual(out["off"]["buttons"], 0)

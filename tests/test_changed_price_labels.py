"""Labels for the items whose price changed (owner's note 58). An approved purchase says which public prices it changed, old
and new, and its label dialog puts those items first; the price changes report shows what is in stock now, and opens the same
dialog for the rows that are chosen. The count is the boxes bought. Nothing here changes a price, a stock or a cost.
Invented data only."""
from dataclasses import replace
from datetime import timedelta

from app.catalog import service as catalog
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.purchasing.service import Purchasing
from app.reports import owner
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

PW = "Staff-Pass-2026"


class LabelCase(APICase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, self.s)
        self.sup = catalog.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")

    def item(self, name, price=None, **kw):
        self.code = getattr(self, "code", 1000) + 1                     # what its label's bars say
        return catalog.create_item(self.db, self.ctx, {"name_en": name, "public_price": price, "code": str(self.code), **kw})

    def draft(self, *lines):
        """One purchase invoice: (item, boxes, bonus, public price) for each line."""
        inv_id = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.update_header(self.ctx, inv_id, {"invoice_no": f"P-{inv_id[-6:]}", "invoice_date": local_today().isoformat()}, None)
        for n, (item, qty, bonus, price) in enumerate(lines):
            self.p.add_line(self.ctx, inv_id, {"item_id": item, "qty": qty, "bonus_qty": bonus, "public_price": price,
                                               "discount_bp": 2000, "batch_no": f"B{n}",
                                               "expiry_date": (local_today() + timedelta(days=700)).isoformat()}, None)
        return inv_id

    def bought(self, *lines, ctx=None):
        return self.p.approve(ctx or self.ctx, self.draft(*lines), None)

    def report(self, ctx=None):
        day = local_today()
        return owner.price_changes(self.db, ctx or self.ctx, (day - timedelta(days=1)).isoformat(), day.isoformat())


class TestWhatAnInvoiceChanged(LabelCase):
    def test_an_approved_invoice_says_the_old_price_and_the_new_one(self):
        up, down, same, new = self.item("Up Tab", 4000), self.item("Down Tab", 3000), self.item("Same Tab", 2000), self.item("New Tab")
        d = self.bought((up, 3, 1, 5000), (down, 1, 0, 2500), (same, 2, 0, 2000), (new, 1, 0, 1000))
        want = {up: {"old": 4000, "new": 5000}, down: {"old": 3000, "new": 2500}}      # a first price changed nothing
        self.assertEqual(d["price_changes"], want)
        catalog.update_item(self.db, self.ctx, up, {"public_price": 6000})
        d = self.p.get(self.ctx, d["invoice"]["id"])                                   # later: what it changed stays, and the
        self.assertEqual(d["price_changes"], want)                                     # price now is on the line's item
        self.assertEqual({l["item_id"]: l["item"]["public_price"] for l in d["lines"]}[up], 6000)

    def test_two_lines_of_one_item_are_one_change(self):
        a, b = self.item("Twice Tab", 4000), self.item("Back Tab", 4000)
        d = self.bought((a, 1, 0, 4500), (a, 1, 0, 5000), (b, 1, 0, 4500), (b, 1, 0, 4000))
        self.assertEqual(d["price_changes"], {a: {"old": 4000, "new": 5000}})          # b came back to its own price

    def test_a_price_that_was_not_applied_and_a_draft_changed_nothing(self):
        people.add_user(self.db, self.ctx, username="pharma1", full_name="P", password=PW, role_code="pharmacist")
        a = self.item("Kept Tab", 4000)
        d = self.bought((a, 1, 0, 5000), ctx=self.login("pharma1", PW))                # he may approve, and not change a price
        self.assertEqual((d["invoice"]["status"], d["price_changes"]), ("approved", {}))
        self.assertEqual(self.p.get(self.ctx, self.p.create_manual(self.ctx, supplier_id=self.sup))["price_changes"], {})


class TestTheReport(LabelCase):
    def test_what_is_in_stock_now_and_the_boxes_the_invoice_brought(self):
        a, b, s = self.item("Report Tab", 4000, pack_size=2), self.item("Hand Tab", 3000), self.item("Visit", 1000, is_service=1)
        self.bought((a, 3, 1, 5000), (a, 2, 0, 5000))
        for i in (b, s):
            catalog.update_item(self.db, self.ctx, i, {"public_price": 3500})
        with self.db.transaction():                                                    # the hospital's lot is not the pharmacy's
            lot = inv.get_or_create_batch(self.db, self.ctx, a, "H", (local_today() + timedelta(days=700)).isoformat(), owner="hospital")
            inv.post_movement(self.db, self.ctx, item_id=a, qty_delta=9, batch_id=lot, movement_type="adjustment")
        r = self.report()
        self.assertTrue(r["see_stock"])
        self.assertEqual({x["item_id"]: (x["old"], x["new"], x["now"], x["boxes"], x["stock"]) for x in r["rows"]},
                         {a: (4000, 5000, 5000, 6, 12), b: (3000, 3500, 3500, None, 0), s: (1000, 3500, 3500, None, None)})

    def test_a_cancelled_invoice_brought_no_boxes(self):
        a = self.item("Gone Tab", 4000)
        d = self.bought((a, 3, 0, 5000))
        self.p.cancel(self.ctx, d["invoice"]["id"], "اتكتبت بالغلط", d["invoice"]["version"])
        self.assertEqual([(x["item_id"], x["boxes"], x["stock"]) for x in self.report()["rows"] if x["source"] == "purchase_invoice"],
                         [(a, None, 0)])

    def test_whoever_may_not_read_the_stock_is_not_told_it(self):
        self.bought((self.item("Quiet Tab", 4000), 3, 0, 5000))
        r = self.report(replace(self.ctx, role_code="manager", permissions=frozenset({"sales.totals", "items.read"})))
        self.assertFalse(r["see_stock"])
        self.assertNotIn("stock", r["rows"][0])


HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, inv] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { asked: [], printed: [] };
  p.on('dialog', async (d) => { out.asked.push(d.message()); await d.accept(); });
  // «اطبع»: what the server was asked to print, and the price on each label of its page
  const print = async () => {
    const page = p.waitForResponse((r) => new URL(r.url()).pathname === '/labels' && !r.url().includes('check=1'));
    await p.click('dialog [data-go="1"]');
    const r = await page;
    out.printed.push(new URL(r.url()).searchParams.get('items'));
    out.prices = (await r.text()).match(/\d+\.\d\d(?= )/g);
    await p.waitForSelector('dialog', { state: 'detached' });
  };
  // the dialog as it is read: a heading, or a row with its name and prices, whether it is ticked, and its count
  const rows = async () => { await p.waitForSelector('dialog .lbl-items'); return p.$$eval('dialog .lbl-items tr', (t) => t.map((r) => [r.innerText.replace(/\s+/g, ' ').trim(),
    ...(r.querySelector('[data-i]') ? [r.querySelector('[data-i]').checked, r.querySelector('[data-n]').value] : [])])); };
  const lang = (l) => p.evaluate(async (l) => { await fetch('/api/me/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: l }) }); }, l);
"""
TAIL = r"""
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

INVOICE = HEAD + r"""
  await p.goto(base + '/#/purchases/' + inv);
  await p.waitForSelector('#approve:not([disabled])');
  await p.evaluate((id) => localStorage.setItem('lblItems', JSON.stringify([id])), process.argv[5]);     // labelled the last time
  await p.click('#approve');
  await p.click('dialog button[value="approve"]');                    // the price of what is on the shelf: kept
  out.after = await rows();
  await p.click('dialog [data-i="0"]');
  await print();
  out.kept = JSON.parse(await p.evaluate(() => localStorage.getItem('lblItems')));
  await p.evaluate(async ([id]) => { await fetch('/api/items/' + id, { method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ public_price: 6000 }) }); }, [process.argv[6]]);
  await lang('en');
  await p.reload();
  await p.click('#invLabels');
  out.later = await rows();
  const tick = await p.locator('dialog [data-i="0"]').boundingBox();
  out.tick = Math.round(tick.width);
""" + TAIL

REPORT = HEAD + r"""
  await p.evaluate(() => { localStorage.setItem('ownerRep', 'prices'); localStorage.setItem('lblItems', '["x"]'); });
  await p.goto(base + '/#/owner-reports'); await p.reload();
  await p.waitForSelector('#orBox tbody tr');
  const cells = (sel) => p.$$eval(sel, (t) => t.map((r) => [...r.children].map((c) => c.innerText.replace(/\s+/g, ' ').trim())));
  out.head = (await cells('#orBox thead tr'))[0];
  out.stock = (await cells('#orBox tbody tr')).map((c) => c[out.head.indexOf('الرصيد')]);
  out.button = await p.locator('#orLabels').count();
  if (out.button) {
    await p.click('#orLabels');                                        // nothing chosen: said, and no dialog
    out.none = await p.locator('#toast').innerText();
    out.open = await p.locator('dialog').count();
    await p.check('#orAll');
    out.all = await p.$$eval('#orBox [data-pick]', (c) => c.every((x) => x.checked));
    await p.click('#orLabels');
    out.rows = await rows();
    await print();
    out.kept = await p.evaluate(() => localStorage.getItem('lblItems'));
    await p.route('**/api/export/xlsx', (r) => { out.sheet = r.request().postDataJSON().sheets[0]; return r.fulfill({ status: 200, body: 'x' }); });
    await p.click('[data-xl="own"]');
    await p.evaluate(() => { window.print = () => {}; });
    await p.click('[data-pv="own"]');
    out.paper = (await cells('#printArea thead tr'))[0];
    out.paperRow = (await cells('#printArea tbody tr'))[0].length;
  }
""" + TAIL

MANY = HEAD + r"""
  await p.evaluate(() => localStorage.setItem('ownerRep', 'prices'));
  await p.goto(base + '/#/owner-reports'); await p.reload();
  await p.check('#orAll');
  await p.click('#orLabels');
  // pressed, and what can be read where it stands: a message behind the dialog is not said
  const press = async () => {
    await p.click('dialog [data-go="1"]');
    return p.evaluate(() => { const m = document.querySelector('dialog [role=alert]'), b = m.getBoundingClientRect();
      return document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2) === m ? m.innerText : ''; });
  };
  out.said = [await press()];
  out.buttons = await p.evaluate(() => { const g = document.querySelector('dialog [data-go="0"]'), b = g.getBoundingClientRect(); return document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2) === g; });
  await p.fill('dialog [data-n="0"]', '400');
  out.said.push(await press());
  await p.click('dialog [data-all="0"]');
  out.quiet = await p.locator('dialog [role=alert]').isHidden();
  out.said.push(await press());
  out.open = await p.locator('dialog').count();
""" + TAIL


@needs_browser
class TestTheScreens(LabelCase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def test_the_dialog_after_an_approval_puts_the_changed_prices_first(self):
        same, up, down = self.item("Same Tab", 2000), self.item("Up Tab", 4000), self.item("Down Tab", 3000)
        with self.db.transaction():                                    # twenty old boxes on the shelf
            inv.post_movement(self.db, self.ctx, item_id=up, qty_delta=20, movement_type="adjustment")
        inv_id = self.draft((same, 2, 0, 2000), (up, 3, 1, 5000), (down, 1, 0, 2500), (same, 1, 0, 2000))
        out = run_node(self, INVOICE, "owner", OWNER_PW, inv_id, same, up)
        self.assertEqual(out["after"], [["أصناف تغيّر سعرها"], ["UP TAB 40.00 ← 50.00", False, "4"],       # bought, not the 24 there
                                        ["DOWN TAB 30.00 ← 25.00", False, "1"],
                                        ["باقي الأصناف"], ["SAME TAB", True, "3"]])      # ticked as before: labelled the last time
        self.assertEqual(out["asked"][-1], "هتطبع 7 ملصق لـ 2 صنف؟")
        self.assertEqual(out["printed"], [f"{up}:4,{same}:3"])
        self.assertEqual(out["prices"], ["50.00"] * 4 + ["20.00"] * 3)
        self.assertEqual(sorted(out["kept"]), sorted([same, up]))
        self.assertEqual(out["later"], [["Items whose price changed"], ["UP TAB 40.00 → 50.00 Price now 60.00", True, "4"],
                                        ["DOWN TAB 30.00 → 25.00", False, "1"], ["The other items"], ["SAME TAB", True, "3"]])
        self.assertGreaterEqual(out["tick"], 20)                       # two prices beside the name never squeeze it
        self.assertEqual(self.db.one("SELECT public_price FROM items WHERE id=?", (up,))[0], 6000)

    def test_the_report_opens_it_for_the_chosen_rows(self):
        a, b, c = self.item("Report Tab", 4000, pack_size=2), self.item("Hand Tab", 3000), self.item("Two Prices", 1000)
        self.bought((c, 1, 0, 1100), (c, 2, 0, 1200))                  # one invoice, two rows of the report, three boxes
        self.bought((a, 3, 1, 4500))
        self.bought((a, 2, 0, 5000))
        catalog.update_item(self.db, self.ctx, b, {"public_price": 3500})
        out = run_node(self, REPORT, "owner", OWNER_PW)
        self.assertEqual(out["head"], ["", "الوقت", "الصنف", "القديم", "الجديد", "التغيير", "الرصيد", "المصدر", "بواسطة"])
        self.assertEqual(out["stock"], ["0", "6 علبة", "6 علبة", "3 وحدة", "3 وحدة"])
        self.assertEqual((out["none"], out["open"], out["all"]), ("اختر صنفًا واحدًا على الأقل", 0, True))
        self.assertEqual(out["rows"], [["HAND TAB 30.00 ← 35.00", True, "1"], ["REPORT TAB 40.00 ← 50.00", True, "6"],
                                       ["TWO PRICES 10.00 ← 12.00", True, "3"]])
        self.assertEqual(out["printed"], [f"{b}:1,{a}:6,{c}:3"])
        self.assertEqual(out["prices"], ["35.00"] + ["50.00"] * 6 + ["12.00"] * 3)       # a label says the price of today
        self.assertEqual(out["kept"], '["x"]')                         # what is ticked for the next invoice is that dialog's own
        self.assertEqual([c["label"] for c in out["sheet"]["columns"]][5], "الرصيد")
        self.assertEqual([r[5] for r in out["sheet"]["rows"]], out["stock"])
        self.assertEqual(out["paper"], out["head"][1:])                # no column of ticks on the paper
        self.assertEqual(out["paperRow"], 8)

    def test_what_one_job_cannot_take_is_said_where_it_is_read(self):
        """The server prints the first 200 items of a job and drops the rest, and the printer takes 500 labels."""
        ids = [self.item(f"Many {n}", 1000) for n in range(201)]
        with self.db.transaction():
            for i in ids:
                catalog.record_price(self.db, self.ctx, i, 1000, 900, "import")
        out = run_node(self, MANY, "owner", OWNER_PW)
        self.assertEqual(out["said"], ["أقصى عدد في المرة 200 صنف؛ المختار 201. اطبع على دفعات",
                                       "أقصى عدد في المرة 500 ملصق؛ المختار 600. قلّل العدد أو اطبع على دفعات",
                                       "اختر صنفًا واحدًا على الأقل"])
        self.assertEqual((out["buttons"], out["quiet"], out["open"], out["asked"], out["printed"]), (True, True, 1, [], []))

    def test_no_button_for_whoever_may_not_print_a_label(self):
        """The server asks for items.read. This manager was refused it, and the stock too."""
        self.bought((self.item("Quiet Tab", 4000), 3, 0, 5000))
        uid = people.add_user(self.db, self.ctx, username="boss1", full_name="M", password=PW, role_code="manager")
        for right in ("items.read", "inventory.read"):
            people.set_exception(self.db, self.ctx, uid, right, "deny")
        out = run_node(self, REPORT, "boss1", PW)
        self.assertEqual((out["button"], out["head"]), (0, ["الوقت", "الصنف", "القديم", "الجديد", "التغيير", "المصدر", "بواسطة"]))

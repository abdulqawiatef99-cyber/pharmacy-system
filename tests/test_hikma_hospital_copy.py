"""The customer's copy of the claim (owner, 23/12/2026): its items with their quantities and prices, what comes off, and
what is asked for. The working of a figure stays in the internal file: not in this one's cells, its sheets' names, its own
name or its properties. The claim's figures are other tests'; here a claim is handed to the screen and the real file is
read. Synthetic items."""
import base64
import io
import json
import re
import zipfile
from datetime import timedelta

from openpyxl import load_workbook

from app.catalog import service as cat
from app.core.clock import local_day_bounds, local_today
from app.reports import hikma_claim as hk
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_money_wiring import WiringCase

# a share, a margin, a cost, a rounding, a rate, the pharmacy's own words for its work, and their English
NEVER = re.compile(r"نصيب|ربح|هامش|مكسب|تكلف|تقريب|يتقرّب|كسور|قروش|\bنص\b|نصف|نسبة|%|داخلي|الكاشير|حق المستشفى|مطابق|ستوك|من غير|"
                   r"cost|profit|margin|share|round|internal|counter", re.I)

SCRIPT = r"""
const { chromium } = require('playwright');
const { readFileSync } = require('fs');
(async () => {
  const [base, user, pw, claims] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = [];
  let claim = null;
  await p.route('**/api/reports/hikma-claim?*', (r) => r.fulfill({ json: claim }));
  await p.route('**/api/reports/hikma-claim/issued*', (r) => r.fulfill({ json: { claims: [] } }));
  for (claim of JSON.parse(claims)) {
    await p.goto('about:blank'); await p.goto(base + '/#/hikma-claim');
    const files = {};
    for (const [name, id] of [['hospital', '#hkXH'], ['internal', '#hkXI']]) {
      await p.locator(id + ':not([disabled])').waitFor();
      const [d] = await Promise.all([p.waitForEvent('download'), p.locator(id).click()]);
      files[name] = [d.suggestedFilename(), readFileSync(await d.path()).toString('base64')];
    }
    files.screen = ['', Buffer.from(await p.evaluate(() => JSON.stringify([...document.querySelectorAll('#hkOut tbody tr')].map((r) => [...r.cells].slice(0, 2).map((c) => c.innerText.trim()))))).toString('base64')];
    out.push(files);
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def line(item, qty, value, cost, gross=None):
    return {"item_id": item, "name": f"Synthetic {item}", "code": None, "qty": qty, "value": value, "gross": value if gross is None else gross, "cost": cost,
            "margin": value - cost, "margin_bp": 2500, "no_cost": item == "D", "below_cost": False}


def part(lines, due):
    value, cost = sum(x["value"] for x in lines), sum(x["cost"] for x in lines)
    return {"lines": lines, "value": value, "cost": cost, "margin": value - cost, "hospital_half": (value - cost) // 2, "due": due}


def claim(**over):
    """A claim as the server answers it: A in boxes of three, B by the strip, C from the hospital's own store."""
    pharmacy = part([line("A", 21, 101850, 71680), line("B", 2, 5933, 4000)], 91732)
    hospital = part([line("C", 2, 48000, 33600)], 7200)
    counter = {"applied": True, "lines": [line("D", 2, 4000, 2400)], "value": 4000, "cost": 2400, "due": 3200, "back": 500,
               "invoices": 1, "settled": []}
    due = 91732 + 7200 - 19747 - 3200 + 500
    return {"branch": "shibin", "title": "مستشفى نور الحكمة – فرع شبين", "from": "2026-12-01", "to": "2026-12-31",
            "pharmacy": pharmacy, "hospital": hospital, "previous_returns": {"rows": [{}, {}], "value": 22700, "cost": 16795, "due": 19747},
            "counter_store": counter, "due": due, "advance": 1000000, "net": due - 1000000, "next_advance": 1000000, "total": due,
            "saved": None, "fingerprint": "x", "invoices": 3, "no_cost_lines": 1, "invoices_list": [], "paid_at_counter": 0,
            "part_paid_at_counter": 0, "payments": [], "gap": None,
            "account": {"debit": 0, "returns": 0, "net": 0, "paid_not_on_account": 0, "matched_bp": 10000},
            "boxes": {"A": {"pack_size": 3, "base_unit_name": "شريط", "pack_unit_name": "pack", "price": 14550},
                      "B": {"pack_size": 3, "base_unit_name": "شريط", "pack_unit_name": "pack", "price": 8900},
                      "C": {"pack_size": 1, "base_unit_name": "أمبول", "pack_unit_name": "pack", "price": None}}, **over}


@needs_browser
class TestTheHospitalsCopy(APICase):
    def files(self, *claims):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, json.dumps(claims))
        return [{k: (name, base64.b64decode(data)) for k, (name, data) in f.items()} for f in got]

    @staticmethod
    def words(name, data):
        """Every text of the file, seen or not (cells, sheets' names, properties): all its parts but the office theme, without
        the tags' own names (<pageMargins>)."""
        z = zipfile.ZipFile(io.BytesIO(data))
        parts = (z.read(n).decode("utf-8") for n in z.namelist() if "/theme/" not in n)
        return "\n".join([name, *(re.sub(r"</?[\w:]+", "<", x) for x in parts)])

    @staticmethod
    def table(data, sheet):
        rows = [[c for c in r if c is not None] for r in load_workbook(io.BytesIO(data))[sheet].iter_rows(values_only=True)]
        return [r for r in rows if r][2:]                                 # under the title and the period

    def test_no_word_of_how_a_figure_was_reached_and_the_lines_add_up(self):
        sold_at_less = {x: dict(claim()["boxes"][x], discounted=True) for x in "AB"}
        credit = claim(pharmacy=part([line("A", 21, 91665, 71680, 101850), line("B", 2, 5868, 4000, 5934)], 91732),
                       boxes={**claim()["boxes"], **sold_at_less},
                       hospital=part([], 0), previous_returns={"rows": [{}], "value": 200000, "cost": 180000, "due": 190000},
                       counter_store=None, due=91732 - 190000, net=91732 - 1190000, total=91732 - 190000)
        full, back = self.files(claim(), credit)
        for f in (full, back):
            self.assertEqual(NEVER.findall(self.words(*f["hospital"])), [])
            self.assertTrue(NEVER.findall(self.words(*f["internal"])))     # the same look finds them where they belong
            self.assertNotIn("creator", zipfile.ZipFile(io.BytesIO(f["hospital"][1])).read("docProps/core.xml").decode())    # no author
        name, data = full["hospital"]
        self.assertEqual(name, "مطالبة مستشفى نور الحكمة – فرع شبين 01-12-2026 - 31-12-2026.xlsx")
        self.assertEqual([c.value for c in load_workbook(io.BytesIO(data))["الملخص"]["A"][:2]],
                         ["صيدلية الاختبار — مطالبة مستشفى نور الحكمة – فرع شبين", "من 01/12/2026 إلى 31/12/2026"])
        self.assertEqual(self.table(data, "أدوية من الصيدلية"), [
            ["الصنف", "الكمية", "سعر العلبة", "الإجمالي"], ["Synthetic A", "7 علبة", 145.5, 1018.5],
            ["Synthetic B", "2 شريط", 89, 59.33], ["الإجمالي", 1077.83]])
        self.assertEqual(self.table(data, "أدوية من مخزن المستشفى"), [
            ["الصنف", "الكمية", "سعر العلبة", "الإجمالي"], ["Synthetic C", "2 أمبول", 480], ["الإجمالي", 480]])
        rows = self.table(data, "الملخص")[1:]
        self.assertEqual(rows, [
            ["أدوية من الصيدلية", 1077.83], ["الخصم", -160.51], ["مقابل صرف أدوية من مخزن المستشفى", 72],
            ["يُخصم: مرتجعات عن مطالبات سابقة", -197.47], ["يُخصم: أدوية من مخزن المستشفى دُفع ثمنها في الصيدلية", -40],
            ["مقابل صرفها", 8], ["يُضاف: مرتجعات من أدوية دُفع ثمنها في الصيدلية", 5],
            ["إجمالي مستحقات الفترة", 764.85], ["يُخصم: الدفعة المقدمة", -10000], ["صافي الفترة", -9235.15],
            ["يُضاف: دفعة الفترة القادمة", 10000], ["إجمالي المطلوب", 764.85]])
        self.assertEqual(round(sum(v for _, v in rows[:7]), 2), rows[7][1])
        for ws in load_workbook(io.BytesIO(data)):                        # a price does not touch the quantity beside it
            self.assertEqual([c.coordinate for r in ws.iter_rows() for c in r
                              if isinstance(c.value, (int, float)) and not c.alignment.indent], [])
        # the pharmacy's own file and the screen say a quantity the same way (they said 21)
        self.assertEqual([r[:2] for r in self.table(full["internal"][1], "مخزن الصيدلية")[1:3]], [["Synthetic A", "7 علبة"], ["Synthetic B", "2 شريط"]])
        shown = json.loads(full["screen"][1])
        for name, qty in (("Synthetic A", "7 علبة"), ("Synthetic B", "2 شريط"), ("Synthetic C", "2 أمبول")):
            self.assertIn([name, qty], [[n.split("\n")[0], q] for n, q in shown])
        # an item sold at a discount: seven boxes at 145.50 are not 916.65 until the discount stands between them. Two strips of 29.67 sold
        # 0.66 less say 0.66, as recorded, and not the 0.65 that two thirds of 89.00 would leave (Codex on 962)
        self.assertEqual(self.table(back["hospital"][1], "أدوية من الصيدلية"), [
            ["الصنف", "الكمية", "سعر العلبة", "خصم الصنف", "الإجمالي"], ["Synthetic A", "7 علبة", 145.5, -101.85, 916.65],
            ["Synthetic B", "2 شريط", 89, -0.66, 58.68], ["الإجمالي", 975.33]])
        # a claim that ends in the hospital's favour is its credit, as the screen says it, never a minus to pay
        self.assertEqual(self.table(back["hospital"][1], "الملخص")[-1], ["رصيد لصالح المستشفى", 982.68])


class TestTheBoxesOfTheCopy(WiringCase):
    def test_what_each_item_was_sold_in_and_the_price_of_its_box(self):
        end = local_today().replace(day=1) - timedelta(days=1)
        cust = self.call("POST", "/api/customers", 201, json={"name": "Synthetic hospital", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", cust)
        box = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic three strips", "pack_size": 3, "base_unit_name": "شريط",
                                                  "public_price": 9000})
        self.stock(box, 60, "20")
        sales = [self.sell(box, payments=[{"method": "credit", "amount": 18000}], customer=cust, units=6)]
        read = lambda: self.call("GET", f"/api/reports/hikma-claim?branch=shibin&from={end.replace(day=1)}&to={end}")

        def inside():
            with self.db.transaction():
                for s in sales:
                    self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (local_day_bounds(end)[0], s["id"]))
        inside()
        r = read()
        self.assertEqual((r["pharmacy"]["lines"][0]["qty"], r["boxes"][box]["pack_size"], r["boxes"][box]["base_unit_name"],
                          r["boxes"][box]["price"]), (6, 3, "شريط", 9000))
        with self.db.transaction():                                       # the box's price changes inside the month
            self.db.execute("UPDATE sale_allocations SET pack_price=9600 WHERE sale_line_id IN"
                            " (SELECT id FROM sale_lines WHERE sale_id=?)", (sales[0]["id"],))
        sales.append(self.sell(box, payments=[{"method": "credit", "amount": 9000}], customer=cust, units=3))
        inside()
        self.assertEqual((read()["boxes"][box]["pack_size"], read()["boxes"][box]["price"]), (3, None))
        self.assertFalse(read()["boxes"][box]["discounted"])
        with self.db.transaction():
            self.db.execute("UPDATE sale_lines SET invoice_share=100 WHERE sale_id=?", (sales[0]["id"],))
        self.assertTrue(read()["boxes"][box]["discounted"])

    def test_a_discount_is_the_one_its_invoices_recorded(self):
        """Codex on 962: the copy worked the discount out again from the box's price, and the loose strips are priced invoice by invoice: two of a box of three at 10.00 are 6.66 on
        each of two invoices, and four together would be 13.33. What was recorded is 0.66 and 0.66; and when a strip comes back, what is left of it."""
        end = local_today().replace(day=1) - timedelta(days=1)
        cust = self.call("POST", "/api/customers", 201, json={"name": "Synthetic hospital", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", cust)
        box = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic at ten", "pack_size": 3, "base_unit_name": "شريط", "public_price": 1000})
        self.stock(box, 60, "2")
        s, day, sold = Sales(self.db), local_day_bounds(end)[0], []
        for _ in range(2):
            sid = s.create(self.ctx, cust)
            d = s.add_line(self.ctx, sid, box, units=2)
            d = s.update_line(self.ctx, sid, d["lines"][0]["id"], discount_amount=66)
            sold.append(s.complete(self.ctx, sid, payments=[{"method": "credit", "amount": d["total"]}]))

        def line():
            with self.db.transaction():
                self.db.execute("UPDATE sales SET completed_at=? WHERE customer_id=?", (day, cust))
                self.db.execute("UPDATE sale_returns SET created_at=?", (day,))
            r = self.call("GET", f"/api/reports/hikma-claim?branch=shibin&from={end.replace(day=1)}&to={end}")
            self.assertTrue(r["boxes"][box]["discounted"])
            return [r["pharmacy"]["lines"][0][k] for k in ("qty", "value", "gross")]
        self.assertEqual(line(), [4, 1200, 1332])
        s.return_items(self.ctx, sold[0]["id"], {sold[0]["lines"][0]["id"]: 1}, refund_method="credit", reason="مرتجع")
        self.assertEqual(line(), [3, 900, 999])

"""Owner's note 18: «اي كمية كبيرة او غير منطقية الباركود ميطبعهاش غير بتأكيد تاني». A large label run, or a count far
above the boxes on the shelf, prints only after a second yes, on every path (the label printer and the browser page).
Synthetic data only."""
import os
import tempfile

from app.catalog import service as cat
from app.core.errors import Conflict
from app.inventory import service as inv
from app.printing import settings as rs
from app.printing.service import confirm_large_labels, print_labels
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H


class LabelRuns(APICase):
    def setUp(self):
        super().setUp()
        cat.add_barcode(self.db, self.ctx, self.pan, "6221043010397")
        with self.db.transaction():          # pack_size 2: 30 whole boxes and an opened one
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=61, movement_type="opening",
                              ref_type="test", ref_id="t")

    def asks(self, wanted, ctx=None, confirmed=False):
        try:
            confirm_large_labels(self.db, ctx or self.ctx, wanted, confirmed)
        except Conflict as e:
            self.assertEqual(e.code, "labels_confirm")
            return e.message
        return None

    def test_which_runs_are_asked_about(self):
        empty = cat.create_item(self.db, self.ctx, {"name_en": "No Stock Item", "public_price": 1000})
        self.assertIsNone(self.asks([(self.pan, 31)]))               # a label a box, the opened one too
        self.assertIsNotNone(self.asks([(self.pan, 32)]))            # more labels than boxes
        self.assertIsNone(self.asks([(empty, 20)]))                  # a small run is never questioned
        self.assertIsNotNone(self.asks([(empty, 21)]))
        self.assertIsNotNone(self.asks([(self.pan, 16), (self.pan, 16)]))      # one item split over two lines
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=2000, movement_type="opening",
                              ref_type="test", ref_id="t2")
        self.assertIsNone(self.asks([(self.pan, 99)]))
        self.assertIsNotNone(self.asks([(self.pan, 100)]))           # large, whatever the shelf holds
        many = [(cat.create_item(self.db, self.ctx, {"name_en": f"Many {i}", "public_price": 1000}), 20) for i in range(10)]
        self.assertIsNone(self.asks(many[:9]))
        self.assertIn("200", self.asks(many))                        # no one line is odd, the whole run is large
        self.assertIsNone(self.asks([(self.pan, 500)], confirmed=True))

    def test_the_question_tells_the_stock_only_to_who_may_read_it(self):
        self.assertIn("31 علبة", self.asks([(self.pan, 40)]))
        ctx = self.ctx
        narrow = type(ctx)(**{**ctx.__dict__, "permissions": frozenset({"items.read"})})
        said = self.asks([(self.pan, 40)], narrow)
        self.assertIn("40 ملصق", said)
        self.assertNotIn("31", said)

    def test_a_hidden_item_is_not_named(self):
        h = cat.create_item(self.db, self.ctx, {"name_en": "Secret Thing", "public_price": 100, "hidden": True})
        ctx = self.ctx
        narrow = type(ctx)(**{**ctx.__dict__, "permissions": frozenset({"items.read"})})
        self.assertIsNone(self.asks([(h, 300)], narrow))             # the print skips it too

    def test_nothing_reaches_the_printer_or_the_log_before_the_second_yes(self):
        rs.save(self.db, self.ctx, {"label_lang": "tspl"})
        audits = lambda: self.db.one("SELECT count(*) n FROM audit_log WHERE action='print.labels'")["n"]
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "job.bin")
            with self.assertRaises(Conflict):
                print_labels(self.db, self.ctx, [(self.pan, 150)], target=f"file:{out}")
            self.assertFalse(os.path.exists(out))
            self.assertEqual(audits(), 0)
            self.assertEqual(print_labels(self.db, self.ctx, [(self.pan, 150)], target=f"file:{out}", confirmed=True)["labels"], 150)
            self.assertTrue(os.path.exists(out))
            self.assertEqual(audits(), 1)

    def test_both_routes_ask(self):
        self.http_login()
        for tail in ("", "&check=1"):
            r = self.c.get(f"/labels?items={self.pan}:150{tail}", headers=H)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "labels_confirm"))
        self.assertEqual(self.c.get(f"/labels?items={self.pan}:150&check=1&confirm=1", headers=H).status_code, 204)
        self.assertEqual(self.c.get(f"/labels?items={self.pan}:150&confirm=1", headers=H).status_code, 200)
        rs.save(self.db, self.ctx, {"label_lang": "tspl"})
        for flag in (None, "yes", 1):                                # only a real true is a yes
            b = {"items": [{"id": self.pan, "count": 150}], **({"confirm": flag} if flag is not None else {})}
            r = self.c.post("/api/print/labels", json=b, headers=H)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "labels_confirm"))
        en = self.c.post("/api/print/labels", json={"items": [{"id": self.pan, "count": 150}]}, headers={**H, "X-UI-Lang": "en"})
        self.assertIn("150", en.json()["error"]["message"])


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { asked: [], pages: [] };
  let yes = false;
  p.on('dialog', async (d) => { out.asked.push(d.message()); if (yes) await d.accept(); else await d.dismiss(); });
  p.on('request', (r) => { const u = r.url(); if (u.includes('/labels?') && !u.includes('check=1')) out.pages.push(u.split('?')[1]); });
  const kept = () => p.evaluate((id) => (JSON.parse(localStorage.getItem('lblCounts') || '{}'))[id] ?? null, item);
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.goto(base + '/#/items/' + item);
  await p.waitForSelector('#lbGo');
  const print = async (n) => { await p.locator('#lbN').fill(String(n)); await p.locator('#lbGo').click(); };
  await print(3);
  await p.waitForFunction((id) => (JSON.parse(localStorage.getItem('lblCounts') || '{}'))[id] === 3, item);
  out.small = [out.asked.length, out.pages.length];
  await print(400);                                    // no
  await p.waitForFunction(() => /لم تُطبع/.test(document.querySelector('#toast').textContent));
  out.no = [out.asked.length, out.pages.length, await kept()];
  yes = true;
  await print(400);                                    // yes
  await p.waitForFunction((id) => (JSON.parse(localStorage.getItem('lblCounts') || '{}'))[id] === 400, item);
  await p.waitForTimeout(300);
  out.yes = [out.asked.length, out.pages.length];
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TheScreenAsksOnce(APICase):
    def test_no_prints_nothing_and_yes_prints_once(self):
        cat.add_barcode(self.db, self.ctx, self.pan, "6221043010397")
        out = run_node(self, SCRIPT, "owner", OWNER_PW, self.pan)
        self.assertEqual(out["small"], [0, 1])
        self.assertEqual(out["no"], [1, 1, 3])                       # asked, nothing printed, 400 not remembered
        self.assertEqual(out["yes"], [2, 2])                         # asked once more, printed once
        self.assertIn("400", out["asked"][0])
        self.assertIn("confirm=1", out["pages"][1])

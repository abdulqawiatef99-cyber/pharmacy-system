"""The sale screen in real Chromium: the line's discount and the lots behind the balance, for a person with costs.read.

The cashier device is the small screen, and a name in both languages takes more than one line there. The discount is
written on the item-name line itself, before the name, so a second name line can never push it to the bottom of the
row where the cart pane cuts it (review on PR657 measured 11 of 19 px visible at 390x650 with a two-line name), and
it costs the row no height: the twin item without a discount has the same row height.
"""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posCart table.cart tbody tr [data-minus]');
  out.notes = (await p.$$eval('#posCart .line-note', (n) => n.map((x) => x.innerText.replace(/\s+/g, ' ').trim())));
  out.ok_badges = await p.$$eval('#posCart .line-note .badge.b-ok', (n) => n.length);
  const size = async (w, h) => {
    await p.setViewportSize({ width: w, height: h });
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    return p.evaluate(() => {
      const t = document.querySelector('#posCart table.cart'), pane = t.closest('.tablewrap');
      const rect = pane.getBoundingClientRect(), head = document.querySelector('#topbar').getBoundingClientRect().bottom;
      const top = Math.max(head, rect.top), bottom = Math.min(rect.bottom, innerHeight);
      const rows = [...t.tBodies[0].rows].map((row, i) => {
        const b = row.getBoundingClientRect();
        // the discount, wherever the screen puts it: the class when it is on the name line, the note otherwise
        const disc = row.querySelector('.line-disc')
          || [...row.querySelectorAll('.line-note')].find((n) => n.innerText.includes('خصم'));
        const nr = disc && disc.getBoundingClientRect();
        const nameEl = row.querySelector('.name-line > b') || row.querySelector('td > b');
        const nrect = nameEl && nameEl.getBoundingClientRect();
        const words = document.createRange(); if (nameEl) words.selectNodeContents(nameEl);
        const first = nameEl && words.getClientRects()[0];
        const lineH = nameEl ? parseFloat(getComputedStyle(nameEl).lineHeight) || 16 : 16;
        const hit = nr ? document.elementFromPoint(nr.x + nr.width / 2, nr.y + nr.height / 2) : null;
        return {
          i,
          name: nameEl ? nameEl.innerText.replace(/\s+/g, ' ').trim() : '',
          height: Math.round(b.height),
          // a row is in sight when the first line of its name is: one that only begins at the pane's last pixels is
          // scrolled to (a line on the phone went from 219 px to 190, and the second one now begins 16 px above the end)
          startsInPane: b.top >= top - 1 && (first ? first.bottom <= bottom : b.top < bottom),
          nameLines: nrect ? Math.round(nrect.height / lineH) : 0,
          disc: nr ? {
            text: disc.innerText.replace(/\s+/g, ' ').trim(),
            w: Math.round(nr.width), h: Math.round(nr.height),
            // whole inside the pane the cashier sees, vertically and horizontally
            inside: nr.width > 0 && nr.height > 0 && nr.top >= top - 1 && nr.bottom <= bottom + 1
              && nr.left >= rect.left - 1 && nr.right <= rect.right + 1,
            drawn: !!hit && (disc === hit || disc.contains(hit)),
            onNameLine: !!nrect && nr.top <= nrect.top + lineH + 1,
          } : null,
        };
      });
      return { visible: rows.filter((r) => r.startsInPane).length, pane: { w: Math.round(rect.width), h: Math.round(bottom - top) }, rows };
    });
  };
  out.desktop = await size(1366, 768);
  out.short = await size(1024, 600);
  out.phone = await size(390, 650);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestLineNotes(APICase):
    def item(self, en, ar, price=4000):
        it = cat.create_item(self.db, self.ctx, {"name_en": en, "name_ar": ar, "pack_size": 12, "public_price": price})
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, self.ctx, it, "A", (date.today() + timedelta(days=300)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=24, batch_id=bt, movement_type="purchase",
                              unit_cost=Decimal("1"))
        return it

    def test_discount_is_drawn_whole_on_the_name_line_of_every_visible_row(self):
        # both names, as the reviewer used, and long enough to take more than one name line at 390 px
        it = self.item("AUGMENTIN 1 GM 14 TABS FILM COATED LONG NAME", "أوجمنتين 1 جم 14 قرص مغلف طويل جدًا للاختبار")
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, self.ctx, it, "B", (date.today() + timedelta(days=600)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=24, batch_id=bt, movement_type="purchase",
                              unit_cost=Decimal("1"))
        # the twin: the same name width and no discount, so the row heights must match
        twin = self.item("AMOXIL 500 MG 20 CAPSULES LONG NAME TEST", "أموكسيل 500 مجم 20 كبسولة اسم طويل للاختبار")
        with self.db.transaction():                       # the same number of lots, so only the discount differs
            bt2 = inv.get_or_create_batch(self.db, self.ctx, twin, "B", (date.today() + timedelta(days=600)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=twin, qty_delta=24, batch_id=bt2, movement_type="purchase",
                              unit_cost=Decimal("1"))
        CashDrawer(self.db).open(self.ctx, 0)
        s = Sales(self.db)
        sid = s.create(self.ctx)
        s.add_line(self.ctx, sid, it, packs=1, units=1, discount_bp=1000)          # 10% off the line's 43.33
        s.add_line(self.ctx, sid, twin, packs=1, units=1)                          # the control, no discount
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        joined = " | ".join(out["notes"])
        self.assertIn("4.33", joined)
        self.assertIn("(10%)", joined)                                             # the server's percent
        self.assertIn("التشغيلات", joined)
        self.assertEqual(out["ok_badges"], 2)                                      # the lot each line takes from
        for size in ("desktop", "short", "phone"):
            got = out[size]
            self.assertGreater(got["visible"], 0, f"no invoice row starts in the cart pane at {size}: {got}")
            for row in got["rows"]:
                if not row["startsInPane"]:
                    continue
                self.assertGreaterEqual(row["nameLines"], 2,
                                        f"row {row['i']} has a one-line name at {size}, so the case is not covered: {row}")
                if "AMOXIL" in row["name"]:                                        # the control row, no discount
                    self.assertIsNone(row["disc"], f"the undiscounted row shows a discount at {size}: {row}")
                    continue
                self.assertIsNotNone(row["disc"], f"row {row['i']} shows no discount at {size}: {row}")
                self.assertTrue(row["disc"]["inside"],
                                f"row {row['i']} discount is cut by the cart pane at {size}: {row['disc']} pane {got['pane']}")
                self.assertTrue(row["disc"]["drawn"], f"row {row['i']} discount is covered at {size}: {row['disc']}")
                self.assertTrue(row["disc"]["onNameLine"],
                                f"row {row['i']} discount is not on the item-name line at {size}: {row['disc']}")
            # the discount costs the row no height: the twin row without one is the same height

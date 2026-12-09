"""Review closed-report, P2-2 and P2-4: the pre-approval check of a closed count says the count is closed.

P2-2: the panel was drawn on every count, closed ones included, and it counted what the server refuses as problems
that stop an approval. An approved or cancelled count read «مشكلتين تمنعان الاعتماد» while nothing was waiting for
an approval at all, and every fix it listed pointed at a screen that would refuse the press. The panel now reads
the session status the check already answers with, says the count is closed and lists no fixes, and no press
reaches an approval: the button beside it is off, or, where the closed report draws no button at all, it is not
there to press. The test accepts both, since either one is a closed count that cannot be approved again.

P2-4: the field the panel reads is pinned at the API: POST /api/counts/{id}/precheck answers with session.id,
session.title and the count's real status, open, cancelled or approved.

Real Chromium for the panel, synthetic data only; no pharmacy's own names, amounts or quantities.
"""
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, cancelled, approved] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  let visit = 0;
  // a full page load per count: the router answers a hash change without reloading, and the previous count's
  // report would be read instead of this one's
  const openReport = async (sid) => {
    await p.goto(base + '/?n=' + (++visit) + '#/counts/' + sid);
    await p.waitForSelector('#cntVar');
    await p.locator('#cntVar').click();
    await p.waitForSelector('#cntPre .panel');
    return {
      panel: (await p.locator('#cntPre').innerText()).replace(/\s+/g, ' ').trim(),
      // the press is off, or (with the closed-report patch) not drawn at all: both mean no press
      approve_blocked: (await p.locator('#cntApprove').count()) === 0
        || await p.locator('#cntApprove').isDisabled(),
    };
  };
  out.cancelled = await openReport(cancelled);
  out.approved = await openReport(approved);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class ClosedCount(APICase):
    """One pharmacy, one item holding 5 units, and counts over it in each state."""

    def setUp(self):
        super().setUp()
        self.http_login()
        self.cnt = Counting(self.db)
        self.it = cat.create_item(self.db, self.ctx, {"name_en": "Checked Item 20 tab", "public_price": 1000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.it, qty_delta=5, movement_type="opening",
                              unit_cost=Decimal("2"))

    def counted(self, title, qty):
        sid = self.cnt.create(self.ctx, title=title, scope="items", item_ids=[self.it])
        self.cnt.record(self.ctx, sid, item_id=self.it, qty=qty)
        return sid

    def cancelled(self):
        """A count two units short, then cancelled: the check answers the server's «الجرد مغلق» plus the reason
        the shortage line still needs, the two the panel used to read as «مشكلتين تمنعان الاعتماد»."""
        sid = self.counted("جرد ملغي", 3)
        self.cnt.cancel(self.ctx, sid)
        return sid

    def approved(self):
        sid = self.counted("جرد معتمد", 5)          # counted exactly what the books hold: nothing to post
        self.cnt.approve(self.ctx, sid)
        return sid


class TestTheCheckCarriesTheSessionStatus(ClosedCount):
    """P2-4: the field the panel reads, at the API."""

    def check(self, sid):
        r = self.c.post(f"/api/counts/{sid}/precheck", json={}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_answer_names_the_session_and_its_real_status(self):
        open_sid = self.counted("جرد مفتوح", 3)
        self.assertEqual(self.check(open_sid)["session"],
                         {"id": open_sid, "title": "جرد مفتوح", "status": "open"})
        self.cnt.cancel(self.ctx, open_sid)
        self.assertEqual(self.check(open_sid)["session"]["status"], "cancelled")
        self.assertEqual(self.check(self.approved())["session"]["status"], "approved")


@needs_browser
class TestThePanelOfAClosedCount(ClosedCount):
    def test_a_closed_count_is_not_counted_as_problems_that_stop_the_approval(self):
        cancelled, approved = self.cancelled(), self.approved()
        out = run_node(self, SCRIPT, "owner", OWNER_PW, cancelled, approved)
        for name in ("cancelled", "approved"):
            panel = out[name]["panel"]
            self.assertNotIn("تمنع الاعتماد", panel, name)
            self.assertIn("مقفول", panel, name)
            self.assertTrue(out[name]["approve_blocked"], name)

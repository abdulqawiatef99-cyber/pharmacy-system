"""Owner 07/12/2026 (ease report, item 19-2), Codex P2 on #694 (v3): the claim screen reads its latest period by
itself when it is opened. On a pharmacy whose branch customer is not picked yet that read is refused, and the refusal
used to arrive as a red toast the moment the link was clicked — the first thing the person saw. The automatic read
says it on the screen, quietly, and «اعرض» still says it loudly when he asks for the report himself.
Real Chromium. Synthetic data only."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  await p.goto(base + '/#/hikma-claim');
  await p.waitForSelector('#hkGo', { timeout: 8000 });
  await p.waitForTimeout(1500);                       // the automatic read has answered by now
  out.toast = await p.evaluate(() => { const t = document.querySelector('#toast'); return { hidden: t.hidden, cls: t.className }; });
  out.quiet = await p.evaluate(() => (document.querySelector('#hkOut')?.innerText || '').trim());
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheClaimOpensQuietly(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()                                # a fresh pharmacy: no branch customer picked yet

    def test_opening_the_claim_does_not_shout(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertTrue(out["toast"]["hidden"])          # no red toast just for opening the screen
        self.assertNotEqual(out["toast"]["cls"], "error")
        self.assertTrue(out["quiet"])                    # the refusal is on the screen, where the report belongs

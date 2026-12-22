"""No press on the top bar may land on the guided tour, and the tour must still point at what it explains.

On a first run the guided tour's bubble sits next to the top bar. When the bar wraps to a second row (a narrower
window, a longer pharmacy or person name) the bubble's ✕ landed on a top-bar control: a real press hit the tour's ✕
instead — Playwright refused it («subtree intercepts pointer events») and test_pos_update2/TestLogoutConfirm failed
depending on the window and on whether the tour had appeared yet. On 1080x720 the ✕ sat inside «حسابي» while the
middle of «حسابي» was clear of it, so a fix that measured only the middle still left the control unpressable.

The bubble now keeps its own buttons — the only part that takes a press, its body is pointer-events: none — off
every control of the top bar a person can actually see (a closed «المزيد» menu's links are in the markup but not on
the screen, and their boxes must not push the bubble around), comparing boxes rather than one point. When the bar
wraps, the bubble goes under the whole bar with its arrow up; on the small windows that moves it down earlier than
before, which is the price of never sitting on a control.

Checked in a real browser on the first-run tour of the home screen at the sizes a pharmacy PC has: no top-bar
control's box touches the tour, a trial press on every control that comes near it lands, and the bubble's place is
pinned step by step. Synthetic data."""
import json

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const BAR = '#topbar a, #topbar button, #topbar summary, #topbar input';
  // what a person can see and press: the closed «المزيد» menu's own links are hidden and must not count
  const look = () => p.evaluate((sel) => {
    const bub = document.querySelector('#tourBub');
    if (!bub) return null;
    const ring = document.querySelector('#tourRing'), bar = document.querySelector('#topbar');
    const k = bub.getBoundingClientRect(), r = ring ? ring.getBoundingClientRect() : null;
    const vis = (x) => (!x.checkVisibility || x.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }))
      && x.getClientRects().length > 0;
    const controls = [];
    [...document.querySelectorAll(sel)].forEach((x, idx) => {
      if (!vis(x)) return;
      const q = x.getBoundingClientRect();
      if (q.width && q.height) controls.push({ idx, id: x.id || (x.textContent || '').trim().slice(0, 14),
                                                l: q.left, t: q.top, r: q.right, b: q.bottom });
    });
    // the target the tour is explaining is the ring it drew around it (the ring is the target, 4px out)
    const target = r ? { l: r.left + 4, t: r.top + 4, r: r.right - 4, b: r.bottom - 4 } : null;
    const btns = [...bub.querySelectorAll('button')].map((x) => {
      const q = x.getBoundingClientRect();
      return { l: q.left, t: q.top, r: q.right, b: q.bottom };
    });
    // a control is in the way when any of the bubble's buttons overlaps its box at all
    const box = controls.filter((c) => btns.some((z) => z.l < c.r && c.l < z.r && z.t < c.b && c.t < z.b));
    return { title: document.querySelector('#tourT')?.textContent, side: bub.dataset.side,
             top: Math.round(k.top), left: Math.round(k.left), w: Math.round(k.width), h: Math.round(k.height),
             barBottom: bar && !bar.hidden ? Math.round(bar.getBoundingClientRect().bottom) : null,
             target, controls, box, near: box.map((c) => c.id) };
  }, BAR);
  const out = [];
  for (const vp of [[1366, 768], [1280, 720], [1200, 720], [1160, 720], [1080, 720], [1024, 700], [900, 640]]) {
    await p.setViewportSize({ width: vp[0], height: vp[1] });
    await p.evaluate(() => localStorage.clear());                 // a first run: the whole tour is still to come
    await p.goto(base + '/#/home'); await p.reload();
    try { await p.waitForSelector('#tourBub', { timeout: 5000 }); } catch { out.push({ vp: vp.join('x'), noTour: true }); continue; }
    for (let i = 0; i < 20; i++) {
      const s = await look();
      if (!s) break;
      // every visible control whose box touches the bubble, plus the ones a person reaches for most: a trial click
      // is what a real press would do, without signing anybody out or opening a menu
      const near = s.controls.filter((c) => s.box.some((z) => z.id === c.id) || ['logout', 'who', 'posQ'].includes(c.id));
      const errs = [];
      for (const c of near) {
        try { await p.locator(BAR).nth(c.idx).click({ trial: true, timeout: 1200 }); }
        catch (e) { errs.push([c.id, String(e).split('\n')[0].slice(0, 160)]); }
      }
      out.push({ vp: vp.join('x'), i, ...s, errs, tried: near.map((c) => c.id) });
      const more = await p.evaluate(() => { const n = document.querySelector('#tourBub [data-tour-go="1"]'); if (!n) return false; n.click(); return true; });
      if (!more) break;
      await p.waitForTimeout(80);
    }
  }
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# steps 7-9 («الشيفت والخزينة», «التقارير», «البرنامج والنسخ الاحتياطي») are entries of the closed «المزيد» menu:
# the tour points at «المزيد» for them, so they sit where step 10 («المزيد» itself) sits. Before 15/12/2026 they were
# pinned at the boxes of links nobody could see (120/210/639), and one more menu entry pushed the last one out of
# the window.
# where the tour sat on 203b3565 (the commit before this fix) on the two sizes a pharmacy PC has where the top bar
# stays one row and nothing is ever in the bubble's way: not a pixel may move there, and the arrow stays
BASE_TOPS = {
    "1366x768": [62, 62, 62, 62, 62, 62, 62, 62, 62, 62, 58, 61, 98],
    # 22/12/2026: the words of the bar stay on one line, so it is 110 px high here and not 116, and the bubble hangs from it
    "1280x720": [122, 122, 62, 62, 62, 62, 62, 62, 62, 62, 58, 114, 106],
}
# the sizes where the bar wraps: the bubble now drops under the bar on the steps where a button of it used to touch
# a control (1200: steps 1-2, 1160: 1-3, 1080/1024/900: 1-6). These are the places this fix puts it; they are pinned
# so a later change cannot slide the tour around on the small windows without a test going red
WRAP_TOPS = {
    "1200x720": [122, 122, 62, 62, 62, 62, 62, 62, 62, 62, 111, 114, 106],
    "1160x720": [128, 128, 128, 62, 62, 62, 62, 62, 62, 62, 114, 117, 109],
    "1080x720": [128, 128, 128, 128, 128, 128, 62, 62, 62, 62, 114, 117, 109],
    "1024x700": [128, 128, 128, 128, 128, 128, 62, 62, 62, 62, 114, 117, 109],
    "900x640": [149, 149, 149, 149, 149, 149, 86, 86, 86, 86, 136, 138, 131],
}


@needs_browser
class TestTourDoesNotSitOnLogout(APICase):
    def test_no_top_bar_control_is_under_the_tour_and_the_arrow_stays(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        dump = json.dumps(out, ensure_ascii=False)
        steps = [s for s in out if "i" in s]
        self.assertGreater(len(steps), 60, "the tour was not shown, so nothing was measured: " + dump)
        # 1) the bug: a top-bar control's box touching one of the tour's buttons, on any size
        covered = [(s["vp"], s["i"] + 1, s["title"], s["near"]) for s in steps if s["near"]]
        self.assertEqual(covered, [], "a button of the tour overlaps a top-bar control, so a press on it can land on the tour: " + dump)
        # 2) and the press itself lands, on every control that comes near the tour — not on «خروج» only
        clicks = [(s["vp"], s["i"] + 1, s["title"], s["errs"]) for s in steps if s["errs"]]
        self.assertEqual(clicks, [], "a press on a top-bar control does not land while the tour is up: " + dump)
        # 3) the bubble keeps its arrow and its place: unmoved on the one-row sizes, pinned on the wrapped ones
        bad = []
        for s in steps:
            want = BASE_TOPS.get(s["vp"], WRAP_TOPS.get(s["vp"]))
            if want is None or s["side"] not in ("up", "down") or abs(s["top"] - want[s["i"]]) > 3:
                bad.append((s["vp"], s["i"] + 1, s["title"], s["side"], s["top"], want and want[s["i"]]))
        self.assertEqual(bad, [], "the bubble is not where it was before the fix, or it lost its arrow: " + dump)

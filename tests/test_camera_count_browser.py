"""A shelf counted by the phone's camera (24/12/2026): the program's one camera, as the purchase invoice uses it. It steps aside while the number is
written, comes back by itself after «حفظ», and at once after a code that is on no item; it goes with its screen. The count had a camera of its own
that closed after every box, with no light, no sound and a coarser picture. A made-up camera and a film of codes; synthetic data only."""
from app.catalog import service as catalog
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase
from tests.test_camera_one_after_another_browser import A, B, UNKNOWN, film

ELSEWHERE = "2991000000047"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, film, count] = process.argv.slice(1);
  const b = await chromium.launch({ args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', '--use-file-for-fake-video-capture=' + film] });
  const p = await (await b.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true })).newPage(), out = { names: [], errors: [] }; p.on('pageerror', (e) => out.errors.push(e.message));
  await p.addInitScript(() => { window.__beeps = []; const make = AudioContext.prototype.createOscillator;
    AudioContext.prototype.createOscillator = function () { const o = make.call(this), start = o.start.bind(o); o.start = (t) => { window.__beeps.push(Math.round(o.frequency.value)); return start(t); }; return o; }; });
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
    const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
  const until = (fn, arg) => p.waitForFunction(fn, arg, { timeout: 45000, polling: 50 }), card = () => { const d = document.querySelector('dialog.scan-dialog'); return !!d && !d.hidden; };
  await p.goto(base + '/#/counts/' + count); await p.reload(); await p.waitForSelector('#cntCam'); await p.waitForTimeout(400); await p.tap('#cntCam'); await until(card);
  for (const qty of ['3', '4']) {
    await until(() => document.querySelector('dialog.scan-dialog')?.hidden && document.querySelector('#cntSave'));
    out.names.push(await p.evaluate(() => document.querySelector('.cnt-form > b').textContent));
    await p.fill('#cntQty', qty); await p.tap('#cntSave'); await until(card);
    if (qty === '3') { await until(() => /ليس على صنف/.test(document.querySelector('#toast').innerText)); await until(card); out.unknown = await p.evaluate(() => [window.__beeps.slice(-3), !!document.querySelector('#cntSave')]);
      // a box of another shelf: refused when it is saved, and the camera is there again for the next one
      await until(() => document.querySelector('dialog.scan-dialog')?.hidden && document.querySelector('#cntSave')); await p.fill('#cntQty', '9'); await p.tap('#cntSave'); await until(() => /خارج نطاق/.test(document.querySelector('#toast').innerText)); await until(card);
      out.outside = await p.evaluate(() => [window.__beeps.slice(-2), !!document.querySelector('#cntSave')]); }
  }
  await p.evaluate(() => { window.__track = document.querySelector('dialog.scan-dialog video').srcObject.getVideoTracks()[0]; location.hash = '#/counts'; });
  await until(() => !document.querySelector('dialog.scan-dialog')); out.track = await p.evaluate(() => window.__track.readyState);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestAShelfByTheCamera(APICase):
    def test_box_after_box(self):
        ids = [catalog.create_item(self.db, self.ctx, {"name_en": n, "pack_size": 1, "public_price": 1000}, barcodes=[c]) for n, c in (("Camera Item One", A), ("Camera Item Two", B))]
        sid = Counting(self.db).create(self.ctx, title="رف", scope="items", item_ids=ids)
        catalog.create_item(self.db, self.ctx, {"name_en": "Camera Item Elsewhere", "pack_size": 1, "public_price": 1000}, barcodes=[ELSEWHERE])      # on no shelf of this count
        path = film(self.tmp / "count.mjpeg", [(None, 20), (A, 120), (None, 45), (UNKNOWN, 120), (None, 45), (ELSEWHERE, 120), (None, 45), (B, 900)])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, path, sid)
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["names"], ["CAMERA ITEM ONE", "CAMERA ITEM TWO"])
        self.assertEqual(out["unknown"], [[1760, 330, 262], False], "a code of no item: two low notes, nothing to write in, and the camera again")
        self.assertEqual(out["outside"], [[330, 262], False], "a box that is not of this count: two low notes, its number gone, and the camera again")
        rows = self.db.all("SELECT i.name_en, e.qty FROM count_entries e JOIN items i ON i.id=e.item_id WHERE e.session_id=? ORDER BY e.qty", (sid,))
        self.assertEqual([tuple(r) for r in rows], [("Camera Item One", 3), ("Camera Item Two", 4)])
        self.assertEqual(out["track"], "ended", "the camera stayed on after he left the screen")

"""The «window only» panel is never a dead end (owner 04/12: «امنعه ع الكومبيوتر»).

The panel's open button can fail: the launcher cannot start a browser window here. The screen says so and hands the
tab back, and the person can sign in. This is the promise that matters most in that panel, so it is measured in a real
browser: a 500 from /api/system/open-window, the panel goes away, and the pharmacist logs in.
"""
import json

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

FALLBACK = r"""
const {chromium} = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('.app-window-only', {timeout: 8000});
  await p.click('#awOpen');
  // the sentence is written after the server answers: read it only once it is there, and fail loudly if it
  // never is (review 21/12: reading at once caught the panel's own hint and called it the fallback sentence)
  await p.waitForFunction(() => (document.querySelector('#awWhy')?.textContent || '').includes('الشباك مافتحش'),
                          {timeout: 10000});
  const why = await p.$eval('#awWhy', (e) => e.textContent.trim());
  let login = false;
  try { await p.waitForSelector('#loginForm', {timeout: 10000}); login = true; } catch (e) {}
  const panelGone = (await p.locator('.app-window-only').count()) === 0;
  let signedIn = false, who = null;
  if (login) {
    await p.fill('#loginForm input[name=username]', user);
    await p.fill('#loginForm input[name=password]', pw);
    await p.click('#loginForm button[type=submit]');
    try { await p.waitForFunction(() => !document.querySelector('#loginForm'), {timeout: 12000}); signedIn = true; } catch (e) {}
    who = await p.$eval('#who', (e) => e.textContent.trim()).catch(() => null);
  }
  console.log(JSON.stringify({why, login, panelGone, signedIn, who, hash: await p.evaluate(() => location.hash)}));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class WindowOnlyButNoWindow:
    """The server says «this PC wants its own window», and refuses to open one (the launcher cannot)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path") if scope.get("type") == "http" else None
        if path == "/api/health":
            body = json.dumps({"ok": True, "app_window_only": True, "schema": "0067"}).encode()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
        if path == "/api/system/open-window":
            await send({"type": "http.response.start", "status": 500,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"detail":"no browser here"}'})
            return
        await self.app(scope, receive, send)


@needs_browser
class TestThePanelIsNeverADeadEnd(APICase):
    def test_a_window_that_cannot_open_hands_the_tab_back(self):
        self.app = WindowOnlyButNoWindow(self.app)
        out = run_node(self, FALLBACK, "owner", OWNER_PW)
        self.assertEqual(out["why"], "الشباك مافتحش على الجهاز ده، فالبرنامج هيكمّل هنا.")
        self.assertTrue(out["login"], "the login screen never came back after the window failed to open")
        self.assertTrue(out["panelGone"], "the panel stayed in front after the window failed to open")
        self.assertTrue(out["signedIn"], "the person could not sign in after the panel handed the tab back")
        self.assertIn("Owner", out["who"] or "")

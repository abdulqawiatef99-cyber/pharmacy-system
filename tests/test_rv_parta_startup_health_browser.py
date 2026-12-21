"""The program's first screen never waits for /api/health (review 21/12, part أ's lane).

Before the fix `start()` awaited `fetch("/api/health")` with no signal and no timer before calling `route()`, so a
health call that never answered left a blank page: no login screen, no message, no further request. The test sleeps
on that endpoint from the server side and proves the login screen appears anyway; a second test proves the
«window only» panel still appears when the server says so.

Third test (review 21/12, round 2): the panel must not lose to a screen that was already on its way. /api/health
answers at once while viewLogin still waits on /api/auth/quick-users; the login must never paint over the panel.
"""
import asyncio
import json

from tests.helpers import needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

LOGIN_SCREEN = r"""
const {chromium} = require('playwright');
(async () => {
  const base = process.argv[1];
  const b = await chromium.launch();
  const p = await b.newPage();
  const t0 = Date.now();
  await p.goto(base + '/');
  let login = false;
  try { await p.waitForSelector('#loginForm', {timeout: 12000}); login = true; } catch (e) {}
  const ms = Date.now() - t0;
  const panel = await p.$eval('.app-window-only', (e) => e.innerText.trim()).catch(() => null);
  console.log(JSON.stringify({login, ms, panel}));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# The ordering that broke it: health answers at once, the login is still waiting for its quick users.
PANEL_VS_LATE_LOGIN = r"""
const {chromium} = require('playwright');
(async () => {
  const base = process.argv[1];
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/');
  let panel = null;
  try { panel = await p.waitForSelector('.app-window-only', {timeout: 6000}); } catch (e) {}
  await p.waitForTimeout(3500);                     // the login's own request answers at 2 s
  const out = {
    panel: panel ? (await panel.innerText()).trim() : null,
    logins: await p.locator('#loginForm').count(),
    openButtonHit: await p.evaluate(() => {
      const btn = document.querySelector('#awOpen');
      if (!btn) return 'no-button';
      const r = btn.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return hit === btn || btn.contains(hit) ? 'button' : (hit ? (hit.id || hit.tagName) : 'nothing');
    }),
  };
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class HealthAs:
    """Answers /api/health itself (after `sleep` seconds, `app_window_only` = only) and can slow other paths."""

    def __init__(self, app, *, sleep: float = 0, only: bool = False, slow: dict | None = None):
        self.app, self.sleep, self.only, self.slow = app, sleep, only, slow or {}

    async def __call__(self, scope, receive, send):
        path = scope.get("path") if scope.get("type") == "http" else None
        if path == "/api/health":
            if self.sleep:
                await asyncio.sleep(self.sleep)
            body = json.dumps({"ok": True, "app_window_only": self.only, "schema": "0067"}).encode()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
        if path in self.slow:
            await asyncio.sleep(self.slow[path])
        await self.app(scope, receive, send)


@needs_browser
class TestFirstScreenDoesNotWaitForHealth(APICase):
    def test_the_login_screen_draws_while_health_never_answers(self):
        """A 60 s sleep on /api/health: the login screen must be there in seconds, not after it."""
        self.app = HealthAs(self.app, sleep=60, only=True)
        out = run_node(self, LOGIN_SCREEN)
        self.assertTrue(out["login"], "the login screen never drew while /api/health hung")
        self.assertLess(out["ms"], 10000)

    def test_the_window_only_panel_still_appears(self):
        """The guard still works: a fast «window only» answer replaces the screen with the panel."""
        self.app = HealthAs(self.app, only=True)
        out = run_node(self, LOGIN_SCREEN)
        self.assertIsNotNone(out["panel"])
        self.assertIn("البرنامج بيفتح في شباكه", out["panel"])

    def test_a_late_login_screen_never_covers_the_panel(self):
        """Health answers while the login is still waiting for its quick users: the panel must win."""
        self.app = HealthAs(self.app, sleep=0.3, only=True, slow={"/api/auth/quick-users": 2.0})
        out = run_node(self, PANEL_VS_LATE_LOGIN)
        self.assertIsNotNone(out["panel"], "the «window only» panel never appeared")
        self.assertEqual(out["logins"], 0, "the login screen drew over the panel after the block")
        self.assertEqual(out["openButtonHit"], "button", "«افتح البرنامج» is not what the person clicks")

"""The program's first screen never waits for /api/health (review 21/12, part أ's lane).

Before the fix `start()` awaited `fetch("/api/health")` with no signal and no timer before calling `route()`, so a
health call that never answered left a blank page: no login screen, no message, no further request. The test sleeps
on that endpoint from the server side and proves the login screen appears anyway; a second test proves the
«window only» panel still appears when the server says so.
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


class HealthAs:
    """Answers /api/health itself: after `sleep` seconds, with `app_window_only` = only."""

    def __init__(self, app, *, sleep: float = 0, only: bool = False):
        self.app, self.sleep, self.only = app, sleep, only

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path") == "/api/health":
            if self.sleep:
                await asyncio.sleep(self.sleep)
            body = json.dumps({"ok": True, "app_window_only": self.only, "schema": "0067"}).encode()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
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

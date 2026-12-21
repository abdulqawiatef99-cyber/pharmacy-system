"""E-Stock scaffold: personal opt-in without changing other appearance preferences."""
from unittest.mock import patch

from starlette.testclient import TestClient

from app.core import accounts, people
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H


class TestEstockAppearancePrefs(APICase):
    def save(self, client, **changes):
        r = client.put("/api/me/prefs", json=changes, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_default_select_preserve_other_values_and_reset(self):
        self.http_login()
        defaults = self.c.get("/api/me").json()["prefs"]
        self.assertEqual((defaults["theme"], defaults.get("estock_preview")), ("light", "off"))
        other = self.save(self.c, theme="contrast", accent="#1f4e8c", font="xl", density="comfortable",
                          lang="en", names="ar", help="off", logout_confirm="off", emoji="off")
        expected = {**other, "estock_preview": "on"}
        self.assertEqual(self.save(self.c, estock_preview="on"), expected)
        self.assertEqual(self.c.get("/api/me").json()["prefs"], expected)
        r = self.c.put("/api/me/prefs", json={"estock_preview": "yes"}, headers=H)
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.c.get("/api/me").json()["prefs"], expected)
        self.assertEqual(self.save(self.c, theme="dark", estock_preview="off"),
                         {**other, "theme": "dark", "estock_preview": "off"})
        self.assertEqual(self.save(self.c, reset=True), defaults)

    def test_choice_is_private_to_the_account_in_the_same_organization(self):
        self.http_login()
        staff_pw = "Fixture-Staff-2026"
        accounts.add_user(self.db, self.ctx, username="fixture-staff", full_name="Fixture Staff",
                          password=staff_pw, role_code="pharmacist")
        with TestClient(self.app) as other:
            self.http_login("fixture-staff", staff_pw, other)
            other_prefs = self.save(other, theme="dark", font="s")
            self.assertEqual(self.save(self.c, estock_preview="on").get("estock_preview"), "on")
            self.assertEqual(other.get("/api/me").json()["prefs"], other_prefs)

    def test_previous_preference_schema_preserves_standard_theme_on_downgrade(self):
        self.http_login()
        before = self.save(self.c, theme="dark", font="xl", estock_preview="on")
        # The old build used the same read/write functions with these two maps lacking the new key.
        legacy_defaults = {k: v for k, v in people.PREF_DEFAULTS.items() if k != "estock_preview"}
        legacy_choices = {k: v for k, v in people._PREF_CHOICES.items() if k != "estock_preview"}
        old_view = {k: v for k, v in before.items() if k != "estock_preview"}
        with patch.multiple(people, PREF_DEFAULTS=legacy_defaults, _PREF_CHOICES=legacy_choices):
            self.assertEqual(self.c.get("/api/me").json()["prefs"], old_view)
        # Read-only use of the old build doesn't rewrite storage.
        self.assertEqual(self.c.get("/api/me").json()["prefs"], before)
        with patch.multiple(people, PREF_DEFAULTS=legacy_defaults, _PREF_CHOICES=legacy_choices):
            self.assertEqual(self.save(self.c, font="s"), {**old_view, "font": "s"})
        self.assertEqual(self.c.get("/api/me").json()["prefs"],
                         {**before, "font": "s", "estock_preview": "off"})


SCRIPT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/me');
  const standard = (value) => p.locator(`input[name="theme"][value="${value}"]`);
  const preview = standard('estock');
  const selected = (input) => p.waitForFunction(
    (value) => document.querySelector(`input[name="theme"][value="${value}"]`)?.checked, input);
  const prefs = () => p.evaluate(async () => (await (await fetch('/api/me')).json()).prefs);
  const save = async (input) => {
    const answer = p.waitForResponse((r) => r.url().endsWith('/api/me/prefs') && r.request().method() === 'PUT');
    await input.check();
    assert.equal((await answer).status(), 200);
  };

  await preview.waitFor();
  assert.equal(await standard('light').isChecked(), true);
  assert.equal(await preview.isChecked(), false);
  await p.getByText('إي ستوك (تجريبي)', {exact: true}).waitFor();
  await p.getByText('الاختيار بيغيّر ترتيب العرض والاختصارات بس. اختار أي مظهر تاني عشان ترجع للشكل المعتاد.', {exact: true}).waitFor();
  await save(standard('dark'));
  const before = await prefs();
  assert.equal(before.theme, 'dark');
  await save(preview);
  await selected('estock');
  assert.deepEqual(await prefs(), {...before, estock_preview: 'on'});
  assert.equal(await p.locator('html').getAttribute('data-theme'), 'dark');
  assert.equal(await p.locator('input[name="theme"]:checked').count(), 1);

  await p.reload();
  await selected('estock');
  assert.equal(await p.locator('html').getAttribute('data-theme'), 'dark');
  await save(p.locator('input[name="lang"][value="en"]'));
  await p.getByText('E-Stock (preview)', {exact: true}).waitFor();
  await p.getByText('Only the layout and shortcuts change. Choose another appearance to return to the usual layout.', {exact: true}).waitFor();
  await selected('estock');
  await save(standard('contrast'));
  await selected('contrast');
  assert.equal(await preview.isChecked(), false);
  assert.equal((await prefs()).estock_preview, 'off');
  assert.equal(await p.locator('html').getAttribute('data-theme'), 'contrast');
  console.log(JSON.stringify({ ok: true }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestEstockAppearanceBrowser(APICase):
    def test_visible_preview_saved_after_reload_and_exit_in_both_languages(self):
        self.assertEqual(run_node(self, SCRIPT, "owner", OWNER_PW), {"ok": True})

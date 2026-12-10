"""«شريط الأزرار» في أربع مواضع (المالك 10/12): فوق/تحت/يمين/شمال، محفوظة في نفس JSON بتاع تخصيص الواجهة.

The bar's place is one value in the ui settings the pharmacy already has (`org_settings`, key `ui`), so there is no
schema change and nothing new to migrate. The screen reads it back from GET /api/settings/ui like the rest.
"""
from app.core import people, ui_settings
from app.core.errors import Forbidden, ValidationFailed
from tests.test_cashier_acceptance import Base

PW = "Staff-Pass-2026"


class TestTopbarPosition(Base):
    def test_default_is_the_top(self):
        self.assertEqual(ui_settings.get(self.db, self.ctx.org_id)["topbar"], "top")

    def test_each_place_is_kept_and_read_back(self):
        for pos in ui_settings.TOPBAR_POSITIONS:
            self.assertEqual(ui_settings.save(self.db, self.ctx, {"topbar": pos})["topbar"], pos)
            self.assertEqual(ui_settings.get(self.db, self.ctx.org_id)["topbar"], pos)

    def test_an_unknown_place_is_refused_and_nothing_changes(self):
        ui_settings.save(self.db, self.ctx, {"topbar": "left"})
        for bad in ("", "middle", "TOP", "sidebar", None, ["top"], 1):
            with self.assertRaises(ValidationFailed, msg=bad):
                ui_settings.save(self.db, self.ctx, {"topbar": bad})
        self.assertEqual(ui_settings.get(self.db, self.ctx.org_id)["topbar"], "left")

    def test_reset_brings_it_back_to_the_top(self):
        ui_settings.save(self.db, self.ctx, {"topbar": "right"})
        self.assertEqual(ui_settings.save(self.db, self.ctx, {"reset": True})["topbar"], "top")

    def test_a_change_to_another_setting_leaves_the_place_alone(self):
        ui_settings.save(self.db, self.ctx, {"topbar": "bottom"})
        n = ui_settings.save(self.db, self.ctx, {"nav_main": ["pos", "customers"]})
        self.assertEqual(n["topbar"], "bottom")

    def test_it_needs_settings_manage(self):
        people.add_user(self.db, self.ctx, username="pharm2", full_name="P", password=PW, role_code="pharmacist")
        with self.assertRaises(Forbidden):
            ui_settings.save(self.db, self.login("pharm2", PW), {"topbar": "bottom"})

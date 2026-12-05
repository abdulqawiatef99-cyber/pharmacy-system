"""Night 05/12 P3: the shortage book keeps its own note and the quantity asked for, next to the shortage.
Owner's request for the purchases tool (docs/specs/06 §1: «كشكول النواقص: تحويل النواقص المسجلة إلى قائمة
احتياجات للمشتريات») and his complaint that the shortage book lives in a messy WhatsApp group.
Synthetic data; nothing is ordered and no stock moves."""
from app.catalog import service as cat
from app.core import accounts
from tests.test_api import APICase, H


class NoteCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Ventolin inhaler", "public_price": 4000})
        self.mark()

    def mark(self, on=True):
        return self.c.post(f"/api/items/{self.item}/shortage", json={"on": on}, headers=H)

    def note(self, note, qty=None, item=None, client=None):
        return (client or self.c).post(f"/api/items/{item or self.item}/shortage-note",
                                       json={"note": note, "qty": qty}, headers=H)

    def row(self, item=None):
        rows = self.c.get("/api/shortages").json()["items"]
        return next((r for r in rows if r["id"] == (item or self.item)), None)


class TestShortageNote(NoteCase):
    def test_a_note_and_a_quantity_stay_with_the_shortage(self):
        r = self.note("العميل عايزه", 3)
        self.assertEqual(r.status_code, 200, r.text)
        row = self.row()
        self.assertEqual(row["note"], "العميل عايزه")
        self.assertEqual(row["asked_qty"], 3)
        self.assertEqual(row["note_by_name"], "Owner")
        self.assertTrue(row["note_at"])

    def test_the_quantity_alone_is_enough(self):
        self.assertEqual(self.note("", 6).status_code, 200)
        row = self.row()
        self.assertEqual(row["asked_qty"], 6)
        self.assertIsNone(row["note"])

    def test_clearing_removes_both(self):
        self.note("مؤقت", 2)
        self.assertEqual(self.note("", None).status_code, 200)
        row = self.row()
        self.assertIsNone(row["note"])
        self.assertIsNone(row["asked_qty"])

    def test_a_long_note_or_a_bad_quantity_is_refused(self):
        self.assertEqual(self.note("x" * 201, 1).status_code, 422)
        self.assertEqual(self.note("ok", 0).status_code, 422)
        self.assertEqual(self.note("ok", 100001).status_code, 422)
        self.assertEqual(self.note("ok", "2.5").status_code, 422)
        self.assertIsNone(self.row()["note"])

    def test_another_pharmacy_item_is_not_found(self):
        other, _ = self.second_tenant()
        foreign = cat.create_item(self.db, self.ctx, {"name_en": "Foreign", "public_price": 100})
        with self.db.transaction():
            self.db.execute("UPDATE items SET org_id=? WHERE id=?", (other["org_id"], foreign))
        self.assertEqual(self.note("x", 1, item=foreign).status_code, 404)

    def test_the_note_is_audited(self):
        self.note("مطلوب من العميل", 4)
        rows = [dict(r) for r in self.db.all(
            "SELECT before_json, after_json FROM audit_log WHERE action='item.shortage_note' ORDER BY seq")]
        self.assertEqual(len(rows), 1)
        self.assertIn("مطلوب من العميل", rows[0]["after_json"])
        self.assertIn('"qty": 4', rows[0]["after_json"])

    def test_only_who_may_write_the_item_may_write_its_note(self):
        accounts.add_user(self.db, self.ctx, username="asst", full_name="مساعد",
                          password="Assist-Pass-2026", role_code="assistant")
        from starlette.testclient import TestClient
        asst = TestClient(self.app)
        self.http_login("asst", "Assist-Pass-2026", client=asst)
        self.assertEqual(self.note("x", 1, client=asst).status_code, 403)

    def test_a_note_that_is_not_text_is_refused(self):
        for bad in (["x"], True, 5):
            r = self.note(bad, 2)
            self.assertEqual(r.status_code, 422, r.text)
        self.assertIsNone(self.row()["note"])

    def test_a_blank_quantity_is_an_empty_box_and_clears(self):
        self.assertEqual(self.note("العميل عايزه", 3).status_code, 200)
        r = self.note("", "   ")
        self.assertEqual(r.status_code, 200, r.text)
        row = self.row()
        self.assertIsNone(row["note"])
        self.assertIsNone(row["asked_qty"])

    def test_the_write_button_is_hidden_without_the_permission(self):
        """The API refuses a user without items.write; the screen must not offer the button either."""
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")
        at = js.index('class="chip tgl shNote"')
        self.assertIn('ME.permissions.includes("items.write") ?', js[at - 200:at])

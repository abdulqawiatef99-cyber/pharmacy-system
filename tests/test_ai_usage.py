"""Item 10 (owner 05/12 02:09): every AI invoice read's cost is measured and written
(ai_usage_log), and the API key is kept on the machine — a file in the data folder,
never in the code. All tests run without any key: the provider is a fake."""
from __future__ import annotations

import json
import os
import unittest
from dataclasses import replace
from unittest.mock import patch

from app import config
from app.catalog import service as cat
from app.core import accounts
from app.core.errors import Conflict
from app.purchasing import ai_usage
from app.purchasing.importers import ai_vision
from app.purchasing.service import Purchasing
from tests.fixtures.make_invoices import excel_invoice
from tests.helpers import DBTestCase

JPEG = b"\xff\xd8\xff" + b"0" * 5000          # magic bytes only; the fake never opens it

FIXTURE = {"content": [{"type": "text", "text": json.dumps({
    "supplier_name": "ابن سينا فارما", "invoice_no": "AI-77", "invoice_date": "2026-12-04",
    "declared_total": 640, "lines": [
        {"raw_name": "PANADOL 500MG 24 TAB", "qty": 20, "bonus_qty": 0, "public_price": 40,
         "discount_pct": 20, "unit_net_price": 32, "line_total": 640, "batch_no": "X1",
         "expiry": "12/2030",
         "confidence": {"raw_name": 0.98, "qty": 0.95, "bonus_qty": 0.9, "public_price": 0.97,
                        "discount_pct": 0.95, "unit_net_price": 0.95, "line_total": 0.97,
                        "batch_no": 0.9, "expiry": 0.9}}], "notes": []})}],
    "model": "claude-sonnet-5-5",
    "usage": {"input_tokens": 5400, "output_tokens": 2300}}


class TestAIUsageRecording(DBTestCase):
    def setUp(self):
        super().setUp()
        s = config.load()
        self.settings = replace(s, upload_dir=self.tmp / "uploads", anthropic_api_key=None)
        accounts.set_entitlement(self.db, self.ctx.org_id, "ai_extraction")

    def _p(self, resp):
        return Purchasing(self.db, self.settings,
                          ai_extract=lambda d, m: ai_vision.parse_response(resp, resp.get("model")))

    def test_cost_recorded_per_invoice(self):
        inv_id = self._p(FIXTURE).import_file(self.ctx, JPEG, "photo.jpg")
        row = self.db.one("SELECT * FROM ai_usage_log WHERE org_id=?", (self.ctx.org_id,))
        self.assertIsNotNone(row)
        self.assertEqual(row["invoice_id"], inv_id)
        self.assertEqual(row["feature"], "ai_extraction")
        self.assertEqual(row["model"], "claude-sonnet-5-5")
        self.assertEqual(row["kind"], "image")
        self.assertEqual((row["input_tokens"], row["output_tokens"]), (5400, 2300))
        # 5400 * 2$/M + 2300 * 10$/M = 0.0108 + 0.023 = 0.0338$
        self.assertAlmostEqual(row["cost_usd"], 0.0338, places=5)
        self.assertIsNotNone(row["duration_ms"])

    def test_structured_file_is_free_and_unlogged(self):
        data = excel_invoice([("PANADOL 500 MG 24 TAB", 10, 2, 40, 20, 32, 320, "P1",
                               "12/2030", None)])
        p = Purchasing(self.db, self.settings,
                       ai_extract=lambda d, m: self.fail("AI must not run for Excel"))
        p.import_file(self.ctx, data, "fixture.xlsx")
        self.assertIsNone(self.db.one("SELECT * FROM ai_usage_log WHERE org_id=?",
                                      (self.ctx.org_id,)))

    def test_failed_read_is_neither_logged_nor_counted(self):
        def down(data, mime):
            raise ai_vision.AIUnavailable("خدمة القراءة غير متاحة")
        p = Purchasing(self.db, self.settings, ai_extract=down)
        with self.assertRaises(ai_vision.AIUnavailable):
            p.import_file(self.ctx, JPEG, "photo.jpg")
        self.assertIsNone(self.db.one("SELECT * FROM ai_usage_log WHERE org_id=?",
                                      (self.ctx.org_id,)))
        self.assertIsNone(self.db.one("SELECT * FROM usage_counters WHERE feature='ai_extraction'"
                                      " AND org_id=?", (self.ctx.org_id,)))

    def test_paid_read_is_logged_even_when_the_draft_is_refused(self):
        """Reviewer: a duplicate invoice is refused AFTER the paid read — the cost row
        must still exist (invoice_id NULL), and the quota shows both reads."""
        sup = cat.create_supplier(self.db, self.ctx, name="ابن سينا فارما", supplier_type="distributor")
        ok_id = self._p(FIXTURE).import_file(self.ctx, JPEG, "photo.jpg", supplier_id=sup)
        with self.assertRaises(Conflict):              # same supplier + invoice_no AI-77
            self._p(FIXTURE).import_file(self.ctx, JPEG + b"2", "photo2.jpg", supplier_id=sup)
        rows = self.db.all("SELECT * FROM ai_usage_log WHERE org_id=? ORDER BY created_at",
                           (self.ctx.org_id,))
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["invoice_id"] for r in rows], [ok_id, None])
        used = self.db.one("SELECT used FROM usage_counters WHERE feature='ai_extraction'"
                           " AND org_id=?", (self.ctx.org_id,))["used"]
        self.assertEqual(used, 2)

    def test_unpriced_model_records_tokens_but_null_cost(self):
        resp = json.loads(json.dumps(FIXTURE))
        resp["model"] = "claude-future-9"
        self._p(resp).import_file(self.ctx, JPEG, "photo.jpg")
        row = self.db.one("SELECT * FROM ai_usage_log WHERE org_id=?", (self.ctx.org_id,))
        self.assertEqual(row["model"], "claude-future-9")
        self.assertEqual(row["input_tokens"], 5400)
        self.assertIsNone(row["cost_usd"])

    def test_summary_aggregates_month_and_total(self):
        p = self._p(FIXTURE)
        p.import_file(self.ctx, JPEG, "photo1.jpg")
        other = json.loads(json.dumps(FIXTURE))
        other["content"][0]["text"] = other["content"][0]["text"].replace("AI-77", "AI-78")
        other["usage"] = {"input_tokens": 600, "output_tokens": 200}
        self._p(other).import_file(self.ctx, JPEG + b"2", "photo2.jpg")
        resp = json.loads(json.dumps(FIXTURE))
        resp["model"] = "claude-future-9"          # unpriced: counts, but no cost
        self._p(resp).import_file(self.ctx, JPEG + b"3", "photo3.jpg")
        rep = ai_usage.summary(self.db, self.ctx.org_id)
        self.assertEqual(rep["month"]["n"], 3)
        self.assertEqual(rep["total"]["n"], 3)
        # 0.0338 + (600*2 + 200*10)/1e6 = 0.0338 + 0.0032 = 0.0370, the unpriced read adds nothing
        self.assertAlmostEqual(rep["month"]["cost_usd"], 0.0370, places=5)
        self.assertEqual(rep["month"]["unpriced"], 1)
        self.assertEqual(rep["total"]["unpriced"], 1)
        self.assertEqual(len(rep["recent"]), 3)


class TestAIKeyOnDevice(unittest.TestCase):
    """The key lives in a file on the machine; the env var stays an explicit override."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-key-test-"))

    def test_save_then_read_roundtrip_and_permissions(self):
        path = self.tmp / "secrets" / "anthropic.key"
        config.save_ai_key(path, "  sk-ant-test-123  ")
        self.assertEqual(config.read_ai_key(path), "sk-ant-test-123")
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

    def test_missing_or_empty_file_is_none(self):
        self.assertIsNone(config.read_ai_key(self.tmp / "nope.key"))
        empty = self.tmp / "empty.key"
        empty.write_text("  \n", encoding="utf-8")
        self.assertIsNone(config.read_ai_key(empty))

    def test_load_uses_key_file_when_no_env(self):
        config.save_ai_key(self.tmp / "secrets" / "anthropic.key", "sk-ant-from-file")
        env = {"PHARM_DATA_DIR": str(self.tmp)}
        with patch.dict(os.environ, env, clear=True):
            s = config.load()
        self.assertEqual(s.anthropic_api_key, "sk-ant-from-file")
        self.assertEqual(s.ai_key_path, self.tmp / "secrets" / "anthropic.key")

    def test_env_var_overrides_key_file(self):
        config.save_ai_key(self.tmp / "secrets" / "anthropic.key", "sk-ant-from-file")
        env = {"PHARM_DATA_DIR": str(self.tmp), "ANTHROPIC_API_KEY": "sk-ant-from-env"}
        with patch.dict(os.environ, env, clear=True):
            s = config.load()
        self.assertEqual(s.anthropic_api_key, "sk-ant-from-env")


if __name__ == "__main__":
    unittest.main()

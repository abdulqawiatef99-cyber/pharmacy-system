"""Review full-2026-12-04, M-047 (P2): the stock-check screen told the owner «تتوقف النسخ الاحتياطية حتى يُحل
اختلاف أرصدة التشغيلات». That stopped being true with e-backup 1 / PR #522: a difference is recorded as a
warning and the backup is still written (tests/test_backup_resilience.py proves the behaviour). An owner who
believes backups are stopped may take drastic action. Fails on develop 3670561."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
EN = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
OLD = "تتوقف النسخ الاحتياطية حتى يُحل اختلاف أرصدة التشغيلات"


def test_the_screen_no_longer_says_backups_stop():
    assert OLD not in JS


def test_the_new_sentence_says_backups_keep_running_and_has_an_english_key():
    m = re.search(r"`<li>(تستمر النسخ الاحتياطية[^`]*)</li>`", JS)
    assert m, "the batch-difference sentence is not on the screen"
    sentence = m.group(1).rstrip(".")     # the key carries the sentence without the closing period
    assert "تستمر النسخ الاحتياطية" in sentence and "شغالة" not in sentence
    assert f'"{sentence}":' in EN, "the new sentence has no English key"

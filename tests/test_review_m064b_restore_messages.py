"""Review full-2026-12-04, M-064 (P2), the restore paths: a refused restore and a bad backup file showed the raw
English from the restore run after an Arabic prefix - "RESTORE REFUSED: backup failed verification ... BadZipFile",
"ملف النسخة الاحتياطية غير سليم: not a readable backup file ... BadZipFile" - which the owner cannot act on. The
screen now reads one Arabic sentence per cause, with the code kept for support. Fails on develop 3670561."""
import unittest

from app.core import backup as bk


class TestRestoreMessages(unittest.TestCase):
    def test_a_file_that_is_not_a_backup(self):
        ar = bk.problem_ar("not a readable backup file ... BadZipFile")
        self.assertIn("مش مقروء", ar)
        self.assertNotIn("BadZipFile", ar)
        self.assertNotIn("readable", ar)
        ar = bk.problem_ar("not a pharmacy backup (missing pharmacy.db or manifest.json)")
        self.assertIn("مش نسخة احتياطية للبرنامج", ar)
        self.assertNotIn("manifest", ar)

    def test_the_other_causes_have_their_own_words(self):
        cases = {
            "database checksum does not match the manifest": "بصمة قاعدة البيانات مش مطابقة",
            "record counts differ from the manifest": "عدد السجلات",
            "this backup was written by a newer version of the program": "أحدث",
            "corrupt member in zip: pharmacy.db": "جزء تالف",
            "sqlite integrity_check: *** in database main ***": "تلف",
            "foreign key violations": "روابط مكسورة",
            "database unreadable: unable to open database file": "مش مقروءة",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertIn(expected, bk.problem_ar(raw))

    def test_the_launcher_reason_becomes_one_arabic_sentence_with_its_code(self):
        ar = bk.restore_reason_ar("RESTORE REFUSED: backup failed verification, nothing restored: "
                                  "not a readable backup file ... BadZipFile", 1)
        self.assertIn("مش مقروء", ar)
        self.assertIn("(1)", ar)
        self.assertNotIn("RESTORE REFUSED", ar)
        self.assertNotIn("BadZipFile", ar)

    def test_an_arabic_reason_the_program_wrote_itself_is_kept(self):
        # restore() raises some reasons in Arabic already: replacing them with «send it to support» was worse
        for ar in ("مفيش مساحة كفاية للاسترجاع، فضّي مساحة على القرص وجرّب تاني",
                   "الملف ليس نسخة احتياطية (KeyError)",
                   "ملفات الفواتير أكبر من المسموح"): 
            with self.subTest(ar=ar):
                self.assertEqual(bk.problem_ar(ar), ar)
        self.assertIn("مفيش مساحة", bk.restore_reason_ar("مفيش مساحة كفاية للاسترجاع", 1))

    def test_the_e_stock_archive_has_its_own_words(self):
        # it is one part of the backup, not the database, and the backup itself may be fine
        self.assertIn("أرشيف إي ستوك", bk.problem_ar("E-Stock archive checksum does not match the manifest"))
        self.assertNotIn("قاعدة البيانات", bk.problem_ar("E-Stock archive checksum does not match the manifest"))
        self.assertIn("أرشيف إي ستوك", bk.problem_ar("E-Stock archive unreadable: BadZipFile"))
        self.assertIn("مش موجود", bk.problem_ar("the E-Stock archive is missing from the backup"))
        self.assertIn("أكتر من جزء", bk.problem_ar("duplicate members in backup archive: a.zip"))
        self.assertIn("مش هتتسترجع من الشاشة دي", bk.problem_ar("missing original attachment for source 12"))
        self.assertNotIn("السماح بالناقص", bk.problem_ar("missing original attachment for source 12"))
        self.assertIn("مرفق", bk.problem_ar("attachment checksum mismatch for source 12"))

    def test_several_causes_point_at_the_log(self):
        ar = bk.restore_reason_ar("not a pharmacy backup; duplicate members in backup archive", 2)
        self.assertIn("logs/restore.log", ar)
        self.assertIn("(2)", ar)

    def test_an_unknown_cause_is_shown_as_recorded_with_the_log_for_the_detail(self):
        # the owner must see what actually happened (owner, 05/12): «سبب مش معروف» in place of the recorded line
        # hid the only thing that said anything. The launcher's own prefix goes, the reason and the code stay.
        ar = bk.restore_reason_ar("RESTORE REFUSED: something odd happened", 75)
        self.assertIn("something odd happened", ar)
        self.assertNotIn("RESTORE REFUSED", ar)
        self.assertIn("logs/restore.log", ar)
        self.assertIn("(75)", ar)
        self.assertEqual(bk.restore_reason_ar(None, None), "شوف ملف logs/restore.log")

    def test_a_list_of_problems_is_arabic_and_without_repeats(self):
        out = bk.problems_ar(["database checksum does not match the manifest",
                              "database checksum does not match the manifest",
                              "not a pharmacy backup (missing pharmacy.db or manifest.json)"])
        self.assertEqual(len(out), 2)
        for line in out:
            self.assertIsNone(__import__("re").search(r"[A-Za-z]{4,}", line), line)


if __name__ == "__main__":
    unittest.main()

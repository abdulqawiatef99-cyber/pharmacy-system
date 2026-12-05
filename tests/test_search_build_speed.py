"""The item-name index is built from every name once at start (and after bulk changes): parsing a name is the
whole cost (5 s for 30,000 items). The faster parse must give exactly the old answers, and be measurably faster."""
import random
import time
import unittest

from app.catalog import normalize as N

# the form patterns, one by one, with the words they match: every one must still be found
_FORM_WORDS = ["tab", "tabs", "tablet", "f.c. tab", "film coated tabs", "eff tab", "effervescent tabs", "chewable tab",
               "cap", "caps", "capsules", "syrup", "syr", "susp", "suspension", "drops", "amp", "ampoules", "vial",
               "inj", "injection", "cream", "crm", "oint", "ointment", "gel", "supp", "suppository", "sachet", "sach",
               "spray", "inhaler", "lotion", "shampoo", "solution", "sol", "powder", "lozenge", "eye drops",
               "قرص", "اقراص", "فوار", "مضغ", "كبسوله", "كبسولات", "شراب", "معلق", "نقط", "امبول", "حقن", "فيال",
               "كريم", "مرهم", "جل", "لبوس", "اقماع", "اكياس", "كيس", "ظرف", "بخاخ", "سبراي", "لوشن", "شامبو",
               "محلول", "بودره", "استحلاب", "قطره عين", "معلق استنشاق"]


class TestFormNeedles(unittest.TestCase):
    def test_every_form_word_is_still_read(self):
        for w in _FORM_WORDS:
            p = N.parse_name(f"Zenox 500mg {w} 20")
            self.assertIsNotNone(p.form, w)

    def test_needles_cover_their_patterns(self):
        # a needle list shorter than the pattern list would silently drop a form
        self.assertEqual(len(N._FORM_NEEDLES), len(N._FORMS))
        for (pat, _), needles in zip(N._FORMS, N._FORM_NEEDLES):
            for n in needles:
                self.assertIn(n, pat, (pat, n))          # a needle the pattern does not contain could hide a match


class TestBuildSpeed(unittest.TestCase):
    names = None

    @classmethod
    def setUpClass(cls):
        rng = random.Random(5)
        syl = ("pan", "dol", "cet", "am", "ox", "il", "vor", "tra", "max", "zen", "lor", "fen", "bru", "cal")
        cls.names = [f"{''.join(rng.choice(syl) for _ in range(rng.randint(2, 4))).capitalize()} "
                     f"{rng.choice((5, 10, 20, 50, 100, 500))}mg {rng.choice((10, 20, 30))} {rng.choice(_FORM_WORDS[:40])}"
                     for _ in range(6000)]

    def test_skeleton_words_are_cached(self):
        N._skeleton_word.cache_clear()
        for n in self.names[:500]:
            N.parse_name(n)
        info = N._skeleton_word.cache_info()
        self.assertGreater(info.hits, 50, info)          # words (tab, mg, 500) repeat all over a catalog

    def test_form_step_is_faster_than_trying_every_pattern(self):
        # the same machine, the same texts, the two ways one after the other (a ratio, so a slow PC is no excuse)
        works = [f" {N.normalize_text(n)} " for n in self.names]

        def old_way(work):
            form = None
            for rx, code in N._FORM_RES:
                if rx.search(work):
                    form = form or code
                    work = rx.sub(" ", work)
            return form, work

        def new_way(work):
            form = None
            for rx, code, needles in N._FORM_CHECKS:
                if any(n in work for n in needles) and rx.search(work):
                    form = form or code
                    work = rx.sub(" ", work)
            return form, work

        self.assertEqual([old_way(w) for w in works[:2000]], [new_way(w) for w in works[:2000]])
        best_old = best_new = 1e9
        for _ in range(3):
            t = time.perf_counter()
            for w in works:
                old_way(w)
            best_old = min(best_old, time.perf_counter() - t)
            t = time.perf_counter()
            for w in works:
                new_way(w)
            best_new = min(best_new, time.perf_counter() - t)
        self.assertLess(best_new, best_old * 0.95, (best_new, best_old))

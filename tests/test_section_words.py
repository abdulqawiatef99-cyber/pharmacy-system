"""The words of a name and the shelf they say (invented names, written the way pharmacies write them)."""
import unittest

from app.catalog.section_words import group_kind, judge

SURE = {
    "solid": ("زانتاب 500مجم 10قرص", "زانتاب 10 مجم 30قراص", "زانتاب 25 مجم 20 ق", "زانكاب 300 مجم 20ك", "زانكاب 30 كبسوله", "زانفيلم 3مجم 20فيلم", "ZANTAB 5MG 24/TAB",
              "ZANCAP 60/CAP", "ZANTAB 500 MG STRIP", "زانتاب 200 مجم 20 شريط", "زانتاب للعين 30 كبسولة", "MILK ZAN 30 CAP", "زانتاب اكسترا 48 قرص #4شرايط", "ZANLOZ (HONEY) 24 LOZENG"),
    "liquid": ("زانوفين 100مل شراب", "ZANOFIN SUSP 60ML", "زانوفين معلق 60مل", "شراب زانوفين بطعم الفراولة", "ماء غريب 120مل"),
    "eye": ("زانفريش 0.2% قطرة", "زانفريش نقط عين 10 مل", "زانفريش معلق للعين 5 مل", "زانوز بخاخ انف 120 جرعة", "زانوز 15مل نقط للأنف للاطفال", "زانفريش قطرة للعين والانف", "ZANFRESH EYE DROPS 5ML",
            "ZANFRESH OPHTHALMIC GEL 10G", "زانفريش مرهم عين 5 جم", "زاناذن نقط للاذن 10 مل"),
    "drops": ("زانفيت د3 نقط 15 مل", "زانفيت دى3 نقط بالفم", "ZANVIT ORAL DROPS 15ML", "زانفيت حديد نقط 30 مل", "زانفيت د3+ك2 نقط 10مل"),
    "skin": ("زانكريم 15جم كريم", "زانكريم مرهم 30جم", "زانكريم جيل 40 جم", "زانكريم 120 مللى لوسيون", "ZANCREAM 30GM OINT", "زانروب رول اون مساج جل 80 جم", "زانروب ايس جيل رول اون 75 مل"),
    "supp": ("زانسب 12.5مجم 5 لبوس", "زانسب 10 قمع", "زانسب 3 لبوس مهبلى", "ZANSUPP 6 SUPP"),
    "eff": ("زانفوار 6 كيس", "زانفوار 12 قرص فوار", "ZANGRAN 14SACH", "زانفوار حبيبات 30 كيس"),
    "inhal": ("زانهيل بخاخة 200 جرعة", "زانهيل استنشاق 60كبسولة", "زانهيل 2.5 مجم محلول استنشاق 20امبول", "ZANHAL 20ML INHALER SOLUTION"),
    "inj": ("زانجكت 75مجم 6امبولات", "زانجكت 1جم فيال + مذيب", "ZANJECT 75MG 3/AMP", "زانجكت 40 مجم 2 سرنجة معبأه للحقن", "زانجكت محلول وريدي 500 مل"),
    "fridge": ("زانجكت 25 مجم 5 امبول #ثلاجة", "زانفريش قطرة 2.5 مل ثلاجه", "انسولين زان 100وحدة 5خراطيش", "ZAN INSULIN 100IU VIAL"),
    "milk": ("زان بيبي 1 لبن 400 جم", "زان حليب بقري 200جم"),
    "supplies": ("سرنجة 5 سم", "سرنجة انسولين 100 وحدة", "INSULIN SYRINGE 1ML", "سن قلم انسولين 6 مل", "رباط شاش 10 قطعه 5 سم", "جهاز ضغط زان", "SYRINGE 5ML"),
    "care": ("زان شامبو 80 مل", "زان حفاضة مقاس 5", "زان مزيل رائحة العرق 50 جم", "زان رول اون 50 مل", "زان واقي ذكري 3 قطع", "زان معجون اسنان 75جم", "زان غسول للفم 250مل"),
    "beauty": ("زان سيروم للوجه 30 مل", "زان صن بلوك 50 جم", "زان كريم تفتيح 50 جم"),
    "medicine": ("زاندول 500 مجم", "ZANDOL 2MG"),
}
# the likeliest first: a person decides
DOUBT = (("زانفيت 15 مل نقط", "drops"), ("ZANVIT DROPS", "drops"), ("زانكريم 1% غسول", "care"), ("زان بلسم شراب 120 مل", "liquid"), ("زان لوشن للجسم 200مل", "skin"),
         ("زان 10 امبول للشعر", "care"), ("زان محلول 60 مل", "skin"), ("زان مطهر 60 مل", "supplies"), ("كحل عين زان", "beauty"), ("زان محلول عدسات", "eye"),
         ("زان شراب 10 امبول", "inj"), ("زان 50 شريط سكر", "supplies"), ("زان 24 شريط", "solid"), ("زان شاي 25 كيس", "eff"), ("زان اقراص مهبلية", "supp"), ("زان 40 جم", "skin"),
         ("زان 100 مل", "liquid"), ("زان قطعة", None), ("ZAN", None))


class TestTheWords(unittest.TestCase):
    def test_what_the_name_says_plainly(self):
        for kind, names in SURE.items():
            for name in names:
                with self.subTest(name):
                    j = judge(name) if name.isascii() else judge(None, name)
                    self.assertEqual((j.kind, j.sure), (kind, True), j)

    def test_what_it_leaves_open(self):
        for name, first in DOUBT:
            with self.subTest(name):
                j = judge(name) if name.isascii() else judge(None, name)
                self.assertEqual((j.kind, j.sure), (first, False), j)

    def test_both_names_are_read_as_one_and_the_card_speaks_last(self):
        self.assertEqual(judge("ZANDOL", "زاندول شراب").kind, "liquid")
        self.assertEqual(judge("ZANDOL", None, "supp")[:2], ("supp", True))                   # the form on the card
        self.assertEqual(judge("ZANDOL", None, None, "شريط")[:2], ("solid", True))            # the unit it is sold by
        self.assertEqual(judge("ZANDOL SYRUP", None, "tab", "شريط")[:2], ("liquid", True))    # the name before both
        self.assertEqual(judge("ZANDOL", None, "tablet")[:2], ("solid", True))                # a form written in words

    def test_a_group_of_the_old_program_by_its_name(self):
        for name, kind in (("مستحضرات تجميل", "beauty"), ("Cosmetics", "beauty"), ("حقن", "inj"), ("ألبان أطفال", "milk"), ("مستلزمات", "supplies"), ("أدوية", None), ("مجموعة 7", None),
                           ("كريمات وحقن", None), ("", None), (None, None)):
            self.assertEqual(group_kind(name), kind, name)

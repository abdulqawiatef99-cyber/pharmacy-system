"""A brand typed in full, when a longer brand begins with the same letters (25/12/2026): «زوكا كريم» was answered with «زوكاهيل كريم» first, only because that card's name is
shorter, and at the sale Enter takes the first item he named; and when «زوكا» was finished the other stood alone, with no word that his own is finished. Words of five letters and
more were told apart already (`WHOLE_WORD`); a short brand was not. Invented names."""
import unittest
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.catalog.search import search
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.named import Typed
from tests.test_api import H, APICase

SHELF = ("Zoka hydrating 2% cream 100 gm tube", "Zokahel cream 15 gm", "زوكا مرطب للبشرة كريم 100 جم", "زوكاهيل كريم 15 جم", "Zok forte 500 mg 10 tab", "Zokam 10 tab", "Zokam night 10 tab")


class TestTheOrder(APICase):
    def setUp(self):
        super().setUp()
        for name in SHELF:
            item = cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 1000}, force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=5, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        self.http_login()

    def first(self, q):
        rows = self.c.get("/api/items", params={"q": q, "limit": 8, "meta": 1, "stock": "first"}, headers=H).json()["items"]
        return rows[0]["name_en"] or rows[0]["name_ar"], rows[0]["guess"]

    def test_enter_takes_the_brand_he_typed_and_not_a_longer_one(self):
        for q, name in (("zoka cream", SHELF[0]), ("cream zoka", SHELF[0]), ("ZOKA", SHELF[0]), ("زوكا كريم", SHELF[2]), ("زوكا", SHELF[2]), ("zok", SHELF[4]), ("zok tab", SHELF[4]), ("zok 500", SHELF[4]),
                        ("zok 10", SHELF[5]), ("zokahel", SHELF[1]), ("زوكاهيل كريم", SHELF[3]), ("zokam", SHELF[5]), ("zokam 10", SHELF[5]), ("zokam night", SHELF[6])):
            self.assertEqual(self.first(q), (name, False), q)

    def finish(self, *names):
        for r in self.db.all("SELECT i.id, coalesce(i.name_en, i.name_ar) n, sb.batch_key lot, sb.qty FROM items i JOIN stock_balances sb ON sb.item_id=i.id WHERE sb.qty>0"):
            if r["n"] in names:
                with self.db.transaction():
                    inv.post_movement(self.db, self.ctx, item_id=r["id"], qty_delta=-r["qty"], batch_id=r["lot"], movement_type="sale", unit_cost=Decimal("5"))

    def test_when_his_own_is_finished_he_is_told_and_enter_takes_no_other(self):
        """`gone` is the item he named: the screen says «نفد» beside it and marks nothing for Enter, as it did for a name of five letters."""
        self.finish(SHELF[0], SHELF[2], SHELF[4])
        name = lambda r: r and (r["name_en"] or r["name_ar"])                                                                     # noqa: E731
        for stock in ("only", "first"):
            for q, gone, there in (("zoka cream", SHELF[0], SHELF[1]), ("cream zoka", SHELF[0], SHELF[1]), ("zoka", SHELF[0], SHELF[5]), ("زوكا كريم", SHELF[2], SHELF[3]), ("زوكا", SHELF[2], SHELF[3]), ("zok", SHELF[4], SHELF[5]),
                                   ("zokah", None, SHELF[1]), ("zo", None, SHELF[5]), ("zoka 15", None, SHELF[1]), ("زوكاهيل", None, SHELF[3]), ("zokam", None, SHELF[5])):
                got = self.c.get("/api/items", params={"q": q, "limit": 8, "meta": 1, "stock": stock}, headers=H).json()
                self.assertEqual((name(got["gone"]), name(got["items"][0]), got["items"][0]["guess"]), (gone, there, False), (stock, q))

    def test_the_half_step_is_less_than_any_other(self):
        """It tells apart two that are named alike, and nothing else: his words as he typed them still come before it."""
        rank = lambda q, name, **more: Typed(q).rank({"id": "x" * 12, "name_en": name, **more})                                   # noqa: E731
        self.assertGreater(rank("zoka", "Zoka 5 mg"), rank("zoka", "Zokahel 5 mg"))
        self.assertGreater(rank("zok ext", "Zok extra 20 tab"), rank("zok ext", "Zok 20 tab extra"))                                # both begin with ZOK: the phrase
        self.assertGreater(rank("cor zoka", "Cor-zokamet 5 mg"), rank("cor zoka", "Zoka cor 5 mg"))                                 # as he typed them, though ZOKA stands whole there
        self.assertGreater(rank("corbac zok", "Zokam night corbac 5 mg"), rank("corbac zok", "Zok night corbacmol 5 mg"))               # and so does a long word that is whole
        self.assertGreater(rank("زوكا", "Zoka 5 mg", name_ar="زوكا 5 مجم"), rank("زوكا", "Zokahel 5 mg", name_ar="زوكاهيل 5 مجم"))
        self.assertEqual(rank("zoka", "Zokahel 5 mg"), rank("zoka", "Zokamet 5 mg"))
        self.assertEqual(rank("zo", "Zo 5 mg"), rank("zo", "Zokahel 5 mg"))                                                         # two letters are no whole name yet
        self.assertGreater(rank("e3796", "Zoka", code="E3796"), 0)
        self.assertLess(rank("e3796", "Zoka", code="E3796"), rank("zoka", "Zokahel"))

    def test_a_card_with_both_names_and_a_number(self):
        for en, ar in (("Vexa moisturizing cream 100 gm tube", "فيكا مرطب للبشرة كريم 100 جم"), ("Vexahel cream 15 gm", "فيكاهيل كريم 15 جم"), ("Zorel 100 ml syrup", None), ("Zorel 10 mg 200 effervescent tab", None)):
            cat.create_item(self.db, self.ctx, {"name_en": en, "name_ar": ar, "public_price": 1000}, force=True)
        self.assertEqual([search(self.db, self.ctx, q)["items"][0]["name_en"] for q in ("فيكا كريم", "vexa cream", "zorel 10", "zorel 100", "zok tab")],              # as a purchase and the items' list ask
                         ["Vexa moisturizing cream 100 gm tube"] * 2 + ["Zorel 10 mg 200 effervescent tab", "Zorel 100 ml syrup", SHELF[4]])

    def test_what_he_has_not_finished_typing_is_as_it_was(self):
        """No word of it stands whole in any name: the shortest name first; and «%» stands for the letters he is not sure of."""
        order = lambda q: [SHELF.index(name) for i in search(self.db, self.ctx, q)["items"] if (name := i["name_en"] or i["name_ar"]) in SHELF]      # noqa: E731
        cat.create_item(self.db, self.ctx, {"name_en": "Zo complete 30 effervescent tab", "public_price": 1000}, force=True)      # two letters: still typing
        self.assertEqual(search(self.db, self.ctx, "zo")["items"][0]["name_en"], SHELF[5])
        self.assertEqual({q: order(q) for q in ("zokah", "zo", "zo cr", "z%m n", "زوك", "زو كر")}, {"zokah": [1], "zo": [5, 6, 1, 4, 0], "zo cr": [1, 0], "z%m n": [6, 0], "زوك": [3, 2], "زو كر": [3, 2]})


if __name__ == "__main__":
    unittest.main()

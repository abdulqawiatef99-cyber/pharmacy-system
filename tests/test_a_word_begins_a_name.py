"""Who comes first when a customer is searched for: a name in which every word that was typed begins a word stands before one that only holds the
letters somewhere inside. Enter takes the first, and a debt goes to the account that is taken. The review of the request that made the rule
(24/12/2026) changed «begins a word» to «is found in the name» and every test still passed. In each case here the wrong name has the lower code,
so it is the one that would come first if the rule were lost. Invented names."""
from app.sales import customers as cu
from tests.helpers import DBTestCase

CASES = [
    # typed, who comes first, who comes after, why
    ("سعد", "علي سعد", "مسعد علي", "the letters stand inside the other name's first word"),
    ("جمعة أحمد", "أحمد جمعة", "محمد جمعة", "the words in another order: his first word begins the name itself"),
    ("حمد", "أحمد جمعة", "حسن محمد", "neither begins with it: the one spelled nearest"),
    ("فتحي رضا", "رضا فتحي", "رضا أبوفتحي", "every word typed begins one, not some of them"),
]


class TestAWordBeginsAName(DBTestCase):
    def test_the_right_one_is_first(self):
        for typed, first, after, why in CASES:
            with self.subTest(typed, why=why):
                with self.db.transaction():
                    self.db.execute("DELETE FROM customers")
                    for cid, name, code in (("right", first, 900), ("wrong", after, 1)):
                        self.db.execute("INSERT INTO customers (id, org_id, name, notes, credit_limit) VALUES (?,?,?,?,0)", (cid, self.ctx.org_id, name, f"كود إي ستوك: {code}"))
                self.assertEqual([r["id"] for r in cu.listing(self.db, self.ctx, "")], ["wrong", "right"], "with nothing typed the lower code is first")
                self.assertEqual([r["name"] for r in cu.listing(self.db, self.ctx, typed)], [first, after])

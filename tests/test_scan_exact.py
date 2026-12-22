"""A code off a barcode answers with the item it is, never with the nearest name.

The ordinary item search is built for typing: names, spelling guesses, the other keyboard layout. A scanner or the
camera does not type - it reads a whole code - so those guesses are wrong here: a code nobody registered came back
as the one item whose name happened to hold those digits, and the sale screen added it to a customer's bill.

Synthetic data only.
"""
from app.catalog import search as s
from app.catalog import service as cat
from tests.helpers import DBTestCase, OWNER_PW


class ScanIsExact(DBTestCase):
    CODE = "6223001234567"

    def setUp(self):
        super().setUp()
        # an item whose NAME holds the digits of a code nobody registered on it: the trap
        self.named = cat.create_item(self.db, self.ctx, {"name_en": f"Ampoule {self.CODE} 5 amp", "pack_size": 1,
                                                         "public_price": 1000})
        self.barcoded = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "pack_size": 1,
                                                            "public_price": 4000}, barcodes=["6223001234568"])
        self.coded = cat.create_item(self.db, self.ctx, {"name_en": "Zinc 10 tab", "pack_size": 1, "public_price": 500,
                                                         "code": "4321"})

    def ids(self, q, **kw):
        return [r["id"] for r in s.search(self.db, self.ctx, q, **kw)["items"]]

    def test_the_same_digits_as_a_name_are_found_only_when_typed(self):
        # the old behaviour, kept for typing: this is what a scan must NOT do
        self.assertEqual(self.ids(self.CODE), [self.named])
        self.assertEqual(self.ids(self.CODE, scan=True), [])
        self.assertEqual(s.search(self.db, self.ctx, self.CODE, scan=True)["hint"],
                         {"kind": "not_registered", "code": self.CODE})

    def test_a_registered_barcode_is_the_item_it_is(self):
        self.assertEqual(self.ids("6223001234568", scan=True), [self.barcoded])
        self.assertIsNone(s.search(self.db, self.ctx, "6223001234568", scan=True)["hint"])

    def test_an_item_code_typed_in_full_is_still_a_code(self):
        self.assertEqual(self.ids("4321", scan=True), [self.coded])

    def test_the_gs1_code_on_the_box_gives_the_item_its_expiry_and_batch(self):
        r = s.search(self.db, self.ctx, "(01)06223001234568(17)270531(10)AB1234", scan=True)
        self.assertEqual([i["id"] for i in r["items"]], [self.barcoded])
        self.assertEqual(r["hint"]["kind"], "gs1")
        self.assertEqual(r["hint"]["expiry"], "2027-05-31")
        self.assertEqual(r["hint"]["batch"], "AB1234")

    def test_one_code_on_two_items_answers_with_both_never_with_the_first(self):
        # the same pack registered twice, once as the printed EAN-13 and once as its GTIN-14 (leading zero): both
        # answers come back, so the screen shows a pick list instead of taking the first
        other = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab (again)", "pack_size": 1,
                                                     "public_price": 4000}, barcodes=["06223001234568"])
        self.assertEqual(sorted(self.ids("06223001234568", scan=True)), sorted([self.barcoded, other]))
        self.assertEqual(self.ids("6223001234568", scan=True), [self.barcoded])

    def test_digits_that_are_a_barcode_and_another_items_code_are_the_barcodes_item(self):
        """The plain search answers with the barcode's item. A scan that preferred the item code would put another
        medicine on the bill, by itself and in silence."""
        box = cat.create_item(self.db, self.ctx, {"name_en": "Box 1", "pack_size": 1, "public_price": 500},
                              barcodes=["62230012"])
        cat.create_item(self.db, self.ctx, {"name_en": "Other 2", "pack_size": 1, "public_price": 500,
                                            "code": "62230012"})
        self.assertEqual(self.ids("62230012"), [box])
        self.assertEqual(self.ids("62230012", scan=True), [box])

    def test_a_name_typed_in_is_not_a_code(self):
        self.assertEqual(self.ids("Panadol", scan=True), [])
        self.assertEqual(s.search(self.db, self.ctx, "Panadol", scan=True)["hint"]["kind"], "not_registered")
        self.assertEqual(self.ids("Panadol"), [self.barcoded])            # typing still searches by name


class ScanIsExactOverHttp(DBTestCase):
    """The screen asks the server for a code with scan=1; the server answers the same way the service does."""

    def test_the_items_route_passes_scan_through(self):
        from dataclasses import replace
        from starlette.testclient import TestClient
        from app import config
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        settings = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                           backup_dir=self.tmp / "backups")
        c = TestClient(create_app(self.db, settings, Purchasing(self.db, settings)))
        c.post("/api/auth/login", json={"username": "owner", "password": __import__("tests.helpers", fromlist=["OWNER_PW"]).OWNER_PW},
               headers={"X-Requested-With": "pharm"})
        h = {"X-Requested-With": "pharm"}
        named = cat.create_item(self.db, self.ctx, {"name_en": "Ampoule 6223009999991 5 amp", "pack_size": 1,
                                                     "public_price": 1000})
        plain = c.get("/api/items", params={"q": "6223009999991", "meta": "1"}, headers=h).json()
        self.assertEqual([r["id"] for r in plain["items"]], [named])
        scanned = c.get("/api/items", params={"q": "6223009999991", "meta": "1", "scan": "1"}, headers=h).json()
        self.assertEqual(scanned["items"], [])
        self.assertEqual(scanned["hint"]["kind"], "not_registered")

class ScanKeepsWhatTheCashierAlreadySaw(DBTestCase):
    """The manager's two findings on patch2, on the request the sale screen actually sends.

    Both are about a scan answering differently from what the cashier saw before the camera work: a label that
    used to resolve alone now came back with a twin, and a stopped item's barcode answered "on no item" instead of
    naming the real reason.
    """

    def setUp(self):
        super().setUp()
        from dataclasses import replace
        from starlette.testclient import TestClient
        from app import config
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        settings = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                           backup_dir=self.tmp / "backups")
        self.c = TestClient(create_app(self.db, settings, Purchasing(self.db, settings)))
        self.h = {"X-Requested-With": "pharm"}
        self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=self.h)

    def scan(self, code):
        r = self.c.get("/api/items", params={"q": code, "meta": "1", "scan": "1"}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_a_label_resolves_alone_and_never_with_its_e_prefixed_twin(self):
        """A label 4321 plus an E-Stock item moved in as E4321: the label the shop printed answers alone, so the
        line is decremented instead of the cashier being asked to pick between two."""
        label = cat.create_item(self.db, self.ctx, {"name_en": "Zinc 10 tab", "pack_size": 1, "public_price": 500,
                                                     "code": "4321"})
        cat.create_item(self.db, self.ctx, {"name_en": "Old E-Stock item", "pack_size": 1, "public_price": 500,
                                            "code": "E4321"})
        out = self.scan("4321")
        self.assertEqual([r["id"] for r in out["items"]], [label])

    def test_the_label_wins_whatever_case_the_scan_arrives_in(self):
        """_exact_code matches the item's code in any case and E<code> as typed. If it ever matches E<code> in any
        case too, a mixed-case scan must still answer once, with the label, and not with its twin."""
        label = cat.create_item(self.db, self.ctx, {"name_en": "Zinc 20 tab", "pack_size": 1, "public_price": 500,
                                                     "code": "ab12"})
        cat.create_item(self.db, self.ctx, {"name_en": "Old E-Stock item 2", "pack_size": 1, "public_price": 500,
                                            "code": "Eab12"})
        for code in ("ab12", "AB12", "Ab12"):
            out = self.scan(code)
            self.assertEqual([r["id"] for r in out["items"]], [label], code)

    def test_a_stopped_items_barcode_names_the_item_so_the_sale_can_say_why(self):
        """Today the plain search returns the stopped item and the sale refuses it with its reason. A scan must
        answer the same, not "on no item" - that would hide the reason behind a wrong one."""
        item = cat.create_item(self.db, self.ctx, {"name_en": "Stopped 5mg 10 tab", "pack_size": 1,
                                                    "public_price": 1000}, barcodes=["6223001111116"])
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (item,))
        plain = self.c.get("/api/items", params={"q": "6223001111116", "meta": "1"}, headers=self.h).json()
        self.assertEqual([r["id"] for r in plain["items"]], [item])       # what the cashier sees today
        out = self.scan("6223001111116")
        self.assertEqual([r["id"] for r in out["items"]], [item])
        self.assertIsNone(out["hint"])                                     # not "on no item"
        from app.core.errors import NotFound
        from app.sales.service import Sales
        sale = Sales(self.db)
        sid = sale.create(self.ctx)
        with self.assertRaises(NotFound) as caught:
            sale.add_line(self.ctx, sid, item, packs=1)                    # the sale still refuses it, with its reason
        self.assertIn("الصنف غير موجود", str(caught.exception))

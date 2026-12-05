"""M-021: importing a supplier file must not hold the write lock while it matches lines. Each test asserts the DESIRED behaviour, so a
failure here means the finding is reproduced on the pinned sha. Synthetic data only."""
import asyncio
import threading
import time
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from app import config
from app.catalog import service as cat
from app.core import people
from app.core.errors import DomainError, Forbidden, ValidationFailed
from app.finance import money, reconcile as rc
from app.inventory import service as inv
from app.procurement import suppliers as sup
from app.purchasing.importers.table import grid_to_invoice
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from tests.helpers import DBTestCase

FUT = (date.today() + timedelta(days=500)).isoformat()
PW = "Staff-Pass-2026"


class Base(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u", anthropic_api_key=None))
        self.company = cat.create_supplier(self.db, self.ctx, name="شركة تجربة", supplier_type="company")
        self.store = cat.create_supplier(self.db, self.ctx, name="مخزن تجربة", supplier_type="warehouse")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Pay tab", "public_price": 10000})
        self.n = 0

    def draft(self, sup_id, total=8000, invoice_no=None, **pay):
        self.n += 1
        i = self.p.create_manual(self.ctx, supplier_id=sup_id)
        self.p.update_header(self.ctx, i, {"invoice_no": invoice_no or f"P-{self.n}",
                                           "invoice_date": date.today().isoformat(), **pay}, None)
        self.p.add_line(self.ctx, i, {"item_id": self.item, "qty": 1, "unit_net_price": total, "line_total": total,
                                      "batch_no": f"B{self.n}", "expiry_date": FUT}, None)
        return i

    def user(self, name, role):
        people.add_user(self.db, self.ctx, username=name, full_name=name, password=PW, role_code=role)
        return self.login(name, PW)


NI = 6000


class TestM021(Base):
    def test_import_does_not_hold_write_lock_for_seconds(self):
        from tests.fixtures.make_invoices import excel_invoice
        for n in range(NI):
            cat.create_item(self.db, self.ctx, {"name_en": f"Synthetic drug {n} {n * 7}mg tab", "public_price": 1000 + n})
        rows = [(f"Synthetic drug {n} {n * 7}mg tab", 1, 0, 10, 20, 8, 8, f"L{n}", "12/2028", None) for n in range(0, NI, NI // 125)]
        data = excel_invoice(rows[:120], invoice_no="BIGIMPORT")
        waited = {"s": 0.0}
        stop = threading.Event()

        def other_writer():             # a cashier's write, tried every 10 ms during the import
            while not stop.is_set():
                t0 = time.perf_counter()
                with self.db.write_lock:
                    pass
                waited["s"] = max(waited["s"], time.perf_counter() - t0)
                time.sleep(0.01)
        th = threading.Thread(target=other_writer)
        th.start()
        t0 = time.perf_counter()
        self.p.import_file(self.ctx, data, "x.xlsx", self.company)
        total = time.perf_counter() - t0
        stop.set()
        th.join()
        print(f"M021 import {total:.2f}s waited {waited}"); self.assertLess(waited.get("s", 0), 0.5, f"import {total:.2f}s; second writer waited {waited.get('s', 0):.2f}s ({NI}-item catalog, {len(rows[:120])} lines)")


    def _csv(self, code):
        return ("Invoice No: M21-1\nCode,Item,Qty,Bonus,Public Price,Discount,Net Price,Total,Batch,Expiry\n"
                f"{code},Synthetic remap tab,10,0,40.00,0.20,32.00,320.00,P1,03/2028\nTotal,,,,,,320.00,,\n").encode()

    def _line_item(self, inv_id):
        return self.db.one("SELECT item_id, match_method FROM purchase_invoice_lines WHERE invoice_id=?", (inv_id,))

    def test_supplier_code_remapped_between_match_and_save_uses_new_item(self):
        old = cat.create_item(self.db, self.ctx, {"name_en": "Old item xx", "public_price": 1000})
        new = cat.create_item(self.db, self.ctx, {"name_en": "New item yy", "public_price": 1000})
        cat.set_supplier_code(self.db, self.ctx, self.company, "ZK9", old)
        from app.purchasing import service as ps
        real = ps.matching.match_line
        done = []

        def match_then_remap(*a, **k):      # another user re-points the code after this line was matched, before the lock
            r = real(*a, **k)
            if not done:
                done.append(1)
                cat.set_supplier_code(self.db, self.ctx, self.company, "ZK9", new)
            return r
        ps.matching.match_line = match_then_remap
        try:
            res = self.p.import_file(self.ctx, self._csv("ZK9"), "x.csv", self.company)
        finally:
            ps.matching.match_line = real
        inv_id = res
        line = self._line_item(inv_id)
        self.assertEqual(line["match_method"], "supplier_code")
        self.assertEqual(line["item_id"], new)

    def test_supplier_code_removed_after_match_is_not_kept(self):
        old = cat.create_item(self.db, self.ctx, {"name_en": "Old item xx", "public_price": 1000})
        cat.set_supplier_code(self.db, self.ctx, self.company, "ZK9", old)
        from app.purchasing import service as ps
        real = ps.matching.match_line
        done = []

        def match_then_drop(*a, **k):
            r = real(*a, **k)
            if not done:
                done.append(1)
                with self.db.transaction():
                    self.db.execute("DELETE FROM supplier_item_codes WHERE code='ZK9'")
            return r
        ps.matching.match_line = match_then_drop
        try:
            res = self.p.import_file(self.ctx, self._csv("ZK9"), "x.csv", self.company)
        finally:
            ps.matching.match_line = real
        line = self._line_item(res)
        self.assertNotEqual(line["match_method"], "supplier_code")

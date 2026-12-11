"""M-021: the supplier invoice import must not hold the write lock while it matches lines.

Synthetic data only: no real supplier, invoice, batch, price or stock.

NOT RUN by us: this workspace has no database and no test runner, so we never executed this file.
Expected command on the tree: python -m pytest tests/test_m021_import_lock.py -q
What the written review documents on 51f05e60, in the reviewer's words relayed through A: the lock
test fails there with "depths seen: [1]" and the import_file test with "expected one match at depth
0, saw [1]"; after the patch both pass, duplicate_file included. That result is the reviewer's, not
ours. The written review does not cover the two guards at the end and contains no injected fault;
the guards read a source file and watch two write entry points, so they need no extra database.
"""

from __future__ import annotations

import contextlib
import inspect
import re
from decimal import Decimal
from unittest import mock

from app.core.errors import Conflict                              # service.py:26 @51f05e60
from app.purchasing.model import ExtractedInvoice, ExtractedLine  # model.py:47, :28 @51f05e60
from app.purchasing.service import Purchasing                     # service.py:93 @51f05e60
from .helpers import DBTestCase                                   # tests/helpers.py:74

# 34 bytes of UTF-8, synthetic: one header row and one line, the reviewer's fixture.
CSV_BYTES = b"item,qty,total\nDEMO-ITEM 500,10,400\n"


def _line(i: int) -> ExtractedLine:
    """One synthetic line. Nothing here comes from a real supplier or a real invoice."""
    return ExtractedLine(
        raw_name=f"ITEM-TEST-{i:03d}", raw_code=f"T{i:04d}", raw_barcode=None,
        qty=10, bonus_qty=0,
        public_price=Decimal("10.00"), discount_pct=Decimal("0"),
        unit_net_price=Decimal("9.00"), tax_amount=Decimal("0"), line_total=Decimal("90.00"),
        batch_no=f"BT-{i:03d}", expiry_date="2027-12-31", expiry_precision="day",
    )


def _extraction(n_lines: int = 120) -> ExtractedInvoice:
    return ExtractedInvoice(
        method="structured",      # model.py:48 @51f05e60 - structured | pdf_text | ai_vision
        supplier_name="مورد تجريبي", invoice_no="TEST-0001", invoice_date="2026-12-01",
        declared_total=Decimal("10800.00"),
        lines=[_line(i) for i in range(1, n_lines + 1)],
    )


def _no_ai(*args, **kwargs):
    raise AssertionError("the AI reader was called: a CSV must never reach the vision path")


def _service(db) -> Purchasing:
    # service.py:94 @51f05e60 __init__(db, settings=None, ai_extract=None). The provider is only
    # reached by import_file for images and scanned PDFs (:171-180 @51f05e60), never below.
    return Purchasing(db, ai_extract=lambda *a, **k: None)


@contextlib.contextmanager
def _watching(db, svc, depths: list[int]):
    """Count transaction depth, and record the depth of every _apply_match call."""
    depth = {"now": 0}
    real_transaction = db.transaction
    real_match = svc._apply_match                                  # service.py:293 @51f05e60

    @contextlib.contextmanager
    def counting_transaction(*args, **kwargs):
        depth["now"] += 1
        try:
            with real_transaction(*args, **kwargs):
                yield
        finally:
            depth["now"] -= 1

    def spy_match(ctx_, row, supplier_id):
        depths.append(depth["now"])
        return real_match(ctx_, row, supplier_id)

    with mock.patch.object(db, "transaction", counting_transaction), \
            mock.patch.object(svc, "_apply_match", spy_match):
        yield


def _import(svc, ctx, n_lines: int = 120) -> str:
    """Run the private import path that takes the write lock.

    import_file(...) :149 @51f05e60 reads the file, then calls _create_from_extraction(...) at
    :182, and that method (:217) is the one that opens the write transaction at :240 - the block
    the proposal is about, lines 236-292. This helper calls that method directly with
    file_id=None, which proves the lock only. The test at the end goes through import_file.

    kind is the *file type* from files.sniff (:157 @51f05e60), not an invoice type.
    _create_from_extraction writes it to purchase_invoices.source_type (:264) and branches on it
    nowhere. "manual" is the value this file uses when a person types the invoice instead of
    uploading one (create_manual, :214-215), which is the shape built here.
    """
    return svc._create_from_extraction(ctx, _extraction(n_lines), "manual", None, None)


class M021ImportLockTest(DBTestCase):
    """The fixtures are a base class (tests/helpers.py:74), not pytest fixtures."""

    def test_matching_does_not_run_inside_the_write_transaction(self):
        """Fails at 51f05e60 (every _apply_match call happens at transaction depth 1), passes after."""
        svc = _service(self.db)
        depths: list[int] = []

        with _watching(self.db, svc, depths):
            _import(svc, self.ctx, 120)

        assert depths, "no line was matched - the test is not exercising the import"
        assert max(depths) == 0, (
            f"catalog matching ran inside the write transaction, depths seen: {sorted(set(depths))}"
        )

    def test_import_still_writes_every_line_and_one_totals_pass(self):
        """Guard: the patch must not change the committed result (120 lines, one totals pass)."""
        svc = _service(self.db)
        seen = {"lines": 0, "totals": 0}

        real_insert, real_totals = svc._insert_line, svc._refresh_totals   # :301, :309 @51f05e60

        def spy_insert(row):
            seen["lines"] += 1
            return real_insert(row)

        def spy_totals(ctx_, inv_id):
            seen["totals"] += 1
            return real_totals(ctx_, inv_id)

        with mock.patch.object(svc, "_insert_line", spy_insert), \
                mock.patch.object(svc, "_refresh_totals", spy_totals):
            inv_id = _import(svc, self.ctx, 120)

        assert seen == {"lines": 120, "totals": 1}
        assert inv_id

    def test_failed_import_leaves_no_invoice(self):
        """Guard: still all-or-nothing. Passes before and after the patch; it protects the property.

        The serial counter is written inside the same transaction (service.py:252-257 @51f05e60),
        before the line that fails here, so a rolled-back import must leave it exactly where it was.
        """
        svc = _service(self.db)
        calls = {"n": 0}
        real_insert = svc._insert_line

        def fail_on_line_60(row):
            calls["n"] += 1
            if calls["n"] == 60:
                raise RuntimeError("synthetic failure on line 60")
            return real_insert(row)

        # The whole counter table, not db.one: the fixture may hold more than one branch, and
        # kind='purchase' alone would then hand back an arbitrary row. Same query shape as the
        # repository's own test_purchase_serial.py:53 - kind='purchase', no assumed org or branch.
        counter_sql = "SELECT org_id, branch_id, next_no FROM branch_counters WHERE kind='purchase'"
        before = {tuple(r) for r in self.db.all(counter_sql)}

        with mock.patch.object(svc, "_insert_line", fail_on_line_60), \
                self.assertRaises(RuntimeError):
            _import(svc, self.ctx, 120)

        left = self.db.one(
            "SELECT count(*) c FROM purchase_invoices WHERE org_id=? AND supplier_name_raw=?",
            (self.ctx.org_id, "مورد تجريبي"))["c"]          # column written at :259 @51f05e60
        assert left == 0

        after = {tuple(r) for r in self.db.all(counter_sql)}
        # Both shapes are asserted on purpose: a row that existed must be unchanged, and a row that
        # did not exist before must not be left behind by the failed import. before == after covers
        # both without assuming which one the fixture starts in.
        assert after == before, (
            f"the failed import moved the purchase serial counter: before={sorted(before)} "
            f"after={sorted(after)}")

    def test_import_file_runs_matching_outside_the_lock_and_refuses_the_same_file_twice(self):
        """The public path: one CSV line, matching at depth 0, the same bytes refused as a duplicate."""
        svc = Purchasing(self.db, ai_extract=_no_ai)     # a CSV must not reach the AI reader
        depths: list[int] = []

        with _watching(self.db, svc, depths):
            inv_id = svc.import_file(self.ctx, CSV_BYTES, "inv.csv")   # :149 @51f05e60

        assert depths == [0], f"expected one match at depth 0, saw {depths}"

        head = self.db.one("SELECT source_type FROM purchase_invoices WHERE id=?", (inv_id,))
        assert head["source_type"] == "csv"              # files.sniff on ".csv", :38-39 @51f05e60
        written = self.db.one("SELECT count(*) c FROM purchase_invoice_lines WHERE invoice_id=?",
                              (inv_id,))["c"]
        assert written == 1

        with self.assertRaises(Conflict) as caught:      # the duplicate check, :162-167 @51f05e60
            svc.import_file(self.ctx, CSV_BYTES, "inv.csv")
        assert caught.exception.code == "duplicate_file"

        # and the same file again, straight at the method that re-checks under the write lock
        file_id = self.db.one("SELECT source_file_id FROM purchase_invoices WHERE id=?",
                              (inv_id,))["source_file_id"]   # column at :260 @51f05e60
        with self.assertRaises(Conflict) as under_lock:      # :241-250 @51f05e60
            svc._create_from_extraction(self.ctx, _extraction(1), "manual", file_id, None)
        assert under_lock.exception.code == "duplicate_file"

    def test_catalog_matching_module_never_writes(self):
        """Guard: the patch moves matching outside the write transaction, so matching.py must stay a read.

        At 51f05e60 app/catalog/matching.py holds no SQL write statement at all: no INSERT, UPDATE,
        DELETE or REPLACE, and its only execute() is a read, conn.execute("PRAGMA data_version")
        (:212). The patterns below look for SQL shapes, not for the bare words: the module calls
        set.update(...) at :73, :75, :108, :109, :538, :570 and its docstring at :275 says "update 1:",
        and a bare-word grep fails on those on the unmodified file.
        """
        from app.catalog import matching          # the module the service imports
        source = inspect.getsource(matching)
        write_sql = re.compile(
            r"\b(?:insert\s+into|replace\s+into|update\s+[A-Za-z_][\w.]*\s+set|delete\s+from"
            r"|drop\s+table|alter\s+table|create\s+table|create\s+index)\b",
            re.I,
        )
        write_call = re.compile(r"\bdb\.(?:execute|transaction)\s*\(")
        sql = sorted(set(write_sql.findall(source)))
        calls = sorted(set(write_call.findall(source)))
        assert not sql, f"app/catalog/matching.py now contains SQL writes: {sql}"
        assert not calls, f"app/catalog/matching.py now calls the write surface: {calls}"

    def test_no_write_runs_while_matching(self):
        """Guard: the match must stay a read whichever file the write is written in.

        The source check above only sees app/catalog/matching.py. A transaction opened inside
        _apply_match, by matching itself or by any helper it calls, commits on its own and leaves a
        partial write behind a failed import; the depth test above does not see it (it records the
        depth at _apply_match entry) and neither does a source grep. This one watches the two write
        entry points while the match is on the stack.
        """
        svc = _service(self.db)
        real_execute, real_transaction = self.db.execute, self.db.transaction
        real_match = svc._apply_match
        inside = {"n": 0}
        seen: list[tuple[str, str]] = []

        def spy_execute(sql, params=()):
            if inside["n"]:
                seen.append(("execute", sql))
            return real_execute(sql, params)

        @contextlib.contextmanager
        def spy_transaction():
            if inside["n"]:
                seen.append(("transaction", ""))
            with real_transaction():
                yield

        def spy_match(ctx_, row, supplier_id):
            inside["n"] += 1
            try:
                return real_match(ctx_, row, supplier_id)
            finally:
                inside["n"] -= 1

        with mock.patch.object(self.db, "execute", spy_execute), \
                mock.patch.object(self.db, "transaction", spy_transaction), \
                mock.patch.object(svc, "_apply_match", spy_match):
            _import(svc, self.ctx, 20)

        assert not seen, f"a write ran inside catalog matching: {seen[:3]}"

    def test_a_duplicate_file_is_refused_before_the_matching_runs(self):
        """v5.5 (P3-2): the same file twice is refused before any line is matched, not after it.

        Without the early check the second call matched every line and only then reached the check
        under the write lock. The spy records _apply_match calls, so a refusal that still matched
        leaves depths behind and fails here.
        """
        svc = Purchasing(self.db, ai_extract=_no_ai)
        inv_id = svc.import_file(self.ctx, CSV_BYTES, "inv.csv")
        file_id = self.db.one("SELECT source_file_id FROM purchase_invoices WHERE id=?",
                              (inv_id,))["source_file_id"]

        depths: list[int] = []
        with _watching(self.db, svc, depths):
            with self.assertRaises(Conflict) as caught:
                svc._create_from_extraction(self.ctx, _extraction(120), "manual", file_id, None)

        assert caught.exception.code == "duplicate_file"
        assert depths == [], f"matching ran before the duplicate refusal: depths seen: {depths[:5]}"

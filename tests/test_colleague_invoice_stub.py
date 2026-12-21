"""UI P1-1 (full review 15/12/2026): a colleague's invoice is not silently missing from the two invoice searches.

A person who may not open it learns that it exists and who sold it — number, time and seller only, never its
items, amounts or customer — and opens it on its own page with the approval he always needed."""
from tests.test_people import People

STUB_KEYS = {"id", "sale_no", "status", "completed_at", "seller", "other_seller"}


class TestColleagueInvoice(People):
    def test_colleague_invoice_is_not_silently_missing_from_return_search(self):
        other = self.sell(ctx=self.ph)
        found = self.s.find_for_return(self.asst, str(other["sale_no"]))
        self.assertEqual(len(found), 1, found)
        stub = found[0]
        self.assertEqual(stub["id"], other["id"])
        self.assertTrue(stub["other_seller"])
        self.assertEqual(stub["seller"], "Pharmacist")
        self.assertEqual(set(stub), STUB_KEYS)                    # no lines, total, paid_*, customer
        for k in ("lines", "total", "paid_cash", "paid_card", "on_credit", "customer", "customer_id"):
            self.assertNotIn(k, stub)

    def test_the_sales_list_by_number_says_who_sold_it_and_nothing_more(self):
        other = self.sell(ctx=self.ph)
        self.assertEqual(self.s.list_sales(self.asst, sale_no=other["sale_no"]), [])   # other callers: old shape
        rows = self.s.list_sales(self.asst, sale_no=other["sale_no"], with_colleagues=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0]), STUB_KEYS)
        self.assertEqual(rows[0]["seller"], "Pharmacist")

    def test_own_and_supervisor_views_are_unchanged(self):
        mine, other = self.sell(ctx=self.asst), self.sell(ctx=self.ph)
        full = self.s.find_for_return(self.asst, str(mine["sale_no"]))
        self.assertEqual(full[0]["id"], mine["id"])
        self.assertNotIn("other_seller", full[0])
        self.assertIn("lines", full[0])
        m = self.s.find_for_return(self.mgr, str(other["sale_no"]))         # sales.totals: the whole invoice
        self.assertNotIn("other_seller", m[0])
        self.assertIn("total", m[0])
        self.assertNotIn("other_seller", self.s.list_sales(self.mgr, sale_no=other["sale_no"], with_colleagues=True)[0])

    def test_an_item_code_or_customer_search_lists_no_colleague_lines(self):
        self.sell(ctx=self.ph)
        self.assertEqual(self.s.find_for_return(self.asst, "6221025012345"), [])     # the item's barcode

    def test_global_search_still_answers_for_a_colleague_number(self):
        from app.core import unified_search
        other = self.sell(ctx=self.ph)
        unified_search.search(self.db, self.asst, str(other["sale_no"]))            # was a 500 (KeyError)

    def test_a_day_list_never_carries_stubs(self):
        self.sell(ctx=self.ph)
        mine = self.sell(ctx=self.asst)
        self.assertEqual([r["id"] for r in self.s.list_sales(self.asst)], [mine["id"]])

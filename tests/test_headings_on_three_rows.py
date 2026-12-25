"""A supplier's program that prints its list and saves the print as Excel (25/12/2026): the headings stand on three rows, one under the other, the names one
column beside theirs. No column was found, and the five rows shown to choose from were the names of the branch and the store. Invented names and prices."""
import unittest
from datetime import timedelta

from app.procurement import supplier_lists as sl
from tests.test_supplier_lists import TODAY, Base, xlsx

N = None
REPORT = [[N, N, N, N, "كتالوج الأصناف"], ["فرع كذا"], ["المخازن"], [N, N, N, N, "سعر الصيدلي"], [N, "الخصم الصيدلي", N, N, N, "سعر جمهور"],
          ["الزون", N, "الاجمالي", "الكمية", N, N, N, N, "اسم الصنف"], [N, N, N, N, N, N, "الفرع"], [N, N, N, N, N, N, "شركة كذا"],
          ["Z 1", 25, 150, 2, 75, 100, N, "Zedocal 500 mg 20 tab -100ج", N, 1], ["Z 2", 30.5, 41.7, 1, 41.7, 60, N, "Norvexin 10 mg 30 tab -60ج", N, 2],
          [N, N, 191.7, N, N, N, "اجمالي"], [N, N, N, N, N, N, "شركة أخرى"], ["Z 3", 20, 8, 1, 8, 10, N, "Zanplain 5 mg 10 tab -10ج", N, 3]]


class TestAReportSavedAsExcel(Base):
    def read(self, rows, **kw):
        return sl.read_file(self.db, self.ctx, supplier_id=self.s1, data=xlsx(rows, head=None), file_name="l.xlsx", **kw)

    def test_its_columns_are_found_and_shown_over_their_own(self):
        r = self.read(REPORT)
        self.assertEqual((r["ready"], r["source"], r["columns"]), (True, "read", {"1": "discount_pct", "5": "public_price", "7": "raw_name"}))
        self.assertEqual((r["lines"], [(x["raw_name"], x["real_bp"], x["net_price"]) for x in r["first"][:2]]),
                         (3, [("Zedocal 500 mg 20 tab -100ج", 2500, 7500), ("Norvexin 10 mg 30 tab -60ج", 3050, 4170)]))
        self.assertEqual({j: h for j, h in enumerate(r["header"]) if h}, {0: "الزون", 1: "الخصم الصيدلي", 2: "الاجمالي", 3: "الكمية", 4: "سعر الصيدلي", 5: "سعر جمهور", 7: "اسم الصنف"})
        self.assertEqual([x[7] for x in r["sample"]], ["Zedocal 500 mg 20 tab -100ج", "Norvexin 10 mg 30 tab -60ج", "Zanplain 5 mg 10 tab -10ج"])      # five lines of the list, not of its titles

    def test_it_is_kept_and_its_lines_find_their_items(self):
        lid = self.keep(REPORT, head=None, day=TODAY - timedelta(days=1))
        self.assertEqual([(l["item_id"], l["match_status"]) for l in self.kept(lid)], [(self.zed, "auto"), (self.nor, "auto"), (None, "unmatched")])
        dearer = [[*r[:1], r[1] + 1, *r[2:]] if isinstance(r[-1], int) else r for r in REPORT]
        again = self.read(dearer)
        self.assertEqual((again["source"], again["columns"], again["first"][0]["real_bp"]), ("remembered", {"1": "discount_pct", "5": "public_price", "7": "raw_name"}, 2600))

    def test_a_row_that_holds_a_number_is_no_heading(self):
        """A file with no headings: a name that says «خصم» and one that says «الصنف» make no header, and the person names the columns, as before."""
        r = self.read([["Zedocal اسم الصنف", 100, 25], ["Norvexin 10 mg", 60, 30, "خصم للكمية"], ["Zanplain 5 mg", 10, 20]])
        self.assertEqual((r["ready"], r["source"], len(r["sample"])), (False, "none", 3))


if __name__ == "__main__":
    unittest.main()

"""«الليستة والمقارنة» (owner 22/12/2026): a supplier's list read, tied to our items, and the suppliers' real discounts
side by side. Every name, price and discount here is invented."""
import io
from datetime import date, timedelta

from openpyxl import Workbook

from app.catalog import service as cat
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.messages import MESSAGES
from app.core import accounts
from app.procurement import purchase_plan as pp
from app.procurement import supplier_lists as sl
from tests.test_api import APICase, H
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase

HEAD = ["الكود", "اسم الصنف", "سعر الجمهور", "الخصم"]


def xlsx(rows, head=HEAD, title="ورقة1", more=None):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in ([head] if head else []) + rows:
        ws.append(r)
    for t, rr in (more or {}).items():
        w = wb.create_sheet(t)
        for r in rr:
            w.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


class Base(PlanBase):
    def setUp(self):
        super().setUp()
        sl.set_enabled(self.db, self.ctx, True)
        self.zed = self.item("Zedocal 500 mg 20 tab", public_price=10000)
        self.nor = self.item("Norvexin 10 mg 30 tab", public_price=6000)

    def keep(self, rows, supplier=None, day=TODAY, head=HEAD, match=True, **kw):
        r = sl.save(self.db, self.ctx, supplier_id=supplier or self.s1, data=xlsx(rows, head), file_name="l.xlsx",
                    list_date=day.isoformat(), today=TODAY, **kw)
        while match and sl.match_next(self.db, self.ctx, r["id"])["left"]:
            pass
        return r["id"]

    def cmp(self, **kw):
        kw.setdefault("scope", "all")
        return sl.compare(self.db, self.ctx, today=TODAY, **kw)

    def row(self, item, **kw):
        return next(r for r in self.cmp(**kw)["rows"] if r["item_id"] == item)

    def kept(self, lid):
        return [dict(r) for r in self.db.all("SELECT * FROM supplier_list_lines WHERE list_id=? ORDER BY line_no",
                                             (lid,))]


class TestReading(Base):
    def read(self, data, name="l.xlsx", **kw):
        return sl.read_file(self.db, self.ctx, supplier_id=self.s1, data=data, file_name=name, **kw)

    def test_the_columns_are_found_under_a_title(self):
        data = xlsx([["ليستة شهر كذا", None, None, None], HEAD, [1, "Zedocal 500 mg 20 tab", 100, 25],
                     [None, "حرف N", None, None], [2, "Norvexin 10 mg 30 tab", 60, 30.5]], head=None)
        r = self.read(data)
        self.assertTrue(r["ready"])
        self.assertEqual(r["columns"], {"0": "raw_code", "1": "raw_name", "2": "public_price", "3": "discount_pct"})
        self.assertEqual((r["lines"], r["skipped"]), (2, 1))
        self.assertEqual([x["real_bp"] for x in r["first"]], [2500, 3050])
        self.assertEqual(r["first"][1]["net_price"], 4170)                 # 60.00 less 30.5%

    def test_a_name_and_a_discount_are_enough_and_nothing_is_kept_by_reading(self):
        r = self.read("الصنف;الخصم\nZedocal 500 mg 20 tab;٢٥٪\n".encode("utf-8"), "l.csv")
        self.assertTrue(r["ready"])
        self.assertEqual(r["first"][0]["real_bp"], 2500)
        self.assertEqual(self.db.one("SELECT count(*) n FROM supplier_lists")["n"], 0)

    def test_a_column_of_fractions_is_percent_and_a_written_percent_is_not_multiplied(self):
        self.assertEqual([x["real_bp"] for x in self.read(xlsx([[1, "Aaa", 100, 0.25], [2, "Bbb", 100, 0.305]]))
                          ["first"]], [2500, 3050])
        self.assertEqual(self.read(xlsx([[1, "Aaa", 100, "0.5%"]]))["first"][0]["real_bp"], 50)

    def test_price_after_discount_is_a_net_price_and_never_the_discount(self):
        r = self.read(xlsx([["Aaa", 100, 72]], head=["الصنف", "السعر", "السعر بعد الخصم"]))
        self.assertEqual(r["columns"], {"0": "raw_name", "1": "public_price", "2": "unit_net_price"})
        self.assertEqual((r["first"][0]["net_price"], r["first"][0]["real_bp"]), (7200, 2800))

    def test_the_official_pharmacist_price_does_not_lower_a_written_discount(self):
        r = self.read(xlsx([["Aaa", 100, 80, 35]], head=["الصنف", "سعر الجمهور", "سعر الصيدلي", "الخصم"]))
        self.assertNotIn("unit_net_price", r["columns"].values())
        self.assertEqual((r["first"][0]["real_bp"], r["split"]), (3500, 0))

    def test_an_extra_discount_never_takes_the_place_of_the_discount(self):
        r = self.read(xlsx([["Aaa", 100, 3, 25]], head=["الصنف", "سعر الجمهور", "خصم إضافي", "الخصم"]))
        self.assertEqual(r["first"][0]["real_bp"], 2500)
        self.assertEqual(r["discount_columns"], 2)                     # the screen asks the person to look

    def test_a_net_price_that_disagrees_with_the_discount_takes_the_lower_one(self):
        head = ["الصنف", "سعر الجمهور", "الخصم", "الصافي"]
        r = self.read(xlsx([["Aaa", 100, 40, 80], ["Bbb", 100, 25, 74.99], ["Ccc", 100, 20, 60]], head=head))
        self.assertEqual([(x["real_bp"], x["net_price"]) for x in r["first"]],
                         [(2000, 8000), (2500, 7499), (2000, 8000)])
        self.assertEqual(r["split"], 2)

    def test_free_boxes_count_only_when_the_offer_is_written_in_full(self):
        head = ["الصنف", "سعر الجمهور", "الخصم", "بونص"]
        r = self.read(xlsx([["Aaa", 100, 20, "10+2"], ["Bbb", 100, 20, 2], ["Ccc", 100, 20, 0]], head=head))
        a, b, c = r["first"]
        self.assertEqual(a["real_bp"], 3333)                           # 10 boxes at 80.00 for 12 worth 100.00
        self.assertEqual((b["real_bp"], b["offer_bonus"], b["offer_note"]), (2000, 0, "2"))
        self.assertEqual((c["real_bp"], c["offer_note"]), (2000, None))

    def test_impossible_prices_are_marked(self):
        head = ["الصنف", "سعر الجمهور", "الصافي"]
        r = self.read(xlsx([["Aaa", 100, 0], ["Bbb", 100, 130], ["Ccc", 100, 70], ["Ddd", 100, "غير متاح"]], head=head))
        self.assertEqual([x["problem"] for x in r["first"]], ["zero_price", "above_public", None])
        self.assertEqual((r["problems"], r["skipped"]), (2, 1))

    def test_a_damaged_number_never_stops_the_file(self):
        r = self.read(xlsx([["Aaa", 100, 1e30], ["Bbb", 1e30, 70], ["Ccc", 100, 70]], head=["الصنف", "سعر الجمهور", "الصافي"]))
        self.assertEqual([(x["problem"], x["real_bp"]) for x in r["first"]], [("price", None), ("price", None), (None, 3000)])

    def test_an_impossible_public_price_is_never_the_best(self):
        self.keep([[1, "Zedocal 500 mg 20 tab", 0, 50], [2, "Norvexin 10 mg 30 tab", None, 50]])
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 20]], supplier=self.s2)
        z = self.row(self.zed)
        self.assertEqual((z["offers"][self.s1]["why_not"], z["best"]), ("price", self.s2))
        self.assertEqual(self.row(self.nor)["best"], self.s1, "a price that is simply not written is not a wrong price")

    def test_a_file_with_no_header_is_read_by_the_columns_the_person_names(self):
        data = xlsx([["Zedocal 500 mg 20 tab", 100, 25], ["Norvexin 10 mg 30 tab", 60, 30]], head=None)
        self.assertFalse(self.read(data)["ready"])
        r = self.read(data, mapping={"0": "raw_name", "1": "public_price", "2": "discount_pct"})
        self.assertEqual(r["lines"], 2)                                # the first row is a line too

    def test_bad_column_choices_are_refused(self):
        data = xlsx([[1, "Aaa", 100, 25]])
        for bad in ({"0": "raw_name", "1": "raw_name"}, {"9": "raw_name"}, {"0": "qty"}, {"x": "raw_name"}, [1]):
            with self.subTest(bad=bad), self.assertRaises(ValidationFailed) as e:
                self.read(data, mapping=bad)
            self.assertEqual(str(e.exception), MESSAGES["suplist.columns_invalid"]["ar"])

    def test_the_sheet_can_be_chosen(self):
        data = xlsx([[1, "Aaa", 100, 25], [2, "Bbb", 100, 25]], more={"عروض": [HEAD, [1, "Ccc", 100, 40]]})
        self.assertEqual(self.read(data)["sheets"], ["ورقة1", "عروض"])
        self.assertEqual(self.read(data, sheet="عروض")["first"][0]["raw_name"], "Ccc")
        with self.assertRaises(ValidationFailed):
            self.read(data, sheet="لا")

    def test_files_that_are_no_list_are_refused(self):
        for data, name in ((b"", "l.csv"), (b"%PDF-1.4 x", "l.pdf"), (b"\x89PNG\r\n\x1a\n", "l.png")):
            with self.subTest(name=name), self.assertRaises(ValidationFailed):
                self.read(data, name)


class TestKeeping(Base):
    def test_a_newer_list_replaces_and_an_older_one_is_refused(self):
        first = self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]], day=TODAY - timedelta(days=3))
        second = self.keep([[1, "Zedocal 500 mg 20 tab", 100, 28]])
        self.assertEqual(self.row(self.zed)["offers"][self.s1]["bp"], 2800)
        self.assertEqual(self.db.one("SELECT status FROM supplier_lists WHERE id=?", (first,))["status"], "replaced")
        with self.assertRaises(Conflict) as e:
            self.keep([[1, "Zedocal 500 mg 20 tab", 100, 20]], day=TODAY - timedelta(days=1))
        self.assertEqual(e.exception.code, "newer_list")
        self.assertEqual(sl.overview(self.db, self.ctx, today=TODAY)["lists"][0]["id"], second)

    def test_the_same_file_again_is_the_same_list(self):
        rows = [[1, "Zedocal 500 mg 20 tab", 100, 25]]
        data = xlsx(rows)
        a, b = (sl.save(self.db, self.ctx, supplier_id=self.s1, data=data, file_name="l.xlsx",
                        list_date=TODAY.isoformat(), today=TODAY) for _ in range(2))
        self.assertEqual((a["id"], a["already_saved"], b["already_saved"]), (b["id"], False, True))

    def test_the_columns_chosen_once_are_used_for_the_next_list(self):
        head = ["م", "بيان الأصناف", "س", "خ"]
        chosen = {"1": "raw_name", "2": "public_price", "3": "discount_pct"}
        # the header has no name we know, so the file starts as a table without one: the person names its columns
        self.assertFalse(sl.read_file(self.db, self.ctx, supplier_id=self.s1, file_name="l.xlsx",
                                      data=xlsx([[1, "Aaa", 100, 25]], head=head))["ready"])
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]], head=head, mapping=chosen, day=TODAY - timedelta(days=1))
        again = sl.read_file(self.db, self.ctx, supplier_id=self.s1, file_name="l.xlsx",
                             data=xlsx([[1, "Aaa", 100, 31]], head=head))
        self.assertEqual((again["source"], again["first"][0]["real_bp"]), ("remembered", 3100))
        other = sl.read_file(self.db, self.ctx, supplier_id=self.s2, file_name="l.xlsx",
                             data=xlsx([[1, "Aaa", 100, 31]], head=head))
        self.assertFalse(other["ready"], "one supplier's columns are not another's")

    def test_dates_and_suppliers_are_checked(self):
        data = xlsx([[1, "Aaa", 100, 25]])

        def go(**kw):
            return sl.save(self.db, self.ctx, **{"supplier_id": self.s1, "data": data, "file_name": "l.xlsx",
                                                 "list_date": TODAY.isoformat(), "today": TODAY, **kw})
        for kw, err, key in (({"list_date": ""}, ValidationFailed, "date_invalid"),
                             ({"list_date": (TODAY + timedelta(days=1)).isoformat()}, ValidationFailed, "date_future"),
                             ({"supplier_id": "x"}, NotFound, "supplier_missing"),
                             ({"data": xlsx([["حرف N"]], head=None)}, ValidationFailed, "columns_needed"),
                             ({"data": xlsx([[1, "Aaa", 100, None]])}, ValidationFailed, "no_lines")):
            with self.subTest(key=key), self.assertRaises(err) as e:
                go(**kw)
            self.assertEqual(str(e.exception), MESSAGES[f"suplist.{key}"]["ar"])
        with self.db.transaction():
            self.db.execute("UPDATE suppliers SET is_active=0 WHERE id=?", (self.s1,))
        with self.assertRaises(ValidationFailed):
            go()

    def test_only_the_last_three_lists_keep_their_lines(self):
        ids = [self.keep([[1, "Aaa", 100, 10 + k]], day=TODAY - timedelta(days=9 - k)) for k in range(5)]
        n = {r["list_id"] for r in self.db.all("SELECT DISTINCT list_id FROM supplier_list_lines")}
        self.assertEqual(n, set(ids[-3:]))
        self.assertEqual(self.db.one("SELECT count(*) n FROM supplier_lists")["n"], 5)

    def test_a_removed_list_leaves_the_comparison(self):
        lid = self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]])
        sl.remove(self.db, self.ctx, lid)
        self.assertEqual(self.cmp()["rows"], [])
        with self.assertRaises(NotFound):
            sl.remove(self.db, self.ctx, lid)


class TestTying(Base):
    def test_barcode_and_the_exact_name_are_tied_and_a_different_strength_is_not(self):
        cat.add_barcode(self.db, self.ctx, self.zed, "6220000000017")
        lid = self.keep([[1, "ZEDOCAL TABS", "6220000000017", 100, 25], [2, "Norvexin 10 mg 30 tab", None, 60, 30],
                         [3, "Norvexin 20 mg 30 tab", None, 60, 30]],
                        head=["كود", "الصنف", "باركود", "سعر الجمهور", "خصم"])
        got = [(x["match_status"], x["item_id"]) for x in self.kept(lid)]
        self.assertEqual(got[:2], [("auto", self.zed), ("auto", self.nor)])
        self.assertNotIn(got[2][0], ("auto", "confirmed"), "another strength is another item")

    def test_a_guess_is_not_in_the_comparison_until_a_person_confirms_and_then_it_is_remembered(self):
        lid = self.keep([[1, "Zedocl 500 mg 20 tab", 100, 25]])
        self.assertEqual(self.kept(lid)[0]["match_status"], "suggested")
        self.assertEqual(self.cmp()["rows"], [])
        page = sl.lines(self.db, self.ctx, lid)
        self.assertEqual((page["total"], page["rows"][0]["candidates"][0]["item_id"]), (1, self.zed))
        out = sl.decide(self.db, self.ctx, lid, page["rows"][0]["id"], item_id=self.zed)
        self.assertEqual((out["lines"], out["tied"], out["suggested"]), (1, 1, 0))
        self.assertEqual(self.row(self.zed)["best"], self.s1)
        nxt = self.keep([[1, "Zedocl 500 mg 20 tab", 100, 27]])
        self.assertEqual(self.kept(nxt)[0]["match_status"], "auto")
        self.assertEqual(self.row(self.zed)["offers"][self.s1]["bp"], 2700)

    def test_a_corrected_barcode_does_not_come_back_with_the_next_list(self):
        cat.add_barcode(self.db, self.ctx, self.zed, "6220000000017")
        head, row = ["الصنف", "باركود", "خصم"], ["Norvexin 10 mg", "6220000000017", 25]      # his file has the wrong one
        lid = self.keep([row], head=head, day=TODAY - timedelta(days=1))
        sl.decide(self.db, self.ctx, lid, self.kept(lid)[0]["id"], item_id=self.nor)
        self.assertEqual(self.kept(self.keep([row], head=head))[0]["item_id"], self.nor)

    def test_not_ours_stays_so_on_the_next_list(self):
        lid = self.keep([[1, "Something Else Entirely", 100, 25]], day=TODAY - timedelta(days=1))
        sl.decide(self.db, self.ctx, lid, self.kept(lid)[0]["id"], none=True)
        nxt = self.keep([[1, "Something Else Entirely", 100, 26]])
        self.assertEqual(self.kept(nxt)[0]["match_status"], "none")

    def test_bad_decisions_are_refused(self):
        lid = self.keep([[1, "Zedocl 500 mg 20 tab", 100, 25]])
        line = self.kept(lid)[0]["id"]
        for args, err in (({}, ValidationFailed), ({"item_id": self.zed, "none": True}, ValidationFailed),
                          ({"item_id": "nope"}, NotFound)):
            with self.subTest(args=args), self.assertRaises(err):
                sl.decide(self.db, self.ctx, lid, line, **args)
        with self.assertRaises(NotFound):
            sl.decide(self.db, self.ctx, lid, "nope", item_id=self.zed)

    def test_matching_goes_on_from_where_it_stopped(self):
        lid = self.keep([[k, f"Brandname{chr(97 + k)} 5 mg", 100, 25] for k in range(7)], match=False)
        a = sl.match_next(self.db, self.ctx, lid, limit=3)
        self.assertEqual((a["matched"], a["left"]), (3, 4))
        b = sl.match_next(self.db, self.ctx, lid, limit=10)
        self.assertEqual((b["matched"], b["left"]), (4, 0))


class TestComparison(Base):
    def test_the_highest_real_discount_is_best_and_a_bonus_can_win(self):
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 30, None]], head=HEAD + ["بونص"])
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25, "10+1"]], supplier=self.s2, head=HEAD + ["بونص"])
        r = self.row(self.zed)
        self.assertEqual(r["best"], self.s2)                           # 25% and 1 free in 11 = 31.82%
        o = r["offers"][self.s2]
        self.assertEqual((o["bp"], o["box"], o["offer"]), (3182, 6818, "10+1"))
        self.assertEqual({x["supplier_id"]: x["best_for"] for x in self.cmp()["lists"]}, {self.s1: 0, self.s2: 1})

    def test_equal_discounts_take_the_cheaper_box(self):
        self.keep([[1, "Zedocal 500 mg 20 tab", 110, 25]])
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]], supplier=self.s2)
        self.assertEqual(self.row(self.zed)["best"], self.s2)

    def test_prices_that_cannot_be_trusted_are_shown_and_never_best(self):
        head = HEAD + ["الصلاحية"]
        far, near = (TODAY + timedelta(days=400)), (TODAY + timedelta(days=60))
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 60, near], [2, "Norvexin 10 mg 30 tab", 60, 70, far]], head=head)
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 20, far], [2, "Norvexin 10 mg 30 tab", 60, 25, far]],
                  supplier=self.s2, head=head)
        z = self.row(self.zed)
        self.assertEqual((z["offers"][self.s1]["why_not"], z["best"]), ("near_expiry", self.s2))
        self.assertEqual(self.row(self.nor)["best"], self.s1)
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)       # the owner's own switch, 60%
        n = self.row(self.nor)
        self.assertEqual((n["offers"][self.s1]["why_not"], n["best"]), ("implausible", self.s2))

    def test_a_box_priced_far_from_ours_or_a_wild_offer_is_never_best(self):
        head = HEAD + ["بونص"]
        self.keep([[1, "Zedocal 500 mg 20 tab", 250, 60, None], [2, "Norvexin 10 mg 30 tab", 60, 95, None]], head=head)
        self.keep([[1, "Zedocal 500 mg 20 tab", 110, 30, None], [2, "Norvexin 10 mg 30 tab", 60, 20, "1+1000"]],
                  supplier=self.s2, head=head)
        z, n = self.row(self.zed), self.row(self.nor)
        self.assertEqual((z["offers"][self.s1]["why_not"], z["best"]), ("price_far", self.s2))      # 110 is a raise
        self.assertEqual((n["offers"][self.s1]["why_not"], n["best"]), ("implausible", self.s2))
        self.assertEqual((n["offers"][self.s2]["bp"], n["offers"][self.s2]["note"]), (2000, "1+1000"))

    def test_an_old_list_is_shown_and_never_best(self):
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 40]], day=TODAY - timedelta(days=20))
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 20]], supplier=self.s2)
        self.assertEqual(self.row(self.zed)["best"], self.s2)
        self.assertEqual(self.row(self.zed)["offers"][self.s1]["why_not"], "old_list")
        self.assertEqual(self.row(self.zed, max_age=30)["best"], self.s1)

    def test_the_better_line_of_one_list_stands_for_the_item(self):
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 20], [2, "Zedocal 500 mg 20 tab", 100, 33],
                   [3, "Zedocal 500 mg 20 tab", 100, 25]])
        o = self.row(self.zed)["offers"][self.s1]
        self.assertEqual((o["bp"], o["more"]), (3300, 2))

    def test_a_stopped_supplier_is_out(self):
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]])
        with self.db.transaction():
            self.db.execute("UPDATE suppliers SET is_active=0 WHERE id=?", (self.s1,))
        self.assertEqual((self.cmp()["rows"], self.cmp()["lists"]), ([], []))

    def test_needed_takes_the_plans_quantity_and_says_when_we_bought_better(self):
        self.months(self.zed, dict.fromkeys(MONTHS12, 60))
        self.buy(self.zed, self.s2, public=10000, net=6000)            # 40% on the last real purchase
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]])
        want = self.rows()[self.zed]["qty"]
        for p in (7, 30):
            r = self.row(self.zed, scope="needed", period=p)
            self.assertEqual(r["packs"], want[str(p)])
        self.assertEqual((r["better_bought"]["supplier_id"], r["better_bought"]["bp"]), (self.s2, 4000))
        self.assertNotIn(self.nor, [x["item_id"] for x in self.cmp(scope="needed")["rows"]])

    def test_the_order_list_keeps_its_items_even_with_no_offer(self):
        pp.save_draft(self.db, self.ctx, {self.nor: {"packs": 4, "supplier_id": self.s2}})
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]])
        out = self.cmp(scope="order")
        self.assertEqual([(r["item_id"], r["packs"], r["best"], r["in_order"]) for r in out["rows"]],
                         [(self.nor, 4, None, self.s2)])
        self.assertEqual((out["total"], out["with_offer"]), (1, 0))

    def test_search_and_pages(self):
        self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25], [2, "Norvexin 10 mg 30 tab", 60, 25]])
        self.assertEqual([r["item_id"] for r in self.cmp(q="NORV")["rows"]], [self.nor])
        a, b = self.cmp(limit=1), self.cmp(limit=1, offset=1)
        self.assertEqual((a["total"], a["rows"][0]["item_id"], b["rows"][0]["item_id"]), (2, self.nor, self.zed))

    def test_choices_outside_the_lists_are_refused(self):
        for kw in ({"scope": "x"}, {"period": 8}, {"max_age": 3}):
            with self.subTest(kw=kw), self.assertRaises(ValidationFailed):
                self.cmp(**kw)

    def test_nothing_about_money_or_stock_moves(self):
        tables = ("stock_movements", "supplier_ledger", "purchase_invoices", "items", "org_settings")

        def dump():
            return {t: [tuple(r) for r in self.db.all(f"SELECT * FROM {t} ORDER BY 1, 2")] for t in tables}
        before = dump()
        lid = self.keep([[1, "Zedocal 500 mg 20 tab", 120, 25], [2, "Norvexn 10 mg 30 tab", 60, 25]])
        sl.decide(self.db, self.ctx, lid, self.kept(lid)[1]["id"], item_id=self.nor)
        self.cmp()
        self.assertEqual(dump(), before)


class TestWho(Base):
    def test_off_until_the_owner_turns_it_on(self):
        lid = self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]])
        sl.set_enabled(self.db, self.ctx, False)
        self.assertEqual(sl.overview(self.db, self.ctx)["lists"], [])
        for call in (lambda: self.cmp(), lambda: sl.lines(self.db, self.ctx, lid), lambda: self.keep([[1, "A", 1, 1]]),
                     lambda: sl.match_next(self.db, self.ctx, lid), lambda: sl.remove(self.db, self.ctx, lid),
                     lambda: sl.decide(self.db, self.ctx, lid, "x", none=True)):
            with self.assertRaises(Conflict) as e:
                call()
            self.assertEqual(e.exception.code, "switched_off")
        with self.assertRaises(ValidationFailed):
            sl.set_enabled(self.db, self.ctx, "yes")

    def test_a_manager_cannot_turn_it_on_and_staff_without_costs_see_nothing(self):
        for name, role in (("mgr2", "manager"), ("emp2", "assistant")):
            accounts.add_user(self.db, self.ctx, username=name, full_name=name, password="Invented-Pass-2026",
                              role_code=role)
        m, e = self.login("mgr2", "Invented-Pass-2026"), self.login("emp2", "Invented-Pass-2026")
        with self.assertRaises(Forbidden):
            sl.set_enabled(self.db, m, False)
        self.assertFalse(e.can("costs.read"))
        for call in (sl.overview, sl.compare):
            with self.assertRaises(Forbidden):
                call(self.db, e)

    def test_another_pharmacy_sees_none_of_it(self):
        lid = self.keep([[1, "Zedocal 500 mg 20 tab", 100, 25]])
        line = self.kept(lid)[0]["id"]
        other = self.second_tenant()
        other = other[1]
        self.assertFalse(sl.enabled(self.db, other.org_id))
        sl.set_enabled(self.db, other, True)
        self.assertEqual(sl.compare(self.db, other, scope="all", today=TODAY)["rows"], [])
        for call in (lambda: sl.lines(self.db, other, lid), lambda: sl.match_next(self.db, other, lid),
                     lambda: sl.remove(self.db, other, lid), lambda: sl.decide(self.db, other, lid, line, none=True),
                     lambda: sl.save(self.db, other, supplier_id=self.s1, data=xlsx([[1, "A", 1, 1]]),
                                     file_name="l.xlsx", list_date=TODAY.isoformat(), today=TODAY)):
            with self.assertRaises(NotFound):
                call()


class TestOverHttp(APICase):
    def test_the_whole_way(self):
        self.http_login()
        sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        item = cat.create_item(self.db, self.ctx, {"name_en": "Zedocal 500 mg 20 tab", "public_price": 10000})
        self.assertFalse(self.c.get("/api/procurement/lists").json()["enabled"])
        form = {"supplier_id": sup, "list_date": date.today().isoformat()}

        def files():
            return {"file": ("l.xlsx", xlsx([[1, "Zedocal 500 mg 20 tab", 100, 25]]))}
        self.assertEqual(self.c.post("/api/procurement/lists", data=form, files=files(), headers=H).status_code, 409)
        r = self.c.post("/api/procurement/lists/switch", json={"enabled": True}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        r = self.c.post("/api/procurement/lists/read", data=form, files=files(), headers=H)
        self.assertEqual((r.status_code, r.json()["lines"]), (200, 1), r.text)
        lid = self.c.post("/api/procurement/lists", data=form, files=files(), headers=H).json()["id"]
        r = self.c.post(f"/api/procurement/lists/{lid}/match", json={}, headers=H)
        self.assertEqual((r.json()["left"], r.json()["tied"]), (0, 1), r.text)
        r = self.c.get("/api/procurement/lists/compare?scope=all")
        self.assertEqual([(x["item_id"], x["best"]) for x in r.json()["rows"]], [(item, sup)], r.text)
        self.assertEqual(self.c.get("/api/procurement/lists/compare?period=x").status_code, 422)
        r = self.c.get(f"/api/procurement/lists/{lid}/lines?state=auto")
        line = r.json()["rows"][0]["id"]
        r = self.c.post(f"/api/procurement/lists/{lid}/lines/{line}", json={"none": True}, headers=H)
        self.assertEqual(r.json()["none"], 1, r.text)
        self.assertEqual(self.c.post(f"/api/procurement/lists/{lid}/remove", json={}, headers=H).status_code, 200)
        bad = {**form, "mapping": "{"}
        self.assertEqual(self.c.post("/api/procurement/lists/read", data=bad, files=files(), headers=H).status_code, 422)

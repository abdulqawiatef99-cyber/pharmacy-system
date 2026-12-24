"""Owner 7 Dec 2026, 11:16 PM: on Haykal's PC (release 22, 6210e3ed) the closing report of a shift open since
22/11 was pressed to print and the 80 mm printer printed random symbols, without stopping, until the power
was cut. The report went out as one `GS v 0` command holding the whole picture: its height went past what the
command can describe and far past what the printer holds, so the printer read the rest of the data as commands.

These tests pin the fix: a job is sent as short raster bands, a job longer than the ceiling is refused with an
Arabic reason before anything reaches the printer, and a long shift report counts its detail lines instead of
printing hundreds of them — with every money figure unchanged. Synthetic data only."""
import unittest
from unittest import mock

from PIL import Image

from app.printing import documents as docs, escpos, settings as rs
from app.printing.service import PrintFailed
from tests.test_direct_print_docs import DocCase, PRINTER

HEAD = b"\x1dv0\x00"
# Epson's own reference for the 80 mm family: one GS v 0 carries at most 2303 rows.
EPSON_MAX_ROWS = 2303


def commands(job: bytes) -> list[tuple[int, int, bytes]]:
    """Every `GS v 0` command in a job, as (bytes per row, rows, bitmap data)."""
    out = []
    i = 0
    while i < len(job):
        assert job[i:i + 4] == HEAD, f"not a raster command at {i}: {job[i:i + 8]!r}"
        wb, h = job[i + 4] | job[i + 5] << 8, job[i + 6] | job[i + 7] << 8
        out.append((wb, h, job[i + 8:i + 8 + wb * h]))
        i += 8 + wb * h
    return out


def picture(rows: int) -> Image.Image:
    """A white picture with a black line every 7 rows, so the bitmap has something in it."""
    img = Image.new("L", (escpos.DOTS_80MM, rows), 255)
    for y in range(0, rows, 7):
        for x in range(0, escpos.DOTS_80MM, 3):
            img.putpixel((x, y), 0)
    return img


def tall_without_raqm(rows: int):
    """Windows CI has no raqm, so render_receipt refuses before the length is ever checked. Where it is missing,
    a plain picture of `rows` dots stands in for the receipt (the length check is under test, not the Arabic
    drawing); where raqm is present the real receipt is drawn."""
    from contextlib import nullcontext
    if escpos.shaping_available():
        return nullcontext()
    return mock.patch.object(escpos, "render_receipt", side_effect=lambda *a, **k: Image.new("1", (escpos.DOTS_80MM, rows), 1))


class TestRasterBands(unittest.TestCase):
    def test_a_tall_picture_goes_out_in_short_commands(self):
        img = picture(3000)
        job = escpos.receipt_job(img)
        self.assertTrue(job.startswith(escpos.INIT))
        body = job[len(escpos.INIT):-len(b"\n\n\n" + escpos.CUT)]
        cmds = commands(body)
        self.assertGreater(len(cmds), 1)                              # not one command any more
        for wb, h, _ in cmds:
            self.assertLessEqual(h, escpos.BAND_ROWS, "a band longer than BAND_ROWS")
            self.assertLessEqual(h, EPSON_MAX_ROWS, "a command past the printer's own ceiling")
            self.assertEqual(wb, escpos.DOTS_80MM // 8)
        self.assertEqual(sum(h for _, h, _ in cmds), img.height)       # the whole picture, no rows lost

    def test_the_picture_is_unchanged_by_the_cut(self):
        img = picture(2500)
        job = escpos.receipt_job(img)
        body = job[len(escpos.INIT):-len(b"\n\n\n" + escpos.CUT)]
        banded = b"".join(data for _, _, data in commands(body))
        one = escpos.raster_bytes(img)
        self.assertEqual(banded, one[8:])                              # same dots, same order

    def test_a_normal_receipt_is_still_one_command(self):
        # the real two-line receipt where raqm is there; a picture of a short receipt's height where it is not
        img = (escpos.render_receipt([("title", "صيدلية تجربة", ""), ("row", "بانادول", "40.00")])
               if escpos.shaping_available() else picture(300))
        job = escpos.receipt_job(img)
        body = job[len(escpos.INIT):-len(b"\n\n\n" + escpos.CUT)]
        cmds = commands(body)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0][1], img.height)
        self.assertEqual(body, escpos.raster_bytes(img))               # the receipt's bytes did not change

    def test_a_job_past_the_ceiling_is_refused_in_arabic(self):
        img = picture(escpos.MAX_JOB_ROWS + 1)
        with self.assertRaises(escpos.PrinterError) as e:
            escpos.receipt_job(img)
        self.assertIn("أطول من الحد المسموح", str(e.exception))
        self.assertIn("الشاشة", str(e.exception))                      # tells the cashier where to read it

    def test_the_copies_count_towards_the_ceiling(self):
        img = picture(escpos.MAX_JOB_ROWS // 2 + 1)                    # fits once, not twice
        escpos.receipt_job(img)
        with self.assertRaises(escpos.PrinterError):
            escpos.receipt_job(img, copies=2)

    def test_the_height_field_cannot_wrap(self):
        img = Image.new("L", (escpos.DOTS_80MM, escpos.GS_V0_MAX_ROWS + 1), 255)
        with self.assertRaises(escpos.PrinterError) as e:
            escpos.raster_bytes(img)                                   # was ValueError: bytes() out of range
        self.assertIn("سطر طباعة", str(e.exception))


class TestLongShiftReport(DocCase):
    """The report of a shift that stayed open for days: it prints a summary, never metres of paper."""

    def long_report(self, credit=200, drawers=100):
        from app.sales.cash import CashDrawer
        r = CashDrawer(self.db).report(self.ctx, self.closed_shift())
        r["credit_total"] = 1234500
        r["credit_sales"] = [{"sale_no": f"10{i:04d}", "on_credit": 12345, "customer": "محمد احمد السيد"}
                             for i in range(credit)]
        r["drawer_manual"] = [{"at": "2026-12-01T10:00:00.000000Z", "by": "هيكل", "reason": "فكة"}
                              for _ in range(drawers)]
        r["drawer_manual_count"] = drawers
        return r

    def printed_height(self, rows) -> int:
        cfg = rs.get(self.db, self.ctx.org_id)
        img = escpos.render_receipt(rows, escpos.DOTS_80MM, template=cfg.get("template", "detailed"))
        return img.height

    def test_the_detail_lines_are_counted_not_printed(self):
        cfg = rs.get(self.db, self.ctx.org_id)
        rows = docs.shift_rows("صيدلية تجربة", self.long_report(), cfg)
        t = "\n".join(f"{a} {b}" for _, a, b in rows)
        self.assertIn("و 175 فاتورة آجلة أخرى (الكشف كامل على الشاشة)", t)
        self.assertIn("و 80 مرة فتح للخزينة بدون بيع أخرى (الكشف كامل على الشاشة)", t)

    @unittest.skipUnless(escpos.shaping_available(), "The real paper height needs libraqm (missing on Windows CI)")
    def test_the_summarised_report_fits_on_the_paper(self):
        cfg = rs.get(self.db, self.ctx.org_id)
        rows = docs.shift_rows("صيدلية تجربة", self.long_report(), cfg)
        self.assertLessEqual(self.printed_height(rows), escpos.MAX_JOB_ROWS)

    def test_no_money_figure_changes(self):
        cfg = rs.get(self.db, self.ctx.org_id)
        report = self.long_report()
        capped = docs.shift_rows("صيدلية تجربة", report, cfg)
        with mock.patch.object(docs, "CREDIT_LINES", 10 ** 6), mock.patch.object(docs, "DRAWER_LINES", 10 ** 6):
            whole = docs.shift_rows("صيدلية تجربة", report, cfg)
        def aggregate(rows):
            """Everything except the per-invoice lines that are counted instead of printed."""
            return [r for r in rows if not (r[0] == "row" and r[1].startswith("آجل فاتورة")) and r[0] != "detail"]
        self.assertEqual(aggregate(capped), aggregate(whole))
        self.assertIn(("row", "آجل", "12,345.00"), capped)          # one shape since 10/12

    def test_the_printer_gets_short_commands(self):
        from app.sales.cash import CashDrawer
        r = self.long_report()
        with mock.patch.object(CashDrawer, "report", lambda *a, **k: r), tall_without_raqm(3000):
            self.printer()
            docs.print_shift_report(self.db, self.ctx, "shift-1")
        self.assertEqual(len(self.sent), 1)
        dest, job = self.sent[0]
        self.assertEqual(dest, PRINTER)
        body = job[len(escpos.INIT):-len(b"\n\n\n" + escpos.CUT)]
        cmds = commands(body)
        self.assertGreater(len(cmds), 1)
        for _, h, _ in cmds:
            self.assertLessEqual(h, escpos.BAND_ROWS)
        self.assertEqual(self.audit("print.shift_report", "sent"), 1)

    def test_a_report_past_the_ceiling_is_refused_and_nothing_is_sent(self):
        from app.sales.cash import CashDrawer
        r = self.long_report()
        with mock.patch.object(CashDrawer, "report", lambda *a, **k: r), \
                mock.patch.object(escpos, "MAX_JOB_ROWS", 500), tall_without_raqm(1000):
            self.printer()
            with self.assertRaises(PrintFailed) as e:
                docs.print_shift_report(self.db, self.ctx, "shift-1")
        self.assertIn("أطول من الحد المسموح", str(e.exception))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.audit("print.shift_report", "not_printed"), 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

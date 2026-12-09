"""The row of small QR codes at the bottom of the receipt (owner 09/12): Facebook, WhatsApp, InstaPay.

Three pharmacy settings, empty by default. An empty one prints no code; with all three empty the receipt is
the very picture it was before. The codes are read back here from the bytes that go to the printer by a small
decoder written for this test (its own function-module map, unmasking, block tables and Reed-Solomon check),
which is first proven on the matrices of an independent encoder (the golden vectors of test_receipt_qr).
"""
from unittest import mock

from PIL import Image

from app.core.errors import ValidationFailed
from app.printing import escpos, qr, qrlinks, settings as rs
from app.printing import service as printing
from tests.helpers import DBTestCase
from tests.test_api import H
from tests.test_checkout_devices import CheckoutCase
from tests.test_receipt_qr import GOLDEN

FB, WA, IP = "https://www.facebook.com/example.pharmacy", "https://wa.me/201000000000", "https://ipn.eg/S/example/instapay/0AbCdE"
SALE = {"sale_no": 9, "subtotal": 3000, "discount_total": 0, "total": 3000, "paid_cash": 3000,
        "lines": [{"item": {"name": "Brufen", "base_unit": "tab"}, "qty_base": 20, "line_total": 1500},
                  {"item": {"name": "Panadol", "base_unit": "tab"}, "qty_base": 24, "line_total": 1500}]}

# ---------------------------------------------------------------- a QR reader for the test (ISO/IEC 18004, level M)
BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
          6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
          10: (26, [(4, 43), (1, 44)])}
ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
         9: [6, 26, 46], 10: [6, 28, 50]}
MASKS = [lambda i, j: (i + j) % 2 == 0, lambda i, j: i % 2 == 0, lambda i, j: j % 3 == 0,
         lambda i, j: (i + j) % 3 == 0, lambda i, j: (i // 2 + j // 3) % 2 == 0,
         lambda i, j: i * j % 2 + i * j % 3 == 0, lambda i, j: (i * j % 2 + i * j % 3) % 2 == 0,
         lambda i, j: ((i + j) % 2 + i * j % 3) % 2 == 0]          # i = row, j = column
EXP = [1] * 512
for _i in range(1, 255):
    EXP[_i] = EXP[_i - 1] * 2 ^ (0x11D if EXP[_i - 1] & 0x80 else 0)
for _i in range(255, 512):
    EXP[_i] = EXP[_i - 255]
LOG = {EXP[_i]: _i for _i in range(255)}


def gf_mul(a: int, b: int) -> int:
    return EXP[LOG[a] + LOG[b]] if a and b else 0


def syndromes_zero(block: list[int], ec: int) -> bool:
    """A Reed-Solomon codeword evaluates to zero at the first `ec` powers of the generator."""
    for k in range(ec):
        s = 0
        for c in block:
            s = gf_mul(s, EXP[k]) ^ c
        if s:
            return False
    return True


def function_map(n: int, version: int) -> list[list[bool]]:
    f = [[False] * n for _ in range(n)]
    for r in range(9):
        for c in range(9):
            f[r][c] = True                                   # top-left finder, separator, format
    for r in range(9):
        for c in range(n - 8, n):
            f[r][c] = True                                   # top-right finder, separator, format
            f[c][r] = True                                   # bottom-left (mirrored), with the dark module
    for k in range(n):
        f[6][k] = f[k][6] = True                             # timing
    pos = ALIGN[version]
    for a in pos:
        for b in pos:
            if (a, b) in ((6, 6), (6, pos[-1]), (pos[-1], 6)):
                continue
            for r in range(a - 2, a + 3):
                for c in range(b - 2, b + 3):
                    f[r][c] = True
    if version >= 7:
        for r in range(6):
            for c in range(n - 11, n - 8):
                f[r][c] = f[c][r] = True                     # version information
    return f


def decode(m: list[list[bool]]) -> str:
    """Read a QR matrix (True = dark, [row][column]) back to its text; fails loudly on any damage."""
    n = len(m)
    version = (n - 17) // 4
    assert n == 17 + 4 * version and all(len(row) == n for row in m), "not a QR size"
    seq = [(i, 8) for i in range(6)] + [(7, 8), (8, 8), (8, 7)] + [(8, 14 - i) for i in range(9, 15)]
    fmt = sum(int(m[r][c]) << i for i, (r, c) in enumerate(seq)) ^ 0x5412
    data, rem = fmt >> 10, fmt >> 10
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    assert fmt == (data << 10 | rem), "format information is damaged"
    assert data >> 3 == 0, "not error-correction level M"
    mask = MASKS[data & 7]
    f = function_map(n, version)
    bits, col, up = [], n - 1, True
    while col > 0:
        if col == 6:
            col = 5
        for r in (range(n - 1, -1, -1) if up else range(n)):
            for c in (col, col - 1):
                if not f[r][c]:
                    bits.append(int(m[r][c] != mask(r, c)))
        col, up = col - 2, not up
    ec, groups = BLOCKS[version]
    sizes = [k for count, k in groups for _ in range(count)]
    total = sum(sizes) + ec * len(sizes)
    cw = [int("".join(map(str, bits[i * 8:i * 8 + 8])), 2) for i in range(total)]
    blocks, pos = [[] for _ in sizes], 0
    for i in range(max(sizes)):
        for b, k in enumerate(sizes):
            if i < k:
                blocks[b].append(cw[pos])
                pos += 1
    for i in range(ec):
        for b in range(len(sizes)):
            blocks[b].append(cw[pos])
            pos += 1
    assert all(syndromes_zero(b, ec) for b in blocks), "Reed-Solomon check failed"
    stream = "".join(format(c, "08b") for b, k in zip(blocks, sizes) for c in b[:k])
    assert stream[:4] == "0100", "not byte mode"
    w = 8 if version < 10 else 16
    count = int(stream[4:4 + w], 2)
    body = stream[4 + w:4 + w + 8 * count]
    return bytes(int(body[i:i + 8], 2) for i in range(0, len(body), 8)).decode("utf-8")


def golden_matrix(hex_rows: list[str]) -> list[list[bool]]:
    n = len(hex_rows)
    return [[ch == "1" for ch in format(int(h, 16), f"0{n}b")] for h in hex_rows]


def printed(img: Image.Image) -> Image.Image:
    """The picture as the printer gets it: out of the `GS v 0` bytes, black and white."""
    job = escpos.raster_bytes(img)
    wb, h = job[4] | job[5] << 8, job[6] | job[7] << 8
    assert len(job) == 8 + wb * h
    return Image.frombytes("1", (wb * 8, h), bytes(b ^ 0xFF for b in job[8:])).convert("L")


def read_row(band: Image.Image, width: int, texts: list[str]) -> list[str]:
    """Read every code of a row band from its pixels, right to left, by sampling the centre of each module."""
    sides = [len(qr.encode(t, mask=0)) for t in texts]
    per_row, module = escpos.qr_row_layout(width, sides)
    assert per_row == len(texts), "this helper reads one full row"
    col = (width - 16) // per_row
    right = (width + col * per_row) // 2
    px, out = band.load(), []
    for j, n in enumerate(sides):
        x0, x1 = right - (j + 1) * col, right - j * col
        y0 = 6 + (max(sides) - n) * module                         # shorter codes are bottom-aligned
        dark = [(x, y) for y in range(y0, y0 + (n + 5) * module) for x in range(x0, x1) if px[x, y] < 128]
        left, top = min(x for x, _ in dark), min(y for _, y in dark)
        assert max(x for x, _ in dark) - left + 1 == n * module, "the code is not n modules wide"
        assert left - x0 >= 4 * module and x1 - (left + n * module) >= 4 * module, "quiet zone is cut"
        out.append(decode([[px[left + c * module + module // 2, top + r * module + module // 2] < 128
                            for c in range(n)] for r in range(n)]))
    return out


class DecoderIsTrustworthy(DBTestCase):
    def test_reads_the_matrices_of_an_independent_encoder(self):
        for (text, _mask), rows in GOLDEN.items():
            self.assertEqual(decode(golden_matrix(rows)), text)

    def test_reads_every_version_and_mask_of_our_encoder(self):
        for version in range(1, qr.MAX_VERSION + 1):
            text = ("https://example.invalid/" + "a" * 300)[:qr.capacity(version)]
            for mask in range(8):
                self.assertEqual(decode(qr.encode(text, mask=mask)), text, (version, mask))
        self.assertEqual(decode(qr.encode("صيدلية تجريبية")), "صيدلية تجريبية")

    def test_refuses_a_damaged_code(self):
        m = [row[:] for row in qr.encode(WA)]
        m[12][12] = not m[12][12]                                   # one data module flipped
        with self.assertRaises(AssertionError):
            decode(m)


class SettingsTests(DBTestCase):
    def test_empty_by_default_and_nothing_is_hard_coded(self):
        cfg = rs.get(self.db, self.ctx.org_id)
        self.assertEqual([cfg[k] for k in qrlinks.SOCIAL_KEYS], ["", "", ""])
        self.assertEqual(qrlinks.social(cfg), [])
        self.assertEqual(qrlinks.social_html(cfg), "")

    def test_saved_links_are_cleaned(self):
        c = rs.save(self.db, self.ctx, {"qr_facebook": " facebook.com/example.pharmacy ", "qr_whatsapp": "010 0000 0000",
                                        "qr_instapay": IP})
        self.assertEqual((c["qr_facebook"], c["qr_whatsapp"], c["qr_instapay"]),
                         ("https://facebook.com/example.pharmacy", WA, IP))
        self.assertEqual(qrlinks.social(c), [("https://facebook.com/example.pharmacy", "تابعنا على فيسبوك"),
                                             (WA, "اطلب على واتساب"), (IP, "ادفع بإنستاباي")])
        c = rs.save(self.db, self.ctx, {"qr_whatsapp": ""})         # one removed, the others stay
        self.assertEqual(qrlinks.social(c), [("https://facebook.com/example.pharmacy", "تابعنا على فيسبوك"),
                                             (IP, "ادفع بإنستاباي")])
        self.assertEqual(qrlinks.social_link("qr_facebook", "01000000000"), "01000000000")   # a number only in WhatsApp
        self.assertEqual(qrlinks.social_link("qr_instapay", "http://ipn.eg/S/x"), "http://ipn.eg/S/x")

    def test_a_link_too_long_for_a_code_is_refused(self):
        for key in qrlinks.SOCIAL_KEYS:
            with self.assertRaises(ValidationFailed):
                rs.save(self.db, self.ctx, {key: "https://example.invalid/" + "x" * 200})
            self.assertEqual(rs.get(self.db, self.ctx.org_id)[key], "")


class RowTests(DBTestCase):
    def test_no_link_no_image(self):
        self.assertIsNone(escpos.receipt_footer_qr_row(576, []))
        self.assertIsNone(escpos.receipt_footer_qr_row(576, [("", "x")]))

    def test_three_codes_side_by_side_on_80mm_are_read_from_the_printer_bytes(self):
        codes = [(FB, "تابعنا على فيسبوك"), (WA, "اطلب على واتساب"), (IP, "ادفع بإنستاباي")]
        band = escpos.receipt_footer_qr_row(escpos.DOTS_80MM, codes)
        self.assertEqual(band.width, escpos.DOTS_80MM)
        self.assertEqual(read_row(printed(band), escpos.DOTS_80MM, [t for t, _ in codes]), [FB, WA, IP])
        self.assertLess(band.height, 240)                            # one row, about 3 cm of paper

    def test_one_or_two_codes_stay_small_and_centred(self):
        for codes in ([(WA, "اطلب على واتساب")], [(FB, "تابعنا على فيسبوك"), (IP, "ادفع بإنستاباي")]):
            for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
                band = printed(escpos.receipt_footer_qr_row(width, codes))
                self.assertEqual(read_row(band, width, [t for t, _ in codes]), [t for t, _ in codes])
                box = band.point(lambda p: 255 if p < 128 else 0).getbbox()
                self.assertLess(abs((box[0] + box[2]) / 2 - width / 2), 24)

    def test_layout_never_prints_a_module_too_small_to_scan(self):
        for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
            for count in (1, 2, 3):
                for version in range(1, qr.MAX_VERSION + 1):
                    per_row, module = escpos.qr_row_layout(width, [17 + 4 * version] * count)
                    self.assertGreaterEqual(module, escpos.QR_ROW_MIN_MODULE, (width, count, version))
                    self.assertLessEqual(module, escpos.QR_ROW_MODULE)
                    self.assertLessEqual(per_row * (17 + 4 * version + 8) * module, width - 16)
        self.assertEqual(escpos.qr_row_layout(escpos.DOTS_80MM, [29, 29, 33]), (3, 4))   # the usual links: 3 across
        self.assertEqual(escpos.qr_row_layout(escpos.DOTS_58MM, [29, 29, 33])[0], 2)     # 58 mm: two, then one

    def test_58mm_wraps_and_every_code_is_still_read(self):
        codes = [(FB, "تابعنا على فيسبوك"), (WA, "اطلب على واتساب"), (IP, "ادفع بإنستاباي")]
        width = escpos.DOTS_58MM
        band = printed(escpos.receipt_footer_qr_row(width, codes))
        self.assertEqual(band.width, width)
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("OpenCV not installed (optional cross-check; the 80 mm row is read without it)")
        ok, texts, _, _ = cv2.QRCodeDetector().detectAndDecodeMulti(np.array(band))
        self.assertTrue(ok)
        self.assertEqual(sorted(texts), sorted([FB, WA, IP]))


class ReceiptTests(DBTestCase):
    def setUp(self):
        super().setUp()
        if not escpos.shaping_available():
            self.skipTest("The thermal receipt requires libraqm")

    def test_all_empty_is_the_receipt_as_it_was(self):
        cfg = rs.get(self.db, self.ctx.org_id)
        old_cfg = {k: v for k, v in cfg.items() if k not in qrlinks.SOCIAL_KEYS}     # settings from before this change
        for paper in (80, 58):
            for template in escpos.RECEIPT_TEMPLATES:
                c = {**cfg, "paper": paper, "template": template, "qr_text": WA}
                now = printing.receipt_image("صيدلية تجربة", SALE, "w", c)
                with mock.patch.object(escpos, "receipt_footer_qr_row", side_effect=AssertionError("not called")), \
                     mock.patch.object(qrlinks, "social", return_value=[]):
                    before = printing.receipt_image("صيدلية تجربة", SALE, "w", {**old_cfg, **{
                        "paper": paper, "template": template, "qr_text": WA}})
                self.assertEqual(escpos.receipt_job(now), escpos.receipt_job(before), (paper, template))

    def test_the_row_is_on_the_printed_receipt_and_only_adds_paper_at_the_bottom(self):
        rs.save(self.db, self.ctx, {"qr_facebook": FB, "qr_whatsapp": WA, "qr_instapay": IP})
        cfg = rs.get(self.db, self.ctx.org_id)
        plain = printing.receipt_image("صيدلية تجربة", SALE, "w", {**cfg, **dict.fromkeys(qrlinks.SOCIAL_KEYS, "")})
        full = printing.receipt_image("صيدلية تجربة", SALE, "w", cfg)
        band = escpos.receipt_footer_qr_row(escpos.DOTS_80MM, qrlinks.social(cfg))
        ys = [y for y in range(full.height - band.height + 1)
              if full.crop((0, y, full.width, y + band.height)).tobytes() == band.tobytes()]
        self.assertEqual(len(ys), 1)
        y = ys[0]
        # everything above the row (title, lines, money, barcode) is the same picture as without the links
        self.assertEqual(full.crop((0, 0, full.width, y)).tobytes(), plain.crop((0, 0, full.width, y)).tobytes())
        got = printed(full).crop((0, y, full.width, y + band.height))
        self.assertEqual(read_row(got, escpos.DOTS_80MM, [FB, WA, IP]), [FB, WA, IP])

    def test_money_lines_do_not_know_about_the_links(self):
        cfg = rs.get(self.db, self.ctx.org_id)
        with_links = {**cfg, "qr_facebook": FB, "qr_whatsapp": WA, "qr_instapay": IP}
        self.assertEqual(escpos.receipt_lines("ص", SALE, "w", with_links), escpos.receipt_lines("ص", SALE, "w", cfg))

    def test_a_broken_row_never_stops_the_receipt(self):
        cfg = {**rs.get(self.db, self.ctx.org_id), "qr_whatsapp": WA}
        expected = printing.receipt_image("صيدلية تجربة", SALE, "w", {**cfg, "qr_whatsapp": ""})
        with mock.patch.object(escpos, "receipt_footer_qr_row", side_effect=RuntimeError("bad row")), \
             self.assertLogs(printing.log, "ERROR"):
            actual = printing.receipt_image("صيدلية تجربة", SALE, "w", cfg)
        self.assertEqual(actual.tobytes(), expected.tobytes())


class BrowserReceiptTests(CheckoutCase):
    def test_page_is_unchanged_without_links_and_shows_the_row_with_them(self):
        done = self.complete(self.draft(), [{"method": "cash", "amount": 3000}])
        before = self.c.get(f"/receipt/{done['id']}").text
        self.assertNotIn("qr3", before)
        self.assertNotIn("<svg", before)
        with mock.patch.object(qrlinks, "social_html", return_value=""):
            self.assertEqual(self.c.get(f"/receipt/{done['id']}").text, before)
        r = self.c.put("/api/settings/receipt", headers=H, json={"qr_facebook": FB, "qr_instapay": IP})
        self.assertEqual(r.status_code, 200)
        page = self.c.get(f"/receipt/{done['id']}").text
        self.assertEqual(page.count("<svg"), 2)
        self.assertIn("<div class='qr3'>", page)
        self.assertIn("<figcaption>تابعنا على فيسبوك</figcaption>", page)
        self.assertIn("<figcaption>ادفع بإنستاباي</figcaption>", page)
        self.assertNotIn("اطلب على واتساب", page)
        self.assertEqual(page.replace(qrlinks.social_html(rs.get(self.db, self.ctx.org_id)), ""), before)

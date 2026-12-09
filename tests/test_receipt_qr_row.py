"""The social code and written line at the bottom of the receipt (owner 09/12, manager 09/12 on request 741).

One small QR code: the pharmacy's WhatsApp (qr_whatsapp). Under it one written line built from the Facebook and
InstaPay settings, the text as the owner typed it. The settings are empty by default; with all of them empty the
receipt is the very picture it was before. The code is read back here from the bytes that go to the printer by a
small decoder written for this test (its own function-module map, unmasking, block tables and Reed-Solomon
check), which is first proven on the matrices of an independent encoder (the golden vectors of test_receipt_qr).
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


def read_code(band: Image.Image, text: str) -> str:
    """Read the one code in a band from its pixels: the top-left finder pattern gives the module size (seven
    modules wide), then every module is sampled at its centre."""
    n = len(qr.encode(text, mask=0))
    px = band.load()
    dark = [(x, y) for y in range(band.height) for x in range(band.width) if px[x, y] < 128]
    assert dark, "the band has no dark pixels"
    top = min(y for _, y in dark)
    left = min(x for x, y in dark if y == top)
    run = 0
    while left + run < band.width and px[left + run, top] < 128:
        run += 1
    assert run % 7 == 0, f"the finder pattern is not seven modules: {run} dots"
    module = run // 7
    assert left >= 4 * module, "the quiet zone on the left is cut"
    assert left + (n + 4) * module <= band.width, "the quiet zone on the right is cut"
    return decode([[px[left + c * module + module // 2, top + r * module + module // 2] < 128
                    for c in range(n)] for r in range(n)])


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
        self.assertIsNone(qrlinks.social_qr(cfg))
        self.assertEqual(qrlinks.social_note(cfg), "")
        self.assertEqual(qrlinks.social_html(cfg), "")

    def test_saved_links_are_cleaned(self):
        c = rs.save(self.db, self.ctx, {"qr_facebook": " facebook.com/example.pharmacy ", "qr_whatsapp": "010 0000 0000",
                                        "qr_instapay": IP})
        self.assertEqual((c["qr_facebook"], c["qr_whatsapp"], c["qr_instapay"]),
                         ("https://facebook.com/example.pharmacy", WA, IP))
        # one code on the paper: the pharmacy's WhatsApp
        self.assertEqual(qrlinks.social_qr(c), (WA, "اطلب على واتساب"))
        # the other two are a written line, the text as the owner typed it, without the http(s)://
        self.assertEqual(qrlinks.social_note(c),
                         "فيسبوك: facebook.com/example.pharmacy\nإنستاباي: ipn.eg/S/example/instapay/0AbCdE")
        c = rs.save(self.db, self.ctx, {"qr_whatsapp": ""})          # the code goes, the line stays
        self.assertIsNone(qrlinks.social_qr(c))
        self.assertIn("فيسبوك:", qrlinks.social_note(c))
        self.assertEqual(qrlinks.social_link("qr_facebook", "01000000000"), "01000000000")   # a number only in WhatsApp
        self.assertEqual(qrlinks.social_link("qr_instapay", "http://ipn.eg/S/x"), "http://ipn.eg/S/x")

    def test_the_written_line_has_no_bare_label_and_no_leading_space(self):
        self.assertEqual(qrlinks.social_note({"qr_facebook": "https:// fb.com/x"}), "فيسبوك: fb.com/x")
        self.assertEqual(qrlinks.social_note({"qr_instapay": "   "}), "")
        self.assertEqual(qrlinks.social_note({"qr_facebook": "", "qr_instapay": IP}),
                         "إنستاباي: ipn.eg/S/example/instapay/0AbCdE")

    def test_one_part_per_line_in_the_settings_order(self):
        self.assertEqual(qrlinks.social_note({"qr_facebook": "fb.com/x", "qr_instapay": "ipn.eg/y"}),
                         "فيسبوك: fb.com/x\nإنستاباي: ipn.eg/y")
        # the WhatsApp setting is the code above the line, not a third line of it
        all_three = qrlinks.social_note({"qr_whatsapp": "01000000000", "qr_facebook": "fb.com/x", "qr_instapay": "ipn.eg/y"})
        self.assertEqual(all_three, "فيسبوك: fb.com/x\nإنستاباي: ipn.eg/y")

    def test_a_link_too_long_for_a_code_is_refused(self):
        for key in qrlinks.SOCIAL_KEYS:
            with self.assertRaises(ValidationFailed):
                rs.save(self.db, self.ctx, {key: "https://example.invalid/" + "x" * 200})
            self.assertEqual(rs.get(self.db, self.ctx.org_id)[key], "")


class FooterCodeTests(DBTestCase):
    def test_nothing_set_draws_nothing(self):
        self.assertIsNone(escpos.receipt_footer_qr(escpos.DOTS_80MM, ""))
        self.assertIsNone(escpos.receipt_footer_note(escpos.DOTS_80MM, "   "))
        self.assertIsNone(qrlinks.social_qr({}))
        self.assertEqual(qrlinks.social_note({}), "")

    def test_the_code_is_read_back_from_the_printer_bytes(self):
        for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
            block = escpos.receipt_footer_qr(width, WA, "اطلب على واتساب")
            self.assertEqual(block.width, width)
            self.assertEqual(read_code(printed(block), WA), WA)
            self.assertLess(block.height, 260)                        # the code and its caption, about 3 cm

    def test_the_written_line_is_centred_on_the_paper(self):
        line = escpos.receipt_footer_note(escpos.DOTS_80MM, qrlinks.social_note({"qr_instapay": "ipn.eg/x"}))
        self.assertEqual(line.width, escpos.DOTS_80MM)
        self.assertLess(line.height, 60)                              # one line of text on 80 mm
        box = line.point(lambda p: 255 if p < 128 else 0).getbbox()
        self.assertLess(abs((box[0] + box[2]) / 2 - escpos.DOTS_80MM / 2), 40)

    def test_each_part_gets_its_own_line_and_a_long_part_stays_on_the_paper(self):
        one = escpos.receipt_footer_note(escpos.DOTS_80MM, qrlinks.social_note({"qr_facebook": "fb.com/x"}))
        two = escpos.receipt_footer_note(escpos.DOTS_80MM, qrlinks.social_note({"qr_facebook": "fb.com/x",
                                                                              "qr_instapay": "ipn.eg/y"}))
        self.assertEqual(two.height, 2 * (one.height - 12) + 12)      # a second line, not a longer one
        for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
            long = escpos.receipt_footer_note(width, qrlinks.social_note({"qr_facebook": FB, "qr_instapay": IP}))
            box = long.point(lambda p: 255 if p < 128 else 0).getbbox()
            self.assertGreaterEqual(box[0], 1)                        # nothing runs off the paper
            self.assertLessEqual(box[2], width)
            self.assertGreater(long.height, one.height)               # the long parts wrap inside their own line


class ReceiptTests(DBTestCase):
    def setUp(self):
        super().setUp()
        if not escpos.shaping_available():
            self.skipTest("The thermal receipt requires libraqm")

    def test_all_empty_is_the_receipt_as_it_was(self):
        cfg = rs.get(self.db, self.ctx.org_id)
        old_cfg = {k: v for k, v in cfg.items() if k not in qrlinks.SOCIAL_KEYS}     # settings from before this change
        with mock.patch.object(escpos, "receipt_footer_qr", side_effect=AssertionError("not called")), \
             mock.patch.object(escpos, "receipt_footer_note", side_effect=AssertionError("not called")):
            for paper in (80, 58):
                for template in escpos.RECEIPT_TEMPLATES:
                    c = {**cfg, "paper": paper, "template": template, "qr_text": WA}
                    now = printing.receipt_image("صيدلية تجربة", SALE, "w", c)
                    before = printing.receipt_image("صيدلية تجربة", SALE, "w", {**old_cfg, **{
                        "paper": paper, "template": template, "qr_text": WA}})
                    self.assertEqual(escpos.receipt_job(now), escpos.receipt_job(before), (paper, template))

    def test_the_code_and_the_line_are_on_the_printed_receipt_and_only_add_paper_at_the_bottom(self):
        rs.save(self.db, self.ctx, {"qr_whatsapp": WA, "qr_facebook": FB, "qr_instapay": IP})
        cfg = rs.get(self.db, self.ctx.org_id)
        plain = printing.receipt_image("صيدلية تجربة", SALE, "w", {**cfg, **dict.fromkeys(qrlinks.SOCIAL_KEYS, "")})
        full = printing.receipt_image("صيدلية تجربة", SALE, "w", cfg)
        code = escpos.receipt_footer_qr(escpos.DOTS_80MM, WA, "اطلب على واتساب")
        line = escpos.receipt_footer_note(escpos.DOTS_80MM, qrlinks.social_note(cfg))
        ys = [y for y in range(full.height - code.height + 1)
              if full.crop((0, y, full.width, y + code.height)).tobytes() == code.tobytes()]
        self.assertEqual(len(ys), 1)
        y = ys[0]
        yl = [y for y in range(full.height - line.height + 1)
              if full.crop((0, y, full.width, y + line.height)).tobytes() == line.tobytes()]
        self.assertEqual(len(yl), 1)
        self.assertGreater(yl[0], y)                                  # the line sits under the code
        # everything above the code (title, lines, money, barcode) is the same picture as without the links
        self.assertEqual(full.crop((0, 0, full.width, y)).tobytes(), plain.crop((0, 0, full.width, y)).tobytes())
        self.assertEqual(read_code(printed(full).crop((0, y, full.width, y + code.height)), WA), WA)

    def test_two_codes_then_the_written_line_in_that_order(self):
        """The footer is built as qr, qr2, the social code, the written line (service.py), and escpos draws them
        one under the other in that order (the footer_codes row)."""
        first, second = "https://example.invalid/first", "https://example.invalid/second-link"
        cfg = {**rs.get(self.db, self.ctx.org_id), "paper": 80, "qr_text": first, "qr2_text": second,
               "qr_whatsapp": WA, "qr_facebook": FB}
        full = printing.receipt_image("صيدلية تجربة", SALE, "w", cfg)
        blocks = [escpos.receipt_footer_qr(escpos.DOTS_80MM, t, qrlinks.caption(t, cfg[f"{p}_caption"]))
                  for p, t in (("qr", first), ("qr2", second))]
        blocks.append(escpos.receipt_footer_qr(escpos.DOTS_80MM, *qrlinks.social_qr(cfg)))
        blocks.append(escpos.receipt_footer_note(escpos.DOTS_80MM, qrlinks.social_note(cfg)))
        ys = []
        for block in blocks:
            found = [y for y in range(full.height - block.height + 1)
                     if full.crop((0, y, full.width, y + block.height)).tobytes() == block.tobytes()]
            self.assertEqual(len(found), 1, block.size)
            ys.append(found[0])
        self.assertEqual(ys, sorted(ys))                      # two codes, the social code, then the line
        for text, block, y in zip((first, second, WA), blocks, ys):
            self.assertEqual(read_code(printed(full).crop((0, y, full.width, y + block.height)), text), text)

    def test_a_link_wider_than_the_paper_is_broken_and_never_clipped(self):
        link = "https://ipn.eg/S/example/instapay/0AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefghijklmnop"
        text = qrlinks.social_note({"qr_instapay": link})
        for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
            img = escpos.receipt_footer_note(width, text)
            box = img.point(lambda p: 255 if p < 128 else 0).getbbox()
            self.assertGreaterEqual(box[0], 1)                    # no ink off the paper
            self.assertLessEqual(box[2], width)
            f = escpos.ImageFont.truetype(escpos.find_font(), 20 if width >= escpos.DOTS_80MM else 18)
            draw = escpos.ImageDraw.Draw(Image.new("L", (1, 1), 255))
            lines = escpos._note_lines(width, text, f, draw, "rtl" if escpos.shaping_available() else None)
            self.assertGreater(len(lines), 2)                     # the link really needed more than one line
            # every character is printed, in order: the drawn lines put the text back together
            self.assertEqual("".join(lines).replace(" ", ""), text.replace(" ", "").replace("\n", ""))
            for line in lines:                                    # and every drawn line fits the paper
                self.assertLessEqual(draw.textlength(line, font=f, direction="rtl"), width - 16)

    def test_a_name_and_link_wider_than_the_paper_go_name_first_then_the_link(self):
        link = "https://ipn.eg/S/example/instapay/0AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefghijklmnop"
        text = qrlinks.social_note({"qr_instapay": link})
        printed_link = text.split(": ", 1)[1]                     # social_note drops the leading https://
        for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
            f = escpos.ImageFont.truetype(escpos.find_font(), 20 if width >= escpos.DOTS_80MM else 18)
            draw = escpos.ImageDraw.Draw(Image.new("L", (1, 1), 255))
            lines = escpos._note_lines(width, text, f, draw, "rtl" if escpos.shaping_available() else None)
            self.assertEqual(lines[0], "إنستاباي:")               # the name alone on the first line
            self.assertEqual("".join(lines[1:]), printed_link)    # the link under it, in as many lines as it takes

    def test_the_note_is_drawn_even_when_the_font_cannot_shape_rtl(self):
        """Pillow without raqm raises on direction="rtl" (service.py then logs and the line is dropped). Measuring
        and drawing must use the same direction, so the line is drawn instead of disappearing (manager 09/12, 741 v3.4)."""
        text = qrlinks.social_note({"qr_facebook": FB, "qr_instapay": IP})
        real_draw, real_shaping = escpos.ImageDraw.Draw, escpos.shaping_available

        class NoRaqm:                                     # what a Pillow without raqm does
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def textlength(self, s, font=None, direction=None, **kw):
                if direction is not None:
                    raise KeyError("direction")
                return self._inner.textlength(s, font=font, **kw)

        escpos.shaping_available = lambda: False
        escpos.ImageDraw.Draw = lambda img, *a, **k: NoRaqm(real_draw(img, *a, **k))
        try:
            for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
                img = escpos.receipt_footer_note(width, text)
                self.assertIsNotNone(img)                              # drawn, not dropped
                self.assertEqual(img.width, width)
                box = img.point(lambda p: 255 if p < 128 else 0).getbbox()
                self.assertIsNotNone(box)                              # ink on the paper
                self.assertGreater(box[3] - box[1], img.height // 2)    # both parts, not just the first line
        finally:
            escpos.ImageDraw.Draw, escpos.shaping_available = real_draw, real_shaping

    def test_money_lines_do_not_know_about_the_links(self):
        cfg = rs.get(self.db, self.ctx.org_id)
        with_links = {**cfg, "qr_facebook": FB, "qr_whatsapp": WA, "qr_instapay": IP}
        self.assertEqual(escpos.receipt_lines("ص", SALE, "w", with_links), escpos.receipt_lines("ص", SALE, "w", cfg))

    def test_a_broken_code_never_stops_the_receipt(self):
        cfg = {**rs.get(self.db, self.ctx.org_id), "qr_whatsapp": WA}
        expected = printing.receipt_image("صيدلية تجربة", SALE, "w", {**cfg, "qr_whatsapp": ""})
        with mock.patch.object(escpos, "receipt_footer_qr", side_effect=RuntimeError("bad code")), \
             self.assertLogs(printing.log, "ERROR"):
            actual = printing.receipt_image("صيدلية تجربة", SALE, "w", cfg)
        self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_a_broken_written_line_never_stops_the_receipt(self):
        cfg = {**rs.get(self.db, self.ctx.org_id), "qr_facebook": FB}
        expected = printing.receipt_image("صيدلية تجربة", SALE, "w", {**cfg, "qr_facebook": ""})
        with mock.patch.object(escpos, "receipt_footer_note", side_effect=RuntimeError("bad line")), \
             self.assertLogs(printing.log, "ERROR"):
            actual = printing.receipt_image("صيدلية تجربة", SALE, "w", cfg)
        self.assertEqual(actual.tobytes(), expected.tobytes())


class BrowserReceiptTests(CheckoutCase):
    def test_page_is_unchanged_when_nothing_is_set(self):
        done = self.complete(self.draft(), [{"method": "cash", "amount": 3000}])
        before = self.c.get(f"/receipt/{done['id']}").text
        self.assertNotIn("qr3", before)
        with mock.patch.object(qrlinks, "social_html", return_value=""):
            self.assertEqual(self.c.get(f"/receipt/{done['id']}").text, before)

    def test_page_shows_the_whatsapp_code_and_the_written_line(self):
        done = self.complete(self.draft(), [{"method": "cash", "amount": 3000}])
        before = self.c.get(f"/receipt/{done['id']}").text
        r = self.c.put("/api/settings/receipt", headers=H,
                       json={"qr_whatsapp": "010 0000 0000", "qr_facebook": FB, "qr_instapay": IP})
        self.assertEqual(r.status_code, 200)
        page = self.c.get(f"/receipt/{done['id']}").text
        self.assertEqual(page.count("<div class='qr3'>"), 1)          # one code: the WhatsApp
        self.assertIn("<figcaption>اطلب على واتساب</figcaption>", page)
        self.assertIn("<p class='s'>", page)                          # the written line under it
        self.assertIn("فيسبوك: www.facebook.com/example.pharmacy", page)      # the stored link without its https://
        self.assertIn("<bdi>فيسبوك: www.facebook.com/example.pharmacy<br>إنستاباي: ipn.eg/S/example/instapay/0AbCdE</bdi>", page)
        # and the page is the old page plus that block, nothing else moved
        self.assertEqual(page.replace(qrlinks.social_html(rs.get(self.db, self.ctx.org_id)), ""), before)

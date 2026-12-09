"""Request 741: one WhatsApp QR and a written Facebook / InstaPay line. Pure functions, no database."""
import pytest

from app.printing import escpos, qrlinks

FULL = {"qr_whatsapp": "01012345678", "qr_facebook": "صيدلية المثال", "qr_instapay": "example@instapay", "paper": 80}


def test_qr_is_the_normalized_whatsapp_link():
    assert qrlinks.social_qr(FULL) == ("https://wa.me/201012345678", "اطلب على واتساب")


def test_qr_off_when_whatsapp_empty():
    assert qrlinks.social_qr({**FULL, "qr_whatsapp": ""}) is None
    assert "<figure" not in qrlinks.social_html({**FULL, "qr_whatsapp": ""})


def test_note_has_both_parts_as_typed_one_per_line():
    assert qrlinks.social_note(FULL) == "فيسبوك: صيدلية المثال\nإنستاباي: example@instapay"


@pytest.mark.parametrize("empty", ["", "  ", None])
def test_empty_setting_leaves_no_label(empty):
    note = qrlinks.social_note({**FULL, "qr_instapay": empty})
    assert note == "فيسبوك: صيدلية المثال" and "إنستاباي" not in note
    note = qrlinks.social_note({**FULL, "qr_facebook": empty})
    assert note == "إنستاباي: example@instapay" and "فيسبوك" not in note


@pytest.mark.parametrize("typed,printed", [
    ("https://facebook.com/x", "facebook.com/x"), ("http://facebook.com/x", "facebook.com/x"),
    ("HTTPS://facebook.com/x", "facebook.com/x"), ("facebook.com/https://x", "facebook.com/https://x"),
    ("  https://x.com/a/  ", "x.com/a/")])
def test_http_prefix_dropped_only_at_start(typed, printed):
    assert qrlinks.social_note({"qr_facebook": typed}) == "فيسبوك: " + printed


def test_prefix_only_value_is_empty():
    assert qrlinks.social_note({"qr_facebook": "https://", "qr_instapay": "a"}) == "إنستاباي: a"


def test_nothing_set_gives_nothing():
    cfg = {"qr_whatsapp": "", "qr_facebook": "", "qr_instapay": "", "paper": 80}
    assert qrlinks.social_note(cfg) == "" and qrlinks.social_html(cfg) == ""


def test_html_uses_only_existing_classes_and_escapes():
    html = qrlinks.social_html({**FULL, "qr_facebook": "<b>x</b>"})
    assert html.count("<figure class='qr'>") == 1 and "<p class='s'>" in html
    assert "<b>x</b>" not in html and "&lt;b&gt;" in html


def test_whatsapp_only_has_code_and_no_line():
    html = qrlinks.social_html({**FULL, "qr_facebook": "", "qr_instapay": ""})
    assert "<figure" in html and "<p class='s'>" not in html


@pytest.mark.parametrize("width", [escpos.DOTS_80MM, escpos.DOTS_58MM])
def test_note_image_fits_paper(width):
    try:
        escpos.find_font()
    except escpos.PrinterError:
        pytest.skip("no receipt font")
    img = escpos.receipt_footer_note(width, qrlinks.social_note(FULL))
    assert img.width == width and img.height > 0
    assert min(img.getdata()) == 0                      # something was drawn
    assert escpos.receipt_footer_note(width, "") is None


@pytest.mark.parametrize("width", [escpos.DOTS_80MM, escpos.DOTS_58MM])
def test_the_two_parts_are_two_lines(width):
    try:
        escpos.find_font()
    except escpos.PrinterError:
        pytest.skip("no receipt font")
    one = escpos.receipt_footer_note(width, qrlinks.social_note({"qr_facebook": "fb.com/x"}))
    two = escpos.receipt_footer_note(width, qrlinks.social_note({"qr_facebook": "fb.com/x", "qr_instapay": "ipn.eg/y"}))
    assert two.height == 2 * (one.height - 12) + 12     # one drawn line per part, same line height

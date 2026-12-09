"""What the receipt QR codes point to (F27): turn what the owner types into a working link and give each
code a short caption, so the customer knows what scanning it does.

The owner may type an Egyptian mobile number (WhatsApp) or paste any link (Facebook page, Google Maps
location, the InstaPay payment link copied from the InstaPay app, ...)."""
from __future__ import annotations

import re
from html import escape
from urllib.parse import urlsplit

_MOBILE = re.compile(r"^(?:\+?20|0020|0)?(1[0125]\d{8})$")


def normalize(text: str) -> str:
    """An Egyptian mobile number -> its wa.me link; anything else is kept as typed (trimmed)."""
    t = str(text or "").strip()
    m = _MOBILE.match(re.sub(r"[\s\-()]", "", t))
    return f"https://wa.me/20{m.group(1)}" if m else t


_CAPTIONS = (
    (("wa.me", "whatsapp.com"), "اطلب على واتساب"),
    (("maps.app.goo.gl", "goo.gl", "maps.google.com", "google.com"), "موقعنا على الخريطة"),
    (("facebook.com", "fb.com", "fb.me", "m.facebook.com"), "تابعنا على فيسبوك"),
    (("instagram.com",), "تابعنا على إنستجرام"),
    (("ipn.eg", "instapay.eg"), "ادفع بإنستاباي"),
)


def auto_caption(link: str) -> str:
    """Default caption from the link's site; the owner's own caption always wins."""
    try:
        host = (urlsplit(link).hostname or "").lower()
    except ValueError:
        return ""
    host = host[4:] if host.startswith("www.") else host
    for hosts, caption in _CAPTIONS:
        if host in hosts and (caption != "موقعنا على الخريطة" or host != "google.com" or "/maps" in link):
            return caption
    return ""


def caption(link: str, own: str = "") -> str:
    return (own or "").strip() or auto_caption(link)


# The three small codes side by side at the bottom of the receipt (owner 09/12): one setting each, empty by
# default, a fixed short caption each. Listed right to left, the way the row is read on paper.
SOCIAL = (
    ("qr_facebook", "تابعنا على فيسبوك"),
    ("qr_whatsapp", "اطلب على واتساب"),
    ("qr_instapay", "ادفع بإنستاباي"),
)
SOCIAL_KEYS = tuple(k for k, _ in SOCIAL)
_BARE_HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]*\.[A-Za-z]{2,}(?:[/?#]\S*)?$")


def social_link(key: str, text: str) -> str:
    """What is stored for one of the three codes: the WhatsApp field takes a mobile number or a link;
    a link typed without https:// gets it (a phone opens a code only when it holds a full link)."""
    t = str(text or "").strip()
    if key == "qr_whatsapp":
        t = normalize(t)
    return "https://" + t if _BARE_HOST.match(t) else t


def social(cfg: dict) -> list[tuple[str, str]]:
    """(link, caption) of the codes that are set, in printing order; empty settings give nothing."""
    return [(cfg[k], cap) for k, cap in SOCIAL if cfg.get(k)]


def social_html(cfg: dict) -> str:
    """The same row on the browser receipt; "" when no link is set, so the page is unchanged."""
    from . import qr
    figs = []
    for text, cap in social(cfg):
        try:
            code = qr.svg(qr.encode(text), 19 if cfg.get("paper") == 80 else 17)
        except qr.QRTooLong:
            continue
        figs.append(f"<figure class='qr'>{code}<figcaption>{escape(cap)}</figcaption></figure>")
    return f"<div class='qr3'>{''.join(figs)}</div>" if figs else ""

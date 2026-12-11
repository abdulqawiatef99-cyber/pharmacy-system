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


def social_qr(cfg: dict) -> tuple[str, str] | None:
    """The single code on the receipt (manager 09/12, request 741): the pharmacy's WhatsApp, as (link, caption).
    None when the WhatsApp setting is empty."""
    text = social_link("qr_whatsapp", cfg.get("qr_whatsapp"))
    return (text, dict(SOCIAL)["qr_whatsapp"]) if text else None


_NOTE = (("qr_facebook", "فيسبوك"), ("qr_instapay", "إنستاباي"))
_PREFIX = re.compile(r"^https?://", re.I)     # only a leading http:// or https:// is dropped; the rest is printed as typed


def social_note(cfg: dict) -> str:
    """The written lines under the code: "name: text" for Facebook and InstaPay, the text as the owner typed it
    in the settings (a leading http:// or https:// and a closing "/" are dropped), one setting per line in the settings' own order
    (manager 09/12, request 741 v3.2). A setting with nothing left leaves out its whole part (no label alone);
    "" when both are."""
    parts = []
    for k, label in _NOTE:
        value = _PREFIX.sub("", str(cfg.get(k) or "").strip()).strip()   # 741 v3: a space after the prefix goes too
        value = value.rstrip("/").rstrip()   # a closing "/" jumps to the start of an Arabic line on paper (Codex P2 on #753)
        if value:
            parts.append(f"{label}: {value}")
    return "\n".join(parts)


def social_html(cfg: dict) -> str:
    """The same on the browser receipt: the WhatsApp code and the written line; "" when nothing is set, so the
    page is unchanged. Uses only classes receipt.css already has: .qr3, figure.qr, p.s."""
    from . import qr
    out = ""
    one = social_qr(cfg)
    if one:
        try:
            code = qr.svg(qr.encode(one[0]), 19 if cfg.get("paper") == 80 else 17)
            out = f"<div class='qr3'><figure class='qr'>{code}<figcaption>{escape(one[1])}</figcaption></figure></div>"
        except qr.QRTooLong:
            pass
    note = social_note(cfg)
    return out + (f"<p class='s'><bdi>{escape(note).replace(chr(10), '<br>')}</bdi></p>" if note else "")

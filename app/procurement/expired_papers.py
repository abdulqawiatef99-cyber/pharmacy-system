"""The papers of the expired returns, A4, in formal Arabic (decision 715 of 2026): the request to the supplier with the notice to the
Authority's branch behind it, and the register. The program prints them; the owner hands them over himself."""
from __future__ import annotations

from html import escape as e

from ..printing.settings import fmt_month
from ..sales.service import qty_words
from .expired_returns import RULES

PAGE = ('<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>{title}</title><link rel="stylesheet" href="/static/doc.css"></head><body>{body}<script src="/static/print.js"></script></body></html>')


def _day(iso: str | None) -> str:
    """31/12/2026, read from left to right inside an Arabic line."""
    return f'<bdi dir="ltr">{iso[8:10]}/{iso[5:7]}/{iso[:4]}</bdi>' if iso else "—"


def _month(iso: str | None) -> str:
    return f'<bdi dir="ltr">{e(fmt_month(iso))}</bdi>'


def _name(r: dict) -> str:
    return f"<bdi>{e(r['name_en'] or r['name_ar'] or '')}</bdi>"


def _head(org: str, title: str) -> str:
    return f"<header><h1>{e(org)}</h1><h2>{e(title)}</h2></header>"


def _items(rows: list[dict], *, supplier: str | None = None) -> str:
    body = "".join(
        f"<tr><td>{n}</td><td>{_name(r)}</td><td><bdi>{e(r['box_batch'])}</bdi></td><td class='n'>{_month(r['expiry_date'])}</td>"
        f"<td>{e(qty_words(r['qty_base'], r))}</td><td><bdi>{e(r['invoice_no'] or '—')}</bdi></td><td class='n'>{_day(r['invoice_date'])}</td></tr>"
        for n, r in enumerate(rows, 1))
    return ("<table><thead><tr><th>م</th><th>الصنف</th><th>رقم التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>رقم فاتورة الشراء</th><th>تاريخها</th></tr></thead>"
            f"<tbody>{body}</tbody></table>")


def request_page(org: str, q: dict) -> str:
    """The request to the supplier, and on a sheet of its own the notice to the Authority's branch."""
    items, title = _items(q["rows"]), f"طلب استلام أدوية منتهية الصلاحية رقم {q['request_no']}"
    ask = (f'<main class="doc">{_head(org, title)}<p>السادة: <b>{e(q["supplier"])}</b></p><p>تاريخ الطلب: {_day(q["requested_on"])}</p>'
           f'<p>نرجو استلام الأدوية الآتية المورَّدة منكم بعد انتهاء صلاحيتها، وفق قرار رئيس هيئة الدواء المصرية رقم {RULES["decision"]}، في موعد أقصاه'
           f' {_day(q["due"])} (خمسة عشر يومًا من تاريخ الطلب)، وتسليمنا إيصالًا مؤرخًا بالأصناف والكميات المستلمة.</p>{items}'
           '<p>المرفقات: صورة من كل فاتورة شراء مذكورة أعلاه.</p>'
           '<div class="sign"><p>ختم الصيدلية وتوقيعها: ................</p><p>استلم الطلب (الاسم والتوقيع والتاريخ): ................</p></div></main>')
    tell = (f'<main class="doc sheet">{_head(org, "إخطار بأدوية منتهية الصلاحية")}<p>السادة: <b>هيئة الدواء المصرية، فرع ................</b></p>'
            f'<p>التاريخ: {_day(q["requested_on"])}</p><p>نحيطكم علمًا بأن الصيدلية عزلت الأدوية الآتية بعد انتهاء صلاحيتها، وقيّدتها في سجل الأدوية المنتهية،'
            f' وطلبت من المورد «{e(q["supplier"])}» استلامها بالطلب رقم {q["request_no"]} بتاريخ {_day(q["requested_on"])}، وفق القرار رقم {RULES["decision"]}.</p>{items}'
            '<div class="sign"><p>ختم الصيدلية وتوقيعها: ................</p><p>وارد الفرع (الرقم والتاريخ): ................</p></div></main>')
    return PAGE.format(title=e(title), body=ask + tell)


def register_page(org: str, rows: list[dict], date_from: str, date_to: str) -> str:
    body = "".join(
        f"<tr><td>{n}</td><td class='n'>{_day(r['day'])}</td><td>{_name(r)}</td><td><bdi>{e(r['box_batch'])}</bdi></td><td class='n'>{_month(r['expiry_date'])}</td>"
        f"<td>{e(qty_words(r['qty_base'], r))}</td><td>{e(r['supplier'] or 'غير معروف')}</td><td><bdi>{e(r['invoice_no'] or '—')}</bdi></td>"
        f"<td>{r['request_no'] or '—'}{' في ' + _day(r['requested_on']) if r['request_no'] else ''}</td>"
        f"<td><bdi>{e(r['receipt_no'] or '—')}</bdi>{' في ' + _day(r['received_on']) if r['receipt_no'] else ''}</td><td>{e(r['by_name'] or '')}</td></tr>"
        for n, r in enumerate(rows, 1))
    table = ("<table><thead><tr><th>م</th><th>تاريخ العزل</th><th>الصنف</th><th>رقم التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>المورد</th><th>الفاتورة</th>"
             f"<th>الطلب</th><th>إيصال المورد</th><th>المسجِّل</th></tr></thead><tbody>{body or '<tr><td colspan=11>لا توجد أدوية مقيدة في هذه المدة</td></tr>'}</tbody></table>")
    title = "سجل الأدوية منتهية الصلاحية"
    return PAGE.format(title=title, body=f'<main class="doc wide">{_head(org, title)}<p>من {_day(date_from)} إلى {_day(date_to)}</p>{table}</main>')

"""The papers of the expired returns, A4, in formal Arabic (decision 715 of 2026): the request to the supplier with the notice to the
Authority's branch behind it, and the register. The program prints them; the owner hands them over himself."""
from __future__ import annotations

from calendar import monthrange
from html import escape as e

from ..core.messages import day_read
from ..printing.settings import fmt_month
from ..sales.service import qty_words
from .expired_returns import RULES

PAGE = ('<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>{title}</title><link rel="stylesheet" href="/static/doc.css"></head><body>{body}<script src="/static/print.js"></script></body></html>')


def _dmy(iso: str | None) -> str:
    """31/12/2026, read from left to right inside an Arabic line."""
    return f'<bdi dir="ltr">{day_read(iso)}</bdi>' if iso else "—"


def _box_dmy(iso: str) -> str:
    """12/2026 when it is a month's last day, which is how a box that shows a month only is kept; or the day the box shows."""
    y, m, d = (int(x) for x in iso.split("-"))
    return f'<bdi dir="ltr">{e(fmt_month(iso))}</bdi>' if d == monthrange(y, m)[1] else _dmy(iso)


def _name(r: dict) -> str:
    return f"<bdi>{e(r['name_en'] or r['name_ar'] or '')}</bdi>"


def _head(org: dict, title: str) -> str:
    """The pharmacy's name, with the lines its own receipt carries under it (its address and its telephone)."""
    lines = "".join(f'<p class="at">{e(x)}</p>' for x in org["lines"] if x and x.strip())
    return f"<header><h1>{e(org['name'])}</h1>{lines}<h2>{e(title)}</h2></header>"


def pharmacy(db, org_id: str) -> dict:
    from ..printing import settings
    return {"name": db.one("SELECT name FROM organizations WHERE id=?", (org_id,))["name"], "lines": settings.get(db, org_id)["lines"]}


def _items(rows: list[dict], *, supplier: str | None = None) -> str:
    body = "".join(
        f"<tr><td>{n}</td><td>{_name(r)}</td><td><bdi>{e(r['box_batch'])}</bdi></td><td class='n'>{_box_dmy(r['expiry_date'])}</td>"
        f"<td class='n'>{e(qty_words(r['qty_base'], r))}</td><td><bdi>{e(r['invoice_no'] or '—')}</bdi></td><td class='n'>{_dmy(r['invoice_date'])}</td></tr>"
        for n, r in enumerate(rows, 1))
    return ("<table><thead><tr><th>م</th><th>الصنف</th><th>رقم التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>رقم فاتورة الشراء</th><th>تاريخها</th></tr></thead>"
            f"<tbody>{body}</tbody></table>")


def reminder_page(org: dict, q: dict, today: str) -> str:
    """The letter to a supplier whose fifteen days have passed and who took nothing yet."""
    title = f"تذكير بالطلب رقم {q['request_no']}: استلام أدوية منتهية الصلاحية"
    body = (f'<main class="doc">{_head(org, title)}<p>السادة: <b>{e(q["supplier"])}</b></p><p>التاريخ: {_dmy(today)}</p>'
            f'<p>طلبنا منكم بتاريخ {_dmy(q["requested_on"])} استلام الأدوية الآتية المورَّدة منكم بعد انتهاء صلاحيتها، وانتهى موعد استلامها في {_dmy(q["due"])}'
            f' وفق قرار رئيس هيئة الدواء المصرية رقم {RULES["decision"]}، ولم تُستلم حتى تاريخه. نرجو استلامها وتسليمنا إيصالًا مؤرخًا بالأصناف والكميات.</p>'
            f'{_items(q["rows"])}<div class="sign"><p>ختم الصيدلية وتوقيعها: ................</p><p>استلم التذكير (الاسم والتوقيع والتاريخ): ................</p></div></main>')
    return PAGE.format(title=e(title), body=body)


def request_page(org: dict, q: dict) -> str:
    """The request to the supplier, and on a sheet of its own the notice to the Authority's branch."""
    items, title = _items(q["rows"]), f"طلب استلام أدوية منتهية الصلاحية رقم {q['request_no']}"
    ask = (f'<main class="doc">{_head(org, title)}<p>السادة: <b>{e(q["supplier"])}</b></p><p>تاريخ الطلب: {_dmy(q["requested_on"])}</p>'
           f'<p>نرجو استلام الأدوية الآتية المورَّدة منكم بعد انتهاء صلاحيتها، وفق قرار رئيس هيئة الدواء المصرية رقم {RULES["decision"]}، في موعد أقصاه'
           f' {_dmy(q["due"])} (خمسة عشر يومًا من تاريخ الطلب)، وتسليمنا إيصالًا مؤرخًا بالأصناف والكميات المستلمة.</p>{items}'
           '<p>المرفقات: صورة من كل فاتورة شراء مذكورة أعلاه.</p>'
           '<div class="sign"><p>ختم الصيدلية وتوقيعها: ................</p><p>استلم الطلب (الاسم والتوقيع والتاريخ): ................</p></div></main>')
    tell = (f'<main class="doc sheet">{_head(org, "إخطار بأدوية منتهية الصلاحية")}<p>السادة: <b>هيئة الدواء المصرية، فرع ................</b></p>'
            f'<p>التاريخ: {_dmy(q["requested_on"])}</p><p>نحيطكم علمًا بأن الصيدلية عزلت الأدوية الآتية بعد انتهاء صلاحيتها، وقيّدتها في سجل الأدوية المنتهية،'
            f' وطلبت من المورد «{e(q["supplier"])}» استلامها بالطلب رقم {q["request_no"]} بتاريخ {_dmy(q["requested_on"])}، وفق القرار رقم {RULES["decision"]}.</p>{items}'
            '<p>رقم ترخيص الصيدلية: ................</p>'
            '<div class="sign"><p>ختم الصيدلية وتوقيعها: ................</p><p>وارد الفرع (الرقم والتاريخ): ................</p></div></main>')
    return PAGE.format(title=e(title), body=ask + tell)


def early_page(org: dict, supplier: str, rows: list[dict], today: str) -> str:
    """Six months or less before the date: what the supplier is asked to agree to take. He may refuse."""
    title = "طلب استرداد أدوية قاربت انتهاء الصلاحية"
    body = "".join(
        f"<tr><td>{n}</td><td>{_name(r)}</td><td><bdi>{e(r['box_batch'])}</bdi></td><td class='n'>{_box_dmy(r['expiry_date'])}</td><td class='n'>{r['packs']} علبة</td>"
        f"<td><bdi>{e(r['invoice_no'] or '—')}</bdi></td><td class='n'>{_dmy(r['invoice_date'])}</td><td></td></tr>" for n, r in enumerate(rows, 1))
    return PAGE.format(title=title, body=(
        f'<main class="doc">{_head(org, title)}<p>السادة: <b>{e(supplier)}</b></p><p>التاريخ: {_dmy(today)}</p>'
        f'<p>نرجو الموافقة على استرداد الأدوية الآتية المورَّدة منكم، والمتبقي على انتهاء صلاحيتها ستة أشهر أو أقل، وفق قرار رئيس هيئة الدواء المصرية رقم {RULES["decision"]}،'
        ' وإفادتنا بما توافقون على استلامه وقيمته.</p>'
        "<table><thead><tr><th>م</th><th>الصنف</th><th>رقم التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>رقم فاتورة الشراء</th><th>تاريخها</th><th>رد المورد</th></tr></thead>"
        f'<tbody>{body}</tbody></table><div class="sign"><p>ختم الصيدلية وتوقيعها: ................</p><p>رد المورد (الاسم والتوقيع والتاريخ): ................</p></div></main>'))


def _left(r: dict) -> str:
    """What the supplier left of a row: put apart again it has a row of its own, and the two read as more boxes than the lot held."""
    if not r["received_on"] or r["taken_base"] is None or r["taken_base"] >= r["qty_base"]:
        return ""
    return f"، استلم المورد منها {qty_words(r['taken_base'], r)}" if r["taken_base"] else "، ولم يستلم المورد منها شيئًا"


def register_page(org: dict, rows: list[dict], date_from: str, date_to: str) -> str:
    body = "".join(
        f"<tr><td>{n}</td><td class='n'>{_dmy(r['day'])}</td><td>{_name(r)}</td><td><bdi>{e(r['box_batch'])}</bdi></td><td class='n'>{_box_dmy(r['expiry_date'])}</td>"
        f"<td>{e(qty_words(r['qty_base'], r))}{e(_left(r))}</td><td>{e(r['supplier'] or 'غير معروف')}</td><td><bdi>{e(r['invoice_no'] or '—')}</bdi></td>"
        f"<td>{r['request_no'] or '—'}{' في ' + _dmy(r['requested_on']) if r['request_no'] else ''}</td>"
        f"<td><bdi>{e(r['receipt_no'] or '—')}</bdi>{' في ' + _dmy(r['received_on']) if r['receipt_no'] else ''}</td><td>{e(r['by_name'] or '')}</td></tr>"
        for n, r in enumerate(rows, 1))
    table = ("<table><thead><tr><th>م</th><th>تاريخ العزل</th><th>الصنف</th><th>رقم التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>المورد</th><th>الفاتورة</th>"
             f"<th>الطلب</th><th>إيصال المورد</th><th>المسجِّل</th></tr></thead><tbody>{body or '<tr><td colspan=11>لا توجد أدوية مقيدة في هذه المدة</td></tr>'}</tbody></table>")
    title = "سجل الأدوية منتهية الصلاحية"
    return PAGE.format(title=title, body=f'<main class="doc wide">{_head(org, title)}<p>من {_dmy(date_from)} إلى {_dmy(date_to)}</p>{table}</main>')

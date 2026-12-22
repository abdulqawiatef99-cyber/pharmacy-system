"""Purchase entry preferences and sanity thresholds, stored per pharmacy."""
import json

from ..core import audit
from ..core.errors import Forbidden, ValidationFailed

FIELD_ORDER = ("qty", "expiry", "discount", "bonus", "batch", "public_price", "tax_margin")
THRESHOLDS = {
    "qty_multiple": (5, 1, 100, "مضاعف الكمية المعتادة"),
    "qty_min": (20, 1, 1000000, "أقل كمية للمراجعة"),
    "public_delta_pct": (90, 1, 1000, "فرق السعر عن سعر الجمهور %"),
    "last_cost_delta_pct": (80, 1, 1000, "فرق السعر عن آخر تكلفة %"),
    # free boxes per paid box above which a line asks for a reason; read only with FIRST_PURCHASE_CHECKS on
    "bonus_ratio": (1, 1, 100, "أقصى بونص لكل علبة مدفوعة"),
}
# Plan item 14 (review 15/12/2026, purchasing N3): the price a box arrives at (bonus included), free boxes above the
# paid ones, and a gap equal to the limit. New purchase behaviour, so OFF by default and only the owner turns it on
# or off; off = the checks before this change, exactly (`sanity.unusual_issues`).
FIRST_PURCHASE_CHECKS = "first_purchase_checks"
# the three figures that decide how strong the first purchase checks are: while the switch is on they are the owner's
# alone too, or a manager with settings.manage widens them and the switch still reads on while it catches nothing
FIRST_PURCHASE_FIGURES = ("public_delta_pct", "last_cost_delta_pct", "bonus_ratio")
SWITCH_OWNER_ONLY = "فتح وإغلاق فحص الخصم والبونص غير المعتاد للمالك فقط"
SWITCH_INVALID = "اختر فتح فحص الخصم والبونص غير المعتاد أو إغلاقه"


def get(db, org_id):
    stored = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='purchase_entry'", (org_id,))
    # require_expiry (review 14/12/2026 F4/F6): off = today's behaviour, a drug with no expiry only warns
    defaults = {"field_order": list(FIELD_ORDER), **{k: v[0] for k, v in THRESHOLDS.items()}, "require_expiry": False,
                FIRST_PURCHASE_CHECKS: False}
    return {**defaults, **(json.loads(stored["value"]) if stored else {})}


# The «ضريبة الأصناف» button in a purchase invoice ships CLOSED (owner 09/12/2026: a button that writes money on
# its own opens only after he has tried it). Closed = exactly the screen that exists today.
VAT_BUTTON_KEY = "purchase_vat_button"


def vat_button_on(db, org_id) -> bool:
    row = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, VAT_BUTTON_KEY))
    return bool(row) and row["value"] == "1"


def vat_button_setting(db, org_id) -> dict:
    return {"vat_button": vat_button_on(db, org_id)}


def save_vat_button(db, ctx, body: dict) -> dict:
    ctx.require("settings.manage")
    # bool("0") is True: the switch reads what it means, and nothing else opens it (same lesson as stock_reprice)
    raw = (body or {}).get("vat_button")
    on = raw is True or raw == 1 or (isinstance(raw, str) and raw.strip().lower() in ("1", "true", "on"))
    before = vat_button_on(db, ctx.org_id)
    with db.transaction():
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, ?, ?)"
                   " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                   (ctx.org_id, VAT_BUTTON_KEY, "1" if on else "0"))
        audit.record(db, ctx, "settings.purchase_vat_button", "organization", ctx.org_id,
                     before={"vat_button": before}, after={"vat_button": on})
    return vat_button_setting(db, ctx.org_id)


def save(db, ctx, changes):
    ctx.require("settings.manage")
    if not isinstance(changes, dict) or set(changes) - {"field_order", "require_expiry", FIRST_PURCHASE_CHECKS,
                                                        *THRESHOLDS}:
        raise ValidationFailed("إعدادات إدخال الشراء غير صحيحة")
    if "require_expiry" in changes and type(changes["require_expiry"]) is not bool:
        raise ValidationFailed("اختيار «الدواء لا يدخل بدون صلاحية» لازم يكون مفتوح أو مقفول")
    if FIRST_PURCHASE_CHECKS in changes and type(changes[FIRST_PURCHASE_CHECKS]) is not bool:
        raise ValidationFailed(SWITCH_INVALID, code="switch_invalid")
    if "field_order" in changes:
        order = changes["field_order"]
        if (not isinstance(order, list) or not all(isinstance(field, str) for field in order)
                or sorted(order) != sorted(FIELD_ORDER)):
            raise ValidationFailed("اختار كل حقول الشراء مرة واحدة في ترتيب الإدخال")
    for key, (_, low, high, label) in THRESHOLDS.items():
        if key in changes and (type(changes[key]) is not int or not low <= changes[key] <= high):
            raise ValidationFailed(f"{label} لازم يكون رقم صحيح من {low} إلى {high}")
    with db.transaction():
        before = get(db, ctx.org_id)
        # the screen sends every setting on each save: the same value is no change, so whoever may save the other
        # settings still can; turning the switch itself on or off is the owner's alone (audited below like the rest)
        if FIRST_PURCHASE_CHECKS in changes and not ctx.is_owner \
                and changes[FIRST_PURCHASE_CHECKS] != first_purchase_checks(before):
            raise Forbidden(SWITCH_OWNER_ONLY, code="owner_only")
        # review 20/12/2026 (P2): the same while the switch is on for the three figures it is measured with, so the
        # lock is on what the check does and not only on its name; off, they stay ordinary settings for a manager
        if first_purchase_checks({**before, **changes}) and not ctx.is_owner \
                and any(key in changes and changes[key] != before[key] for key in FIRST_PURCHASE_FIGURES):
            raise Forbidden(SWITCH_OWNER_ONLY, code="owner_only")
        after = {**before, **changes}
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'purchase_entry', ?)"
                   " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                   (ctx.org_id, json.dumps(after)))
        audit.record(db, ctx, "purchase.entry_settings", "organization", ctx.org_id, before=before, after=after)
    return after


def require_expiry(db, org_id) -> bool:
    return get(db, org_id).get("require_expiry") is True


def first_purchase_checks(settings: dict) -> bool:
    return settings.get(FIRST_PURCHASE_CHECKS) is True

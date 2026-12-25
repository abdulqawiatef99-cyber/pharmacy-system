"""Permission codes and the default roles created for every new organization.

Permissions are checked in the service layer (not only the UI), so a request
from any client is subject to the same rules.

Effective permissions of a person = (role defaults ∪ grants) − denies, where
grants/denies are per-person exceptions the owner sets. The owner role always
has everything and can never be restricted.

A person who lacks a permission can still do the action if an approver (the
owner or a manager) types his PIN on the same screen: the request then carries
the approver, `require()` accepts the approver's permissions, and the audit row
records who approved. The four rights of PASSWORD_SESSION_PERMISSIONS are never
lent that way: their holder signs in with his password.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .errors import Forbidden

PERMISSIONS: dict[str, str] = {
    "items.read": "عرض الأصناف",
    "items.write": "إضافة وتعديل الأصناف",
    "items.add_duplicate": "إضافة صنف شبه صنف متسجل (صنف مكرر)",
    "items.price": "تحديث سعر الجمهور",
    "items.import": "استيراد الأصناف",
    "items.no_return": "تحديد الأقسام التي لا يُقبل إرجاعها",
    "items.hidden": "رؤية وبيع الأصناف المخفية",
    "items.groups": "تحديد المجموعات العلاجية (البدائل)",
    "suppliers.read": "عرض الموردين",
    "suppliers.write": "إضافة وتعديل الموردين",
    "suppliers.pay": "تسجيل دفع للموردين",
    "suppliers.pay_advance": "دفع للمورد أكتر من المستحق عليه (دفعة مقدمة بسبب مكتوب)",
    "purchases.read": "عرض فواتير الشراء",
    "purchases.create": "إدخال فواتير الشراء",
    "purchases.edit": "مراجعة وتعديل فواتير الشراء",
    "purchases.approve": "اعتماد فواتير الشراء وإضافتها للمخزون",
    "purchases.cancel": "إلغاء فاتورة شراء معتمدة",
    "purchases.return_bonus_part": "مرتجع جزئي لسطر شراء عليه بونص (بسبب مكتوب)",
    "purchases.return_by_box": "مرتجع مورد بالعلبة",
    "purchases.return_over_cost": "مرتجع للمورد من غير فاتورة بقيمة أعلى من التكلفة (بسبب مكتوب)",
    "inventory.read": "عرض المخزون",
    "shortages.book": "كشكول النواقص: كتابة الرسائل والصور",
    "shortages.convert": "تحويل رسالة في كشكول النواقص إلى صنف ناقص",
    "staff.messages": "الرسائل والمهام بين الموظفين",
    "inventory.adjust": "تسويات المخزون",
    "inventory.expired_bulk_zero": "تصفير المنتهي جماعي (تسوية واحدة للتشغيلات المنتهية المختارة، بسبب مكتوب)",
    "inventory.count": "تسجيل الجرد",
    "costs.read": "عرض التكلفة والربح",
    "users.manage": "المستخدمون والصلاحيات",
    "users.permissions": "فتح وقفل صلاحيات الموظفين (غير المالك والمدير، وفي حدود صلاحياته)",
    "settings.manage": "الإعدادات والنسخ الاحتياطي والتحديث",
    "payroll.manage": "الحضور والرواتب والسلف",
    "audit.read": "عرض سجل العمليات",
    "sales.read": "فتح فواتير البيع",
    "sales.create": "البيع (البائع)",
    "sales.totals": "عرض إجمالي المبيعات وفواتير كل الموظفين",
    "sales.credit": "البيع الآجل على حساب العميل",
    "sales.delivery_to_credit": "تصحيح فاتورة توصيل محفوظة نقدي إلى آجل على حساب العميل (بسبب مكتوب)",
    "sales.below_cost": "خصم يوصّل الصنف لسعر التكلفة بالضبط (بسبب مكتوب؛ تحت التكلفة ممنوع لأي حد)",
    "sales.pick_lot": "اختيار الصلاحية التي يُباع منها الصنف (بدل الأقرب)",
    "sales.price": "تغيير سعر صنف داخل فاتورة البيع (لهذه الفاتورة وحدها)",
    "sales.void": "إلغاء فاتورة بيع",
    "sales.return": "مرتجع فاتورة باعها بنفسه",
    "sales.return_others": "مرتجع فاتورة باعها شخص آخر",
    "sales.return_late": "مرتجع بعد مدة المرتجع",
    "sales.return_restricted": "مرتجع أصناف لا ترتجع (ثلاجة واستعمال شخصي)",
    "sales.refund_other_method": "رد مرتجع نقدي لفاتورة اتدفعت ببطاقة أو تحويل (بسبب مكتوب)",
    "customers.manage": "إدارة العملاء والآجل",
    "customers.credit_only": "تحديد عميل «آجل فقط»، وقبول دفع غير الآجل منه بسبب مكتوب",
    "contracts.manage": "التعاقدات وخصوماتها",
    "cash.close": "إغلاق الشيفت (عدّ الخزينة)",
    "cash.see_expected": "معرفة المتوقع في الخزينة",
    "balances.correct": "تصحيح أرصدة الموردين والعملاء بعد النقل (بسبب مكتوب)",
    "cash.manage": "الصرف والإيداع من الخزينة وفتحها",
    "expenses.record": "تسجيل مصروف (ينتظر الموافقة)",
    "expenses.approve": "اعتماد المصروفات",
    "notifications.read": "استلام الإشعارات",
    "safety.read": "عرض تنبيهات السلامة الدوائية",
    "safety.manage": "إنشاء وتعطيل قواعد السلامة",
    "safety.approve": "اعتماد قواعد السلامة وربط المواد الفعالة",
    "safety.override": "تجاوز تنبيه سلامة مرتفع الخطورة بسبب مكتوب",
    "safety.override_critical": "تجاوز تنبيه حرج (بعد مراجعة مختص)",
}

# Permission groups, in the order the users screen shows them.
GROUPS: list[tuple[str, list[str]]] = [
    ("البيع", ["sales.create", "sales.credit", "sales.delivery_to_credit", "sales.read", "sales.below_cost", "sales.pick_lot", "sales.price", "sales.void", "customers.manage", "customers.credit_only", "contracts.manage"]),
    ("المرتجع", ["sales.return", "sales.return_others", "sales.return_late", "sales.return_restricted", "sales.refund_other_method"]),
    ("ما يراه", ["sales.totals", "costs.read", "cash.see_expected", "notifications.read", "audit.read"]),
    ("الشراء والأصناف", ["purchases.create", "purchases.read", "purchases.edit", "purchases.approve",
                         "purchases.cancel", "purchases.return_bonus_part", "purchases.return_by_box", "purchases.return_over_cost", "items.read", "items.write", "items.add_duplicate", "items.price", "items.import", "items.no_return", "items.hidden",
                         "items.groups", "suppliers.read", "suppliers.write", "suppliers.pay", "suppliers.pay_advance"]),
    ("المخزون", ["inventory.read", "inventory.count", "inventory.adjust", "inventory.expired_bulk_zero"]),
    ("كشكول النواقص", ["shortages.book", "shortages.convert"]),
    ("الرسائل والمهام", ["staff.messages"]),
    ("النقدية", ["cash.close", "cash.manage", "expenses.record", "expenses.approve", "balances.correct"]),
    ("السلامة الدوائية", ["safety.read", "safety.override", "safety.override_critical",
                          "safety.manage", "safety.approve"]),
    ("الإدارة", ["users.manage", "users.permissions", "settings.manage", "payroll.manage"]),
]
assert sorted(p for _, ps in GROUPS for p in ps) == sorted(PERMISSIONS), "every permission in one group"

_EMPLOYEE = ["items.read", "suppliers.read", "purchases.read", "purchases.create", "purchases.edit",
             "inventory.read", "inventory.count", "shortages.book", "staff.messages", "safety.read", "sales.read", "sales.create",
             "sales.return", "cash.close", "expenses.record"]

# code -> (display name, permissions, default max discount in basis points)
DEFAULT_ROLES: dict[str, tuple[str, list[str], int]] = {
    "owner": ("المالك", list(PERMISSIONS), 10000),
    "manager": ("مدير", _EMPLOYEE + [
        "items.write", "items.add_duplicate", "items.price", "items.hidden", "suppliers.write", "suppliers.pay", "suppliers.pay_advance", "purchases.approve", "inventory.adjust",
        "inventory.expired_bulk_zero",
        "sales.totals", "customers.manage", "customers.credit_only", "cash.see_expected", "cash.manage", "notifications.read",
        "audit.read", "safety.override", "expenses.approve", "balances.correct", "users.permissions",
        "sales.refund_other_method", "sales.below_cost", "sales.credit",
        "sales.delivery_to_credit", "shortages.convert"], 0),
    "pharmacist": ("صيدلي", _EMPLOYEE + [
        "items.write", "purchases.approve", "customers.manage", "safety.override", "shortages.convert"], 0),
    "assistant": ("مساعد", list(_EMPLOYEE), 0),
}
ROLE_ORDER = ["owner", "manager", "pharmacist", "assistant"]
APPROVER_ROLES = ("owner", "manager")
PIN_LOGIN_ROLES = ("assistant", "pharmacist")
PIN_SESSION_PERMISSIONS = frozenset({
    "items.read", "inventory.read", "safety.read", "sales.read", "sales.create", "sales.return", "cash.close",
    "sales.credit",      # kept only when the person has it (role or per-person grant): Codex P2 on #525
    "sales.pick_lot",    # the same: given to a person, it is used at the counter, where he signs in with his PIN
    "shortages.book",    # the notebook is the staff's own: a PIN login keeps it (converting an item does not)
    "staff.messages",    # a task must reach the assistant however he signs in
})
PASSWORD_SESSION_PERMISSIONS = frozenset({"settings.manage", "users.manage", "users.permissions", "payroll.manage"})
# What the approval box asks for when a money action is the owner's own to decide (an amount over the manager's limit,
# money from outside the accounts, an opening balance). It is no permission of the table above: his PIN lends this one
# decision, never his rights.
OWNER_DECISION = "owner"
# bump when DEFAULT_ROLES changes: system roles of existing pharmacies are re-synced once
ROLES_VERSION = "2026-12-23-line-price"


def password_only(perm: str) -> Forbidden:
    """The refusal of a right no PIN opens. It carries no challenge, so the screen shows the sentence and no box."""
    from .messages import msg
    return Forbidden(msg("auth.password_only", label=PERMISSIONS[perm]), code="password_sign_in_required",
                     details={"permission": perm, "label": PERMISSIONS[perm]})


@dataclass(frozen=True)
class Context:
    """Who is acting, for which organization and branch. Every service call
    takes one; queries are always filtered by ctx.org_id."""
    user_id: str
    org_id: str
    branch_id: str | None
    permissions: frozenset[str] = field(default_factory=frozenset)
    ip: str | None = None
    role_code: str | None = None
    max_discount_bp: int = 0
    approver_id: str | None = None
    approver_permissions: frozenset[str] = field(default_factory=frozenset)
    approver_discount_bp: int = 0
    auth_method: str = "password"
    register_id: int | None = 1                 # internal calls use the main register unless scoped explicitly
    register_device_hash: str | None = field(default=None, repr=False)
    register_legacy_local: bool = False
    # rights the person has but a PIN sign-in does not carry (accounts.resolve_session); empty for a password session
    pin_cut: frozenset[str] = field(default_factory=frozenset)
    # the open invoice the approval box told of, and its version then (`still_as_shown`)
    approved_on: tuple[str, int] | None = None

    @property
    def is_owner(self) -> bool:
        return self.role_code == "owner"

    def can(self, perm: str) -> bool:
        """What the person himself may see/do. Visibility never comes from an approver."""
        return perm in self.permissions

    def allowed(self, perm: str) -> bool:
        return perm in self.permissions or perm in self.approver_permissions

    def still_as_shown(self, invoice: str, version: int) -> None:
        """Called under the write lock by whoever changes an open invoice: an approval is for the invoice as its box told of it.
        Changed since, by this screen or another, it is asked for again (OWASP Transaction Authorization 2.6 and 2.8)."""
        if self.approved_on is not None and self.approved_on[0] == invoice and self.approved_on[1] != version:
            from .messages import msg
            raise Forbidden(msg("approval.changed_since"), code="approval_mismatch")

    @property
    def discount_limit_bp(self) -> int:
        return max(self.max_discount_bp, self.approver_discount_bp)

    def require(self, perm: str) -> None:
        if perm not in PERMISSIONS:
            raise ValueError(f"unknown permission {perm}")
        if not self.allowed(perm):
            if perm in self.pin_cut:
                # his own right, cut only by the quick PIN sign-in: the answer is his password, not the owner. The
                # approval stays possible (the screen offers it second), so the refusal carries the same details.
                from .messages import msg
                raise Forbidden(msg("auth.pin_session_limited"), code="pin_session_limited",
                                details={"permission": perm, "label": PERMISSIONS[perm], "pin_session": True})
            if perm in PASSWORD_SESSION_PERMISSIONS:
                raise password_only(perm)
            raise Forbidden(f"ليس لديك صلاحية: {PERMISSIONS[perm]}", code="approval_required",
                            details={"permission": perm, "label": PERMISSIONS[perm]})

"""Job description of each of the four built-in roles (owner's request 2/12, idea 132).

One source for the users screen and for docs/ROLES.md. The description is words only: it gives no
permission. What each role may do is read from `permissions.DEFAULT_ROLES` every time, and `CLAIMS`
lists the permissions each description talks about so a test can refuse a description that promises
something the role does not have by default.
"""
from __future__ import annotations

from .permissions import DEFAULT_ROLES, GROUPS, PERMISSIONS, ROLE_ORDER

NOTE = ("دي الصلاحيات اللي كل نوع بيبدأ بيها. المالك يقدر يفتح أو يقفل أي صلاحية لأي موظف من صفحته، "
        "والمدير يقدر يعمل كده للصيدلي والمساعد في حدود صلاحياته هو.")

# code -> (job title in the owner's words, what this person does day to day)
DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "owner": ("صاحب الصيدلية",
              "عنده كل الصلاحيات دايمًا ومحدش يقدر يقفلها عليه. هو اللي بيضيف المستخدمين ويحدد نوع كل واحد، "
              "وبيفتح ويقفل الصلاحيات، وبيشوف التكلفة والربح، وبيظبط الإعدادات والنسخ الاحتياطي والتحديث."),
    "manager": ("مدير الصيدلية",
                "بيدير الشغل اليومي مكان المالك: بيبيع ويشتري ويعتمد فواتير الشراء، وبيدفع للموردين، "
                "وبيعمل تسويات المخزون، وبيعتمد المصروفات، وبيشوف إجمالي المبيعات والمتوقع في الخزينة وسجل العمليات. "
                "بيوافق برقمه السري على شاشة أي موظف، وبيفتح ويقفل صلاحيات الصيدلي والمساعد في حدود صلاحياته."),
    "pharmacist": ("صيدلي الشيفت (مدير الشيفت)",
                   "مسؤول عن الشيفت بتاعه: بيبيع ويعمل مرتجع للفواتير اللي باعها، وبيدخّل فواتير الشراء ويعتمدها، "
                   "وبيضيف ويعدّل الأصناف، وبيدير العملاء والآجل، وبيقفل الشيفت ويعدّ الخزينة. "
                   "ويقدر يعدّي تنبيه سلامة دوائية مرتفع الخطورة بسبب مكتوب."),
    "assistant": ("مساعد صيدلي",
                  "بيبيع ويعمل مرتجع للفواتير اللي باعها هو بس، وبيدخّل فواتير الشراء من غير ما يعتمدها، "
                  "وبيسجل الجرد، وبيسجل المصروف ويستنى الموافقة عليه، وبيقفل الشيفت بتاعه. "
                  "أي عملية غير كده محتاجة المالك أو المدير يكتب رقمه السري على نفس الشاشة."),
}

# the permissions each description mentions (checked against the real defaults by the tests)
CLAIMS: dict[str, list[str]] = {
    "owner": ["users.manage", "users.permissions", "costs.read", "settings.manage"],
    "manager": ["sales.create", "purchases.create", "purchases.approve", "suppliers.pay", "inventory.adjust",
                "expenses.approve", "sales.totals", "cash.see_expected", "audit.read", "users.permissions"],
    "pharmacist": ["sales.create", "sales.return", "purchases.create", "purchases.approve", "items.write",
                   "customers.manage", "cash.close", "safety.override"],
    "assistant": ["sales.create", "sales.return", "purchases.create", "inventory.count", "expenses.record",
                  "cash.close"],
}
# what the assistant's description says he does NOT do by default
ASSISTANT_NOT = ["purchases.approve"]


def guide() -> dict:
    """Each role: its name on screen, job title, description and default permissions by group."""
    roles = []
    for code in ROLE_ORDER:
        name, perms, _ = DEFAULT_ROLES[code]
        have = set(perms)
        title, text = DESCRIPTIONS[code]
        roles.append({
            "code": code, "name": name, "title": title, "description": text,
            "count": len(have), "total": len(PERMISSIONS),
            "groups": [{"title": g, "permissions": [{"code": p, "label": PERMISSIONS[p]} for p in ps if p in have]}
                       for g, ps in GROUPS if have.intersection(ps)],
        })
    return {"note": NOTE, "roles": roles}


def markdown() -> str:
    """docs/ROLES.md, written from the code (tests/test_role_guide.py compares the file with this)."""
    g = guide()
    out = ["# الوصف الوظيفي لكل نوع حساب وصلاحياته الافتراضية", "",
           "الملف ده بيتكتب من الكود (`app/core/role_guide.py` و`app/core/permissions.py`) بالأمر:",
           "", "    python -m app.core.role_guide > docs/ROLES.md", "",
           "اختبار `tests/test_role_guide.py` بيفشل لو الملف اختلف عن الكود. الجدول الكامل لكل صلاحية في `docs/PERMISSIONS.md`.",
           "", g["note"], ""]
    for r in g["roles"]:
        out += [f"## {r['name']} — {r['title']}", "", r["description"], "",
                f"الصلاحيات الافتراضية ({r['count']} من {r['total']}):", ""]
        for grp in r["groups"]:
            out.append(f"- **{grp['title']}:** " + "؛ ".join(f"{p['label']} (`{p['code']}`)" for p in grp["permissions"]))
        out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    import sys
    sys.stdout.buffer.write(markdown().encode("utf-8"))

"""Inventory counting (جرد).

* A session has a scope: full, by location(s), or a list of items.
* Counters record quantities by scanning/choosing an item (optionally a batch
  and a location). One live entry per item+batch+location: a second person
  counting the same thing gets 'already_counted' and must explicitly recount
  (the old entry is kept, superseded) — no silent double counting.
* Blind counting: counters don't see system quantities.
* Sales during the count are handled: each entry remembers the ledger
  position when it was counted; expected quantity now = counted + movements
  posted after that position.
* A manual adjustment or another count's adjustment after that position is a
  book correction, not a physical move: the line is marked
  'adjusted_since_count' and must be recounted before approval.
* Approval (inventory.adjust) posts 'adjustment' movements for the variances.
  Uncounted items are NOT zeroed unless the approver explicitly says so.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field as dc_field
from decimal import ROUND_HALF_UP, Decimal

from ..core import audit, notify
from ..core.expiry_rules import (EXPIRED_STOCK_REASON, LAST_DAY, TOO_FAR_MESSAGE, UNUSUAL_MESSAGE, expiry_reach, is_expired, last_day,
                                 month_stops_first)
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.messages import day_read, msg
from ..core.permissions import Context
from ..db import Database, new_id
from ..sales.service import cost_piasters, local_today
from . import layers, service as inventory


REPEAT_SECONDS = 2
COUNT_REASON_ABOVE = 10000       # base units: a counted quantity above this needs a written reason
COUNT_HARD_MAX = 100000          # base units: above this the entry is refused, with or without a reason
COUNT_BIG_DIFFERENCE = 10000     # base units: a counted figure this far from the system's needs a confirmation
# the pre-approval check's own gate for «فرق كبير»: the same rule the screen asks about before the one press that
# posts the adjustment (ADR-021) — one line worth 100.00 EGP, or a full pack / 20 base units of a line with no pack.
# The check only names the line; the question and the approval rules stay exactly where they are. These two
# numbers and COUNT_LARGE_LINE / COUNT_LARGE_UNITS in app/web/app.js are the same rule and MUST change together
# (ADR-021 is the record of the rule itself).
CHECK_LARGE_LINE_PIASTERS = 10000
CHECK_LARGE_UNITS = 20
# the pharmacy's own lots (a hospital-owned lot is not ours: #520/#547); with "LEFT JOIN batches b"
PHARMACY_OWNED = inventory.PHARMACY_OWNED


def _repeat_add(db, live, qty: int) -> bool:
    """Was the live entry itself an add of exactly `qty`, saved less than REPEAT_SECONDS ago?"""
    from ..core.accounts import parse_iso, utcnow
    try:
        age = (utcnow() - parse_iso(live["counted_at"])).total_seconds()
    except (TypeError, ValueError):
        return False
    if not 0 <= age < REPEAT_SECONDS:
        return False
    prev = db.one("SELECT qty FROM count_entries WHERE superseded_by=? AND org_id=?", (live["id"], live["org_id"]))
    return live["qty"] - (prev["qty"] if prev else 0) == qty


def adjust_avg_cost(db, org_id, branch_id, item_id):
    from . import adjust
    return adjust.avg_cost(db, org_id, branch_id, item_id)


def _now() -> str:
    from ..core.accounts import iso, utcnow
    return iso(utcnow())


def _too_big(qty: int) -> str:
    return f"الكمية {qty:,} أكتر من 100,000 وحدة ومش مقبولة في الجرد. راجع الرقم (ممكن يكون فيه صفر زيادة)"


# How each code the pre-approval check reports gets fixed, and where on the screen (الطلب: كل مشكلة بسطرها وفين
# تتحل). The code is the same one the approval refuses with, so one problem reads one word in both
# places. A code with no line here still shows the server's own message with a general «راجع السطر» fix.
CHECK_FIXES = {
    "surplus_requires_batch": ("أعد عدّ الصنف بالتشغيلة اللي على الرف بدل السطر اللي من غير تشغيلة",
                               "شاشة الجرد ← أعد عدّه"),
    "mixed_levels": ("اختار طريقة واحدة: بالتشغيلة أو من غيرها، مش الاتنين", "شاشة الجرد ← أعد عدّه"),
    "negative_after_sales": ("أعد عدّ السطر: اللي اتباع بعد العدّ أكبر من اللي عدّيته", "شاشة الجرد ← أعد عدّه"),
    "moved_between_counts": ("أعد عدّ السطر: اتباع أو اتحرك بين العدّتين", "شاشة الجرد ← أعد عدّه"),
    "adjusted_since_count": ("أعد عدّ السطر: رصيده اتعدّل بعد ما اتعدّ", "شاشة الجرد ← أعد عدّه"),
    "service_no_stock": ("أعد عدّ السطر بصفر: الخدمة مالهاش مخزون", "شاشة الجرد ← أعد عدّه"),
    "count_qty_over_ceiling": ("صحّح رقم المكان اللي فيه الزيادة", "شاشة الجرد ← أعد عدّه"),
    "count_reason_required": ("اكتب سبب الكمية الكبيرة", "شاشة الجرد ← أعد عدّه واكتب السبب"),
    "expired_count_reason_required": ("اكتب سبب تسجيل التشغيلة المنتهية", "شاشة الجرد ← أعد عدّ التشغيلة واكتب السبب"),
    "expired_choice_reason_required": ("اكتب سبب تسجيل الزيادة على التشغيلة المنتهية", "تقرير الجرد ← اختر التشغيلة للزيادة تاني واكتب السبب"),
    "shortage_reason_required": ("اختار سبب العجز للسطر", "تقرير الجرد ← عمود السبب"),
    "reason_not_allowed": ("اختار سبب يسمح بالحركة دي (زيادة أو عجز)", "تقرير الجرد ← عمود السبب"),
    "unknown_reason": ("اختار سبب من القايمة", "تقرير الجرد ← عمود السبب"),
    # the same refusal comes from two places and each is fixed in its own: zeroing what was not counted (the
    # uncounted list, where the zeroing reason is chosen and where those items are named) and a counted line's
    # own reason (that line in the report). «عمود السبب» only exists for counted lines, so it never sends the
    # person zeroing to a column their item is not in (batch 3, item 4).
    "expired_exceeds_expired_stock": ("اختار تشغيلة المنتهي، أو سجّل الباقي بسببه",
                                      "تقرير الجرد ← قايمة الأصناف اللي ماتجردتش"),
    "expired_exceeds_expired_stock_counted": ("اختار تشغيلة المنتهي، أو سجّل الباقي بسببه",
                                              "تقرير الجرد ← عمود السبب"),
    "insufficient_stock": ("الكمية أكبر من الرصيد المسجل: أعد العدّ", "شاشة الجرد ← أعد عدّه"),
    "shortage_exceeds_stock": ("الكمية أكبر من الرصيد المسجل: أعد العدّ", "شاشة الجرد ← أعد عدّه"),
    "session_closed": ("الجرد اتقفل أو اتلغى: افتح جرد جديد", "شاشة الجرد"),
    "zero_reason_required": ("اختار سبب تصفير الأصناف اللي ماتجردتش", "تقرير الجرد ← قايمة الأصناف اللي ماتجردتش"),
    "zero_reason_not_allowed": ("اختار سبب تصفير يسمح بالنقص", "تقرير الجرد ← قايمة الأصناف اللي ماتجردتش"),
    "zero_note_required": ("اكتب ملاحظة للتصفير (5 حروف على الأقل)", "تقرير الجرد ← نافذة التصفير"),
    "zero_flag_invalid": ("اختار «اتركها كما هي» أو سبب تصفير", "تقرير الجرد"),
    "uncounted_list_required": ("افتح تقرير الفروق تاني قبل التصفير", "تقرير الجرد"),
    "uncounted_changed": ("افتح تقرير الفروق تاني قبل التصفير: الرصيد اتغيّر", "تقرير الجرد"),
    "missing_location": ("اكتب مكان السطر، أو امسحه وعدّه في مكانه", "شاشة الجرد ← خانة المكان"),
    # Codex audit 10/12/2026 S3: a recount or a correction landed after the approver read the report, so the
    # approval would post figures nobody saw. The report is read again and the approval carries its own revision.
    "count_changed": ("اعرض تقرير الفروق تاني: الأرقام اتغيّرت بعد ما فتحته", "تقرير الجرد ← اعرض الفروق تاني"),
    "uncosted_line": ("سجّل تكلفة الوحدة للصنف", "فاتورة شراء للصنف ← تكلفة الوحدة"),
    "large_difference": ("راجع العدّ والفرق قبل ما تعتمد", "تقرير الجرد ← السطر"),
    "values_hidden": ("اطلب من المالك يفتح لك صلاحية عرض التكلفة", "المستخدمون ← الصلاحيات"),
}


@dataclass
class CheckIssue:
    """One line of the pre-approval check. level 'error' is a line today's approval refuses; 'warning' is a
    line it accepts that would still leave the money or the shelf unclear. The check only reports: it posts
    nothing and no approval rule reads it."""

    level: str
    code: str
    message: str
    item_id: str | None = None
    batch_key: str = ""
    label: str | None = None
    batch_no: str | None = None
    expiry_date: str | None = None
    places: list = dc_field(default_factory=list)
    difference: int | None = None
    fix: str = ""
    fix_where: str = ""

    def as_dict(self) -> dict:
        return dict(self.__dict__)


class Counting:
    def __init__(self, db: Database):
        self.db = db

    def create(self, ctx: Context, *, title: str, scope: str = "full",
               locations: list[str] | None = None, item_ids: list[str] | None = None,
               blind: bool = True) -> str:
        ctx.require("inventory.adjust")
        if scope not in ("full", "location", "items"):
            raise ValidationFailed("نطاق جرد غير صحيح")
        flt: dict = {}
        if scope == "location":
            if not locations:
                raise ValidationFailed("حدد المواقع")
            flt["locations"] = [l.strip() for l in locations if l.strip()]
        if scope == "items":
            if not item_ids:
                raise ValidationFailed("حدد الأصناف")
            for i in item_ids:
                if not self.db.one("SELECT 1 FROM items WHERE id=? AND org_id=?", (i, ctx.org_id)):
                    raise NotFound("صنف غير موجود في نطاق الجرد")
            flt["item_ids"] = list(dict.fromkeys(item_ids))
        if self.db.one("SELECT 1 FROM count_sessions WHERE org_id=? AND branch_id=? AND status='open'"
                       " AND scope='full'", (ctx.org_id, ctx.branch_id)) and scope == "full":
            raise Conflict("يوجد جرد شامل مفتوح بالفعل")
        sid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO count_sessions (id, org_id, branch_id, title, scope,"
                            " scope_filter, blind, created_by) VALUES (?,?,?,?,?,?,?,?)",
                            (sid, ctx.org_id, ctx.branch_id, title.strip() or "جرد", scope,
                             json.dumps(flt, ensure_ascii=False), int(blind), ctx.user_id))
            audit.record(self.db, ctx, "count.create", "count_session", sid,
                         after={"scope": scope, "filter": flt})
        return sid

    def daily_pick(self, ctx: Context, n: int = 10) -> list[dict]:
        """U3-5 «جرد يومي صغير»: about `n` items to count today without stopping sales, a mix of the most valuable
        on the shelf, the fastest sellers of the last 30 days, and items that had a count difference in the last
        90 days; anything counted in the last 14 days is skipped. Only items with stock."""
        ctx.require("inventory.count")
        from datetime import timedelta
        from ..core.accounts import iso, utcnow
        org, br = ctx.org_id, ctx.branch_id
        now = utcnow()
        d14, d30, d90 = (iso(now - timedelta(days=k)) for k in (14, 30, 90))
        recent = {r["item_id"] for r in self.db.all(
            "SELECT DISTINCT e.item_id FROM count_entries e JOIN count_sessions c ON c.id=e.session_id"
            " WHERE c.org_id=? AND c.branch_id=? AND c.status<>'cancelled' AND e.counted_at>=?", (org, br, d14))}
        base = ("SELECT i.id, coalesce(i.name_en, i.name_ar) label, i.location, sum(sb.qty) q, c.avg_cost FROM items i"
                " JOIN stock_balances sb ON sb.item_id=i.id AND sb.org_id=i.org_id AND sb.branch_id=?"
                " LEFT JOIN item_costs c ON c.item_id=i.id AND c.org_id=i.org_id AND c.branch_id=sb.branch_id"
                " WHERE i.org_id=? AND i.status='active' AND coalesce(i.is_service,0)=0"
                + ("" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0") +    # Codex P1 on #418: as search
                " GROUP BY i.id HAVING sum(sb.qty)>0")
        stock = {r["id"]: dict(r) for r in self.db.all(base, (br, org))}       # one query, Decimal in Python
        for i in recent:                       # skipped before the lists are cut (Codex P2 on #418)
            stock.pop(i, None)
        value = sorted(stock, key=lambda i: -(Decimal(stock[i]["avg_cost"] or "0") * stock[i]["q"]))
        fast = [r["item_id"] for r in self.db.all(
            "SELECT item_id, -sum(qty_delta) s FROM stock_movements WHERE org_id=? AND branch_id=? AND movement_type='sale'"
            " AND created_at>=? GROUP BY item_id ORDER BY s DESC LIMIT 2000", (org, br, d30))]
        diff = [r["item_id"] for r in self.db.all(       # found by what wrote them (+: not by the branch, which is the whole ledger)
            "SELECT item_id, sum(abs(qty_delta)) s FROM stock_movements WHERE +org_id=? AND +branch_id=?"
            " AND ref_type='count_session' AND created_at>=? GROUP BY item_id ORDER BY s DESC LIMIT 2000", (org, br, d90))]
        picked, why = [], {}
        lists = [("diff", diff), ("value", value), ("fast", fast)]
        while len(picked) < n and any(l for _, l in lists):
            for tag, l in lists:
                while l:
                    i = l.pop(0)
                    if i in stock and i not in recent and i not in why:
                        picked.append(i)
                        why[i] = tag
                        break
                if len(picked) >= n:
                    break
        label = {"diff": "كان فيه فرق في جرد قريب", "value": "قيمته عالية", "fast": "بيتباع كتير"}
        return [{"item_id": i, "label": stock[i]["label"], "location": stock[i]["location"], "why": label[why[i]]} for i in picked]

    def create_daily(self, ctx: Context, n: int = 10) -> str:
        """Opens today's mini-count of the picked items (blind); sales go on, the expected qty follows them."""
        from ..sales.service import local_today
        today = local_today()
        title = f"جرد يومي صغير {today:%d/%m/%Y}"
        if self.db.one("SELECT 1 FROM count_sessions WHERE org_id=? AND branch_id=? AND status='open' AND title IN (?,?)",
                       (ctx.org_id, ctx.branch_id, title, f"جرد يومي صغير {today.isoformat()}")):      # as it was before 12/2026
            raise Conflict("جرد النهارده الصغير مفتوح بالفعل: كمّله من القايمة", code="daily_open")
        picks = self.daily_pick(ctx, n)
        if not picks:
            raise ValidationFailed("مفيش أصناف تتجرد النهارده (كل اللي عليه رصيد اتجرد في آخر أسبوعين)")
        return self.create(ctx, title=title, scope="items",
                           item_ids=[p["item_id"] for p in picks], blind=True)

    def _session(self, ctx: Context, sid: str, *, open_only: bool = False) -> dict:
        s = self.db.one("SELECT * FROM count_sessions WHERE id=? AND org_id=?", (sid, ctx.org_id))
        if not s:
            raise NotFound("الجرد غير موجود")
        if open_only and s["status"] != "open":
            raise Conflict("الجرد مغلق", code="session_closed")
        d = dict(s)
        d["scope_filter"] = json.loads(d["scope_filter"])
        return d

    def _in_scope(self, s: dict, item: dict) -> bool:
        f = s["scope_filter"]
        if s["scope"] == "items":
            return item["id"] in f["item_ids"]
        if s["scope"] == "location":
            return (item.get("location") or "") in f["locations"]
        return True

    # the columns the counting screen reads an item with: the same fields the item search gives it, so a
    # person moved to an item by «التالي» gets the boxes and the unit names exactly as if he had searched it
    SCOPE_COLUMNS = ("i.id, coalesce(i.name_en, i.name_ar) name, i.name_en, i.name_ar, i.strength_norm,"
                     " i.dosage_form, i.pack_size, i.base_unit_name, i.pack_unit_name,"
                     " coalesce(i.is_service,0) is_service, coalesce(i.location,'') location")
    # the shelf's own order: the place, then the name — the way the cashier walks the count, and the order
    # «التالي» follows (one order for the list, the counter and the button, so they can never disagree)
    SCOPE_ORDER = " ORDER BY coalesce(i.location,''), coalesce(i.name_en, i.name_ar)"
    # one page of the list: enough rows to fill the screen, small enough to answer in milliseconds. A full count
    # of 30,000 items is 150 pages of 200, never one 9 MB answer that freezes the screen (review P2 on this patch)
    PAGE = 200
    PAGE_MAX = 500
    # an item of the scope with no live entry yet: the one «التالي» goes to
    SCOPE_NOT_COUNTED = (" AND NOT EXISTS (SELECT 1 FROM count_entries e WHERE e.org_id=i.org_id"
                        " AND e.session_id=? AND e.item_id=i.id AND e.superseded_by IS NULL)")

    def _scope_where(self, ctx: Context, s: dict) -> tuple[str, tuple]:
        """The condition that limits `items i` to this count's scope, org_id aside (the caller writes that):
        a place count takes the active items of those places, a full count every active item. An items-scope
        count has no condition here: its ids are asked for by name (see _scope_ids)."""
        hide = "" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0"     # Codex P1 on #418
        if s["scope"] == "location":
            places = [x.strip() for x in (s["scope_filter"].get("locations") or []) if x.strip()]
            if not places:
                return " AND 1=0", ()
            return (f" AND i.status='active' AND coalesce(i.location,'') IN ({','.join('?' * len(places))})"
                    f"{hide}", tuple(places))
        return f" AND i.status='active'{hide}", ()

    def _scope_ids(self, s: dict) -> list[str]:
        return list(dict.fromkeys(s["scope_filter"].get("item_ids") or []))

    def _hidden_rule(self, ctx: Context) -> str:
        return "" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0"     # Codex P1 on #418

    def _scope_rows(self, ctx: Context, s: dict, *, offset: int = 0, limit: int | None = None) -> list[dict]:
        """One page of the items this count covers, in SCOPE_ORDER (the whole scope when no limit is given).
        An items-scope count keeps the items it was made over whatever their status — the same set record()
        accepts; a place or full count takes the active items, as the variance report does."""
        if s["scope"] == "items":
            # the scope's ids as a JSON array read by json_each: one query, one ORDER BY, one page. Reading them
            # in IN(...) chunks and sorting 30,000 rows in Python for every page cost 1.3 s a page at 30,000
            # items (review P2 on this patch). The IN (SELECT ...) shape is the one the planner answers with the
            # items index; a JOIN json_each is O(scope²) — 52 s for one count at 30,000 — so never that.
            sql = (f"SELECT {self.SCOPE_COLUMNS} FROM items i WHERE i.org_id=?"
                   f" AND i.id IN (SELECT value FROM json_each(?)){self._hidden_rule(ctx)}{self.SCOPE_ORDER}")
            args: tuple = (ctx.org_id, json.dumps(self._scope_ids(s)))
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                args += (limit, offset)
            return [dict(r) for r in self.db.all(sql, args)]
        where, params = self._scope_where(ctx, s)
        sql = f"SELECT {self.SCOPE_COLUMNS} FROM items i WHERE i.org_id=?{where}{self.SCOPE_ORDER}"
        args: tuple = (ctx.org_id, *params)
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            args += (limit, offset)
        return [dict(r) for r in self.db.all(sql, args)]

    def _scope_counts(self, ctx: Context, s: dict, sid: str) -> tuple[int, int]:
        """(total, counted) over the whole scope, as counts and never as rows: the «جُرد X من Y» counter stays
        instant whatever the count's size (a full count of 30,000 items is one scan, not 30,000 rows)."""
        if s["scope"] == "items":
            ids, hide = json.dumps(self._scope_ids(s)), self._hidden_rule(ctx)
            total = self.db.one(f"SELECT count(*) n FROM items i WHERE i.org_id=?"
                                f" AND i.id IN (SELECT value FROM json_each(?)){hide}",
                                (ctx.org_id, ids))["n"]
            # the entries are the counted set (record() refuses an item outside the scope), and they are far
            # fewer than the scope, so asking them keeps the counter instant at 30,000 items; the item join is
            # the list's own condition, and DISTINCT because one item counted in two batches is still one item
            done = self.db.one(f"SELECT count(DISTINCT e.item_id) n FROM count_entries e JOIN items i"
                               f" ON i.id=e.item_id AND i.org_id=e.org_id"
                               f" WHERE e.org_id=? AND e.session_id=? AND e.superseded_by IS NULL"
                               f" AND e.item_id IN (SELECT value FROM json_each(?)){hide}",
                               (ctx.org_id, sid, ids))["n"]
            return int(total), int(done)
        where, params = self._scope_where(ctx, s)
        total = self.db.one(f"SELECT count(*) n FROM items i WHERE i.org_id=?{where}", (ctx.org_id, *params))["n"]
        done = self.db.one(f"SELECT count(*) n FROM items i WHERE i.org_id=?{where}{self.SCOPE_NOT_COUNTED}",
                           (ctx.org_id, *params, sid))["n"]
        return int(total), int(total) - int(done)

    def _counted_items(self, ctx: Context, sid: str) -> dict[str, int]:
        """The items with a live entry in this count, and the quantity each one holds (superseded entries are
        the history of a recount, not a second count)."""
        return {r["item_id"]: int(r["q"]) for r in self.db.all(
            "SELECT item_id, sum(qty) q FROM count_entries WHERE org_id=? AND session_id=?"
            " AND superseded_by IS NULL GROUP BY item_id", (ctx.org_id, sid))}

    def progress(self, ctx: Context, sid: str, *, offset: int = 0, limit: int = PAGE) -> dict:
        """One page of the count's own list, with the counter over the whole scope: how many items the count
        covers and how many of them were counted. The old answer had no list at all above 50 items; this one
        lists them all, a page at a time, and the counter is an aggregate, so opening the screen on 30,000
        items costs what 379 costs.

        It also carries the count's own status (review closed-report P2-3): the screen reads it here, with the
        first page it needs anyway, so a closed count draws no entry form instead of drawing one that refuses
        every save with «الجرد مغلق»."""
        ctx.require("inventory.count")
        limit = max(1, min(int(limit), self.PAGE_MAX))
        offset = max(0, int(offset))
        with self.db.read_snapshot():
            s = self._session(ctx, sid)
            counted = self._counted_items(ctx, sid)
            total, done = self._scope_counts(ctx, s, sid)
            rows = self._scope_rows(ctx, s, offset=offset, limit=limit)
        for r in rows:
            r["counted"] = r["id"] in counted
            r["counted_qty"] = counted.get(r["id"], 0)
        return {"items": rows, "total": total, "counted": done, "remaining": total - done,
                "offset": offset, "limit": limit, "has_more": offset + len(rows) < total,
                "status": s["status"]}

    def next_uncounted(self, ctx: Context, sid: str) -> dict:
        """The first item of the scope with no live entry yet, in the list's own order: «التالي الذي لم يُجرد
        بعد». Read with one LIMIT 1 per query, never the whole scope, so the button answers the same at 379
        items and at 30,000 — and it finds an item beyond the page the screen has loaded. item is None when the
        whole scope was counted."""
        ctx.require("inventory.count")
        with self.db.read_snapshot():
            s = self._session(ctx, sid)
            total, done = self._scope_counts(ctx, s, sid)
            if s["scope"] == "items":
                row = self.db.one(f"SELECT {self.SCOPE_COLUMNS} FROM items i"
                                  f" WHERE i.org_id=? AND i.id IN (SELECT value FROM json_each(?))"
                                  f"{self._hidden_rule(ctx)}{self.SCOPE_NOT_COUNTED}"
                                  f"{self.SCOPE_ORDER} LIMIT 1",
                                  (ctx.org_id, json.dumps(self._scope_ids(s)), sid))
                item = dict(row) if row else None
            else:
                where, params = self._scope_where(ctx, s)
                row = self.db.one(f"SELECT {self.SCOPE_COLUMNS} FROM items i WHERE i.org_id=?{where}"
                                  f"{self.SCOPE_NOT_COUNTED}{self.SCOPE_ORDER} LIMIT 1",
                                  (ctx.org_id, *params, sid))
                item = dict(row) if row else None
        if item is not None:
            item.update(counted=False, counted_qty=0)
        return {"item": item, "total": total, "counted": done, "remaining": total - done}

    def record(self, ctx: Context, sid: str, *, item_id: str, qty: int, batch_id: str | None = None,
               location: str = "", mode: str = "set", recount: bool = False,
               device: str | None = None, confirm_repeat: bool = False, reason: str | None = None,
               confirm_big_difference: bool = False, ask_before_replace: bool = False,
               new_batch: tuple[str | None, str | None, str | None] | None = None) -> dict:
        """ask_before_replace: the screen's own flag. The same person writing another number over his own entry of the
        same place is asked first (24/12/2026): three boxes found later replaced the nine he had counted, in silence.
        new_batch: (batch_no, iso expiry, precision) of a lot the shelf has but the books do not (an item found
        with no balance). The lot is made here, once the session and the item are checked, and counted like any
        other batch; it makes a batch with 0 stock, so only a person who can approve the surplus may do it."""
        ctx.require("inventory.count")
        if reason is not None and not isinstance(reason, str):
            raise ValidationFailed("اكتب السبب كنص")
        today = local_today()
        if new_batch:
            ctx.require("inventory.adjust")
            if batch_id:
                raise ValidationFailed("اختر تشغيلة موجودة أو اكتب تشغيلة جديدة، مش الاتنين")
            reach = expiry_reach(new_batch[1], today)
            if reach == "too_far":
                # review 14/12/2026 F5: an impossible date is refused here as on the purchase line
                raise ValidationFailed(TOO_FAR_MESSAGE, code="expiry_too_far")
            unusual_expiry = reach == "unusual"
            if unusual_expiry and len((reason or "").strip()) < 5:
                # Codex on #798: 5 to 10 years passed here with no question while the purchase line and the hand
                # adjustment ask for a reason. The code is the one the count screen already answers by asking for
                # the reason and sending the entry again.
                raise ValidationFailed(UNUSUAL_MESSAGE, code="count_reason_required",
                                       details={"expiry": new_batch[1], "why": "unusual_expiry"})
        if mode not in ("set", "add"):
            raise ValidationFailed("وضع غير صحيح")
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 0:        # true is not 1 unit
            raise ValidationFailed("الكمية يجب أن تكون عددًا صحيحًا موجبًا")
        if qty > COUNT_HARD_MAX:
            raise ValidationFailed(_too_big(qty), code="count_qty_over_ceiling")
        with self.db.transaction():
            s = self._session(ctx, sid, open_only=True)
            item = self.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
            if not item or (item["hidden"] and not ctx.can("items.hidden")):    # review M-040: as the count list
                raise NotFound("الصنف غير موجود")
            if not self._in_scope(s, dict(item)):
                raise ValidationFailed("الصنف خارج نطاق هذا الجرد", code="out_of_scope")
            if item["is_service"] and qty > 0:                # counted as 0 it gives up what an older release let in
                raise ValidationFailed(msg("inventory.service_no_stock").format(name=item["name_ar"] or item["name_en"]), code="service_no_stock")
            if new_batch:
                batch_id = inventory.get_or_create_batch(self.db, ctx, item_id, new_batch[0], new_batch[1], new_batch[2])
                mode = "set"
                if unusual_expiry:
                    # accepted with a written reason: recorded, and the owner and the managers are told
                    audit.record(self.db, ctx, "count.unusual_expiry", "batch", batch_id,
                                 after={"session_id": sid, "item_id": item_id, "expiry_date": new_batch[1],
                                        "reason": (reason or "").strip()})
                    notify.emit(self.db, ctx, "unusual_expiry_accepted", "warning",
                                f"جرد بتاريخ صلاحية بعيد: {item['name_en'] or item['name_ar']} — {new_batch[1]}",
                                (reason or "").strip(), "item", item_id)
            lot = self.db.one("SELECT expiry_date, expiry_precision, coalesce(owner,'pharmacy') owner FROM batches"
                              " WHERE id=? AND item_id=? AND org_id=?",
                              (batch_id, item_id, ctx.org_id)) if batch_id else None
            if batch_id and not lot:
                raise NotFound("التشغيلة غير موجودة لهذا الصنف")
            key = batch_id or ""
            loc = (location or "").strip()
            live = self.db.one("SELECT * FROM count_entries WHERE org_id=? AND session_id=? AND item_id=? AND"
                               " batch_key=? AND location=? AND superseded_by IS NULL",
                               (ctx.org_id, sid, item_id, key, loc))
            new_qty = qty
            if live:
                if mode == "add" and live["counted_by"] == ctx.user_id:
                    # a sale or receipt since the first scan: the running total mixes units counted before and
                    # after it (a sold unit came back on approval, #324 S14). Count this one again from zero.
                    if self._moved_between(ctx, s["branch_id"], item_id, key, live["ledger_seq"], None):
                        raise Conflict("الصنف ده اتباع أو اتحرك بعد ما بدأت تعدّه؛ عدّه من الأول (عدّ جديد مش إضافة)",
                                       code="moved_since_first_scan")
                    # QA-29: the same +N by the same person on the same line within REPEAT_SECONDS is a double
                    # click or a double scanner read until the person says it is real: +3 twice silently became 6
                    if not confirm_repeat and _repeat_add(self.db, live, qty):
                        raise Conflict(f"اتسجل +{qty} للصنف ده من ثانية. تضيف {qty} كمان (الإجمالي يبقى {live['qty'] + qty})؟",
                                       code="repeat_add", details={"qty": qty, "total": live["qty"],
                                                                   "would_be": live["qty"] + qty})
                    new_qty = live["qty"] + qty
                elif live["counted_by"] != ctx.user_id and not recount:
                    raise Conflict("هذا الصنف جُرد من قبل في المكان نفسه", code="already_counted",
                                   details={"qty": live["qty"], "counted_at": live["counted_at"]})
                elif ask_before_replace and not recount:          # the same number too: nine more are not the same nine
                    raise Conflict("هذا الصنف جُرد من قبل في المكان نفسه", code="counted_before",
                                   details={"qty": live["qty"], "counted_at": live["counted_at"]})
            if new_qty > COUNT_HARD_MAX:         # "add" on top of an earlier entry
                raise ValidationFailed(_too_big(new_qty), code="count_qty_over_ceiling")
            reason = (reason or "").strip()
            # M1 + review v12: the ceiling and the reason are the ITEM's, whatever the places and the batches it was
            # counted in: 60,000 in each of two batches is 120,000 of one item. A hospital-owned lot is not ours and
            # is never approved, so it keeps its own batch as the scope. The difference from the system is compared
            # per batch (or per item when counted without batches) across the places, never against one place.
            hospital_lot = lot is not None and lot["owner"] != "pharmacy"
            expired = new_qty > 0 and lot is not None and not hospital_lot and is_expired(last_day(lot, month_stops_first(self.db, ctx.org_id)), today)
            if expired and len(reason) < 5:
                raise ValidationFailed(EXPIRED_STOCK_REASON, code="count_reason_required",
                                       details={"expiry": lot["expiry_date"], "why": "expired_stock"})
            if hospital_lot:
                elsewhere_qty = self.db.one(
                    "SELECT coalesce(sum(qty),0) q FROM count_entries WHERE org_id=? AND session_id=? AND item_id=?"
                    " AND batch_key=? AND superseded_by IS NULL AND id<>?",
                    (ctx.org_id, sid, item_id, key, live["id"] if live else ""))["q"]
            else:
                elsewhere_qty = self.db.one(
                    "SELECT coalesce(sum(e.qty),0) q FROM count_entries e LEFT JOIN batches b"
                    " ON b.id=nullif(e.batch_key,'') AND b.org_id=e.org_id"
                    " WHERE e.org_id=? AND e.session_id=? AND e.item_id=? AND e.superseded_by IS NULL AND e.id<>?"
                    " AND coalesce(b.owner,'pharmacy')='pharmacy'",
                    (ctx.org_id, sid, item_id, live["id"] if live else ""))["q"]
            item_total = elsewhere_qty + new_qty
            place_total = self.db.one(
                "SELECT coalesce(sum(qty),0) q FROM count_entries WHERE org_id=? AND session_id=? AND item_id=?"
                " AND batch_key=? AND superseded_by IS NULL AND id<>?",
                (ctx.org_id, sid, item_id, key, live["id"] if live else ""))["q"] + new_qty
            where = loc or "بدون مكان"
            if item_total > COUNT_HARD_MAX:
                raise ValidationFailed(
                    f"إجمالي الصنف في الجرد {item_total:,} وحدة (المكان «{where}» لوحده {new_qty:,})،"
                    " وأكبر من 100,000 ومش مقبول. صحّح رقم المكان اللي فيه الزيادة",
                    code="count_qty_over_ceiling", details={"qty": item_total, "location": where})
            if item_total > COUNT_REASON_ABOVE and len(reason) < 5:
                if elsewhere_qty:
                    raise Conflict(
                        f"إجمالي الصنف في الجرد بقى {item_total:,} وحدة: «{where}» فيه {new_qty:,}،"
                        f" وفيه {elsewhere_qty:,} في مكان تاني. اكتب سبب الكمية دي، أو صحّح رقم المكان",
                        code="count_reason_required", details={"qty": item_total, "location": where,
                                                               "elsewhere_qty": elsewhere_qty})
                raise Conflict(f"الكمية {new_qty:,} وحدة كبيرة (أكتر من {COUNT_REASON_ABOVE:,}). اكتب سبب واضح للكمية دي",
                               code="count_reason_required", details={"qty": new_qty, "location": where})
            system = (inventory.batch_qty(self.db, ctx.org_id, s["branch_id"], item_id, batch_id) if batch_id
                      else inventory._item_qty(self.db, ctx.org_id, s["branch_id"], item_id))
            difference = abs(place_total - system)
            if difference > COUNT_BIG_DIFFERENCE and confirm_big_difference is not True:
                if s["blind"]:
                    # a blind count never learns the system figure, not even inside the question (review v2)
                    raise Conflict("الفرق كبير جدًا بين اللي عدّيته والرصيد المسجل. متأكد من الرقم؟",
                                   code="count_big_difference", details={"qty": place_total})
                raise Conflict(f"الفرق كبير جدًا: إجمالي الجرد {place_total:,} والنظام {system:,} (فرق {difference:,} وحدة)."
                               " متأكد من الرقم؟", code="count_big_difference",
                               details={"qty": place_total, "system_qty": system, "difference": difference})
            eid = new_id()
            seq = self.db.one("SELECT coalesce(max(rowid),0) s FROM stock_movements")["s"]
            if live:
                self.db.execute("UPDATE count_entries SET superseded_by=? WHERE id=? AND org_id=?",
                                (eid, live["id"], ctx.org_id))
            self.db.execute("INSERT INTO count_entries (id, session_id, org_id, item_id, batch_key,"
                            " location, qty, counted_by, device, counted_at, ledger_seq)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (eid, sid, ctx.org_id, item_id, key, loc, new_qty, ctx.user_id, device,
                             _now(), seq))
            if expired:
                audit.record(self.db, ctx, "count.expired_entry", "count_session", sid,
                             after={"entry_id": eid, "item_id": item_id, "batch_id": batch_id,
                                    "expiry_date": lot["expiry_date"], "reason": reason})
                notify.emit(self.db, ctx, "expired_stock_accepted", "warning",
                            f"جرد تشغيلة منتهية: {item['name_en'] or item['name_ar']} ({day_read(lot['expiry_date'])})",
                            reason, "batch", batch_id)
            if item_total > COUNT_REASON_ABOVE:      # the figure that needed the reason: the item's total
                audit.record(self.db, ctx, "count.large_entry", "count_session", sid,
                             after={"entry_id": eid, "item_id": item_id, "batch_id": batch_id, "qty": new_qty,
                                    "item_total": item_total, "system_qty": system, "reason": reason})
            if difference > COUNT_BIG_DIFFERENCE:
                audit.record(self.db, ctx, "count.large_difference", "count_session", sid,
                             after={"entry_id": eid, "item_id": item_id, "batch_id": batch_id, "qty": new_qty,
                                    "counted_total": place_total, "system_qty": system, "difference": difference,
                                    "reason": reason or None})
        out = {"entry_id": eid, "qty": new_qty}
        if new_batch:
            out["batch_id"] = batch_id
            out["no_cost"] = not adjust_avg_cost(self.db, ctx.org_id, s["branch_id"], item_id)
        if not s["blind"]:
            out["system_qty"] = inventory.stock_for_item(self.db, ctx, item_id)["total_qty"] \
                if ctx.can("inventory.read") else None
        return out

    def _moves_after(self, ctx: Context, branch_id: str, item_id: str, batch_key: str | None,
                     after_seq: int, pharmacy_only: bool = False) -> int:
        """Ledger position, not clock time: immune to timestamp precision/clock skew.
        pharmacy_only: leave out moves of hospital-owned lots (review b7)."""
        q = ("SELECT coalesce(sum(qty_delta),0) q FROM stock_movements WHERE org_id=? AND branch_id=?"
             " AND item_id=? AND rowid > ?")
        params: list = [ctx.org_id, branch_id, item_id, after_seq]
        if batch_key is not None:
            q += " AND coalesce(batch_id,'')=?"
            params.append(batch_key)
        if pharmacy_only:
            q += (" AND NOT EXISTS (SELECT 1 FROM batches b WHERE b.id=stock_movements.batch_id"
                  " AND coalesce(b.owner,'pharmacy')<>'pharmacy')")
        return int(self.db.one(q, tuple(params))["q"])

    def _moved_between(self, ctx: Context, branch_id: str, item_id: str, batch_key: str | None,
                       after_seq: int, upto_seq: int | None) -> bool:
        """Any stock movement of the item (batch) after one ledger position and up to another (None: now)."""
        q = ("SELECT 1 FROM stock_movements WHERE org_id=? AND branch_id=? AND item_id=? AND rowid > ?")
        params: list = [ctx.org_id, branch_id, item_id, after_seq]
        if upto_seq is not None:
            q += " AND rowid <= ?"
            params.append(upto_seq)
        if batch_key:
            q += " AND coalesce(batch_id,'')=?"
            params.append(batch_key)
        return self.db.one(q + " LIMIT 1", tuple(params)) is not None

    def _adjusted_after(self, ctx: Context, sid: str, branch_id: str, item_id: str,
                        batch_key: str | None, after_seq: int) -> bool:
        """A book correction posted after the entry was counted: a manual adjustment or another
        count's adjustment. It is not a physical move, so "counted + movements after" would apply
        the same difference a second time; the line must be counted again."""
        q = ("SELECT 1 FROM stock_movements WHERE org_id=? AND branch_id=? AND item_id=? AND rowid > ?"
             " AND (ref_type='manual_adjust' OR (ref_type='count_session' AND coalesce(ref_id,'')<>?))")
        params: list = [ctx.org_id, branch_id, item_id, after_seq, sid]
        if batch_key is not None:
            q += " AND coalesce(batch_id,'')=?"
            params.append(batch_key)
        return self.db.one(q + " LIMIT 1", tuple(params)) is not None

    @staticmethod
    def _problem(r: dict, code: str, message: str | None = None) -> None:
        """Set a line's problem code. A code that brings no message of its own drops the message of the code it
        replaced, so the screen never shows another problem's words under this code (M-046)."""
        r["problem"] = code
        if message is None:
            r.pop("problem_message", None)
        else:
            r["problem_message"] = message

    def _has_expired_or_recalled_lot(self, org_id: str, item_id: str) -> bool:
        """Does the item have a lot of ours that is past its date or withdrawn? An increase with no lot on such an
        item may not be posted on the shelf untracked, so the line has to name its lot first.
        The pharmacy's own lots only, as the hand adjustment already does (adjust.adjust, #461/#472): a hospital-owned
        lot is not sellable stock of ours and does not force a lot."""
        from ..sales.service import local_today
        return self.db.one(
            "SELECT 1 FROM batches b WHERE b.org_id=? AND b.item_id=?"
            f" AND ({LAST_DAY}<? OR EXISTS (SELECT 1 FROM recall_matches m"
            " WHERE m.org_id=b.org_id AND m.batch_id=b.id AND m.status IN ('confirmed','handled')))"
            + PHARMACY_OWNED + " LIMIT 1", (org_id, item_id, local_today().isoformat())) is not None

    def _lot_choices(self, org_id: str, branch_id: str, item_id: str) -> list[dict]:
        """The item's own lots the counter can book an increase on, the expired and the withdrawn ones marked, so
        the line can say which lot is which instead of asking for a batch number the person has to find."""
        from ..sales.service import local_today
        rows = self.db.all(
            "SELECT b.id, b.batch_no, b.expiry_date, b.expiry_precision, b.public_price,"
            " coalesce((SELECT sum(sb.qty) FROM stock_balances sb WHERE sb.org_id=b.org_id"
            "  AND sb.branch_id=? AND sb.item_id=b.item_id AND sb.batch_key=b.id),0) qty,"
            f" CASE WHEN b.expiry_date IS NOT NULL AND {LAST_DAY}<? THEN 1 ELSE 0 END expired,"
            " CASE WHEN EXISTS (SELECT 1 FROM recall_matches m WHERE m.org_id=b.org_id AND m.batch_id=b.id"
            "  AND m.status IN ('confirmed','handled')) THEN 1 ELSE 0 END recalled"
            " FROM batches b WHERE b.org_id=? AND b.item_id=?" + PHARMACY_OWNED +
            " ORDER BY b.expiry_date IS NULL, b.expiry_date, b.batch_no",
            (branch_id, local_today().isoformat(), org_id, item_id))
        choices = [{"id": r["id"], "batch_no": r["batch_no"], "expiry_date": r["expiry_date"],
                    "expiry_precision": r["expiry_precision"], "qty": r["qty"],
                    "public_price": r["public_price"],
                    "expired": bool(r["expired"]), "recalled": bool(r["recalled"])} for r in rows]
        # review 715 (P2): one batch number and one expiry can be two lots at two public prices (0045's price
        # variant), and two choices that read the same are a choice the counter cannot make. The flag says so, so
        # the screen prints the public price beside those two and only those, and the rest of the list reads as it did.
        same: dict[tuple, int] = {}
        for c in choices:
            key = (c["batch_no"], c["expiry_date"])
            same[key] = same.get(key, 0) + 1
        for c in choices:
            c["same_lot"] = same[(c["batch_no"], c["expiry_date"])] > 1
        return choices

    def _large_entry_reasons(self, org_id: str, sid: str) -> dict[str, str]:
        """The written reason of each counted entry above the threshold, as the recording step logged it. The entry
        row has no reason column (this patch adds no migration), so its audit row is the record."""
        out: dict[str, str] = {}
        for row in self.db.all("SELECT after_json FROM audit_log WHERE org_id=? AND action='count.large_entry'"
                               " AND entity_id=?", (org_id, sid)):
            try:
                after = json.loads(row["after_json"] or "{}")
            except ValueError:
                continue
            if after.get("entry_id") and (after.get("reason") or "").strip():
                out[after["entry_id"]] = after["reason"]
        return out

    def _expired_reason_dates(self, org_id: str, sid: str) -> tuple[dict, dict]:
        # Reasons are tied to the counted entry or latest choice and to its expiry date. They do not transfer
        # to a recount, another lot, or a date corrected after the reason was written.
        entries, choices = {}, {}
        for row in self.db.all("SELECT action, after_json FROM audit_log WHERE org_id=? AND entity_type='count_session'"
                               " AND entity_id=? AND action IN ('count.expired_entry','count.surplus_batch') ORDER BY rowid",
                               (org_id, sid)):
            try:
                entry = json.loads(row["after_json"] or "{}")
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            reason = entry.get("reason")
            written = isinstance(reason, str) and len(reason.strip()) >= 5
            if row["action"] == "count.expired_entry" and written:
                entries[entry.get("entry_id")] = entry.get("expiry_date")
            elif row["action"] == "count.surplus_batch":
                choices[entry.get("item_id")] = (entry.get("batch_id"), entry.get("expiry_date")) if written else None
        return entries, choices

    def variances(self, ctx: Context, sid: str) -> dict:
        ctx.require("inventory.adjust")
        with self.db.read_snapshot():
            return self._variances(ctx, sid)

    def assign_surplus_batch(self, ctx: Context, sid: str, *, item_id: str, batch_id: str,
                             reason: str | None = None) -> dict:
        """Request (أ) (owner 08/12/2026): the lot an item-level line's increase is booked on, picked by the counter
        on the count screen. The line stays the count of the shelf; only the surplus goes to this lot when the count
        is approved, so the item's total matches what was counted and the lot is the one really on the shelf.

        A lot of the pharmacy only (a hospital-owned lot is not ours to add stock to), and only for an item that was
        counted without a lot in this session: there is no surplus line to book otherwise."""
        ctx.require("inventory.adjust")
        if reason is not None and not isinstance(reason, str):
            raise ValidationFailed("اكتب السبب كنص")
        batch_id = (batch_id or "").strip()
        if not batch_id:
            raise ValidationFailed("اختر التشغيلة التي عليها الزيادة أولاً", code="batch_required")
        with self.db.transaction():
            self._session(ctx, sid, open_only=True)
            lot = self.db.one("SELECT id, batch_no, expiry_date, expiry_precision, coalesce(owner,'pharmacy') owner"
                              " FROM batches WHERE id=? AND org_id=? AND item_id=?",
                              (batch_id, ctx.org_id, item_id))
            if not lot:
                raise NotFound("التشغيلة دي مش بتاعة الصنف ده")
            if lot["owner"] != "pharmacy":
                raise Conflict("التشغيلة دي ملك المستشفى، والزيادة تتسجل على تشغيلة من بضاعة الصيدلية",
                               code="hospital_batch")
            if not self.db.one("SELECT 1 FROM count_entries WHERE org_id=? AND session_id=? AND item_id=?"
                               " AND batch_key='' AND superseded_by IS NULL", (ctx.org_id, sid, item_id)):
                raise ValidationFailed("الصنف ده متسجلش في الجرد من غير تشغيلة، فمفيش زيادة تتسجل على تشغيلة."
                                       " سجّله من شاشة العدّ الأول", code="no_item_level_line")
            expired = is_expired(last_day(lot, month_stops_first(self.db, ctx.org_id)), local_today())
            reason = (reason or "").strip()[:200] if expired else None
            if expired and len(reason) < 5:
                raise ValidationFailed(EXPIRED_STOCK_REASON, code="count_reason_required",
                                       details={"expiry": lot["expiry_date"], "why": "expired_stock"})
            # review 715 (P1): the read and the change carry the pharmacy's org like every other statement over the
            # program's data (AGENTS.md): a row of another pharmacy is neither read as this line's choice nor
            # changed in its place.
            row = self.db.one("SELECT id FROM count_line_batches WHERE org_id=? AND session_id=? AND item_id=?",
                              (ctx.org_id, sid, item_id))
            if row:                                     # a second choice replaces the first
                self.db.execute("UPDATE count_line_batches SET batch_key=?, chosen_by=?, chosen_at=?"
                                " WHERE id=? AND org_id=?",
                                (batch_id, ctx.user_id, _now(), row["id"], ctx.org_id))
            else:
                self.db.execute("INSERT INTO count_line_batches (id, org_id, session_id, item_id, batch_key,"
                                " chosen_by, chosen_at) VALUES (?,?,?,?,?,?,?)",
                                (new_id(), ctx.org_id, sid, item_id, batch_id, ctx.user_id, _now()))
            audit.record(self.db, ctx, "count.surplus_batch", "count_session", sid,
                         after={"item_id": item_id, "batch_id": batch_id, "batch_no": lot["batch_no"],
                                "expiry_date": lot["expiry_date"], **({"reason": reason} if expired else {})})
            if expired:
                notify.emit(self.db, ctx, "expired_stock_accepted", "warning",
                            f"زيادة جرد على تشغيلة منتهية: {lot['batch_no'] or 'بدون رقم'} ({day_read(lot['expiry_date'])})",
                            reason, "batch", batch_id)
        return {"item_id": item_id, "batch_id": batch_id, "batch_no": lot["batch_no"],
                "expiry_date": lot["expiry_date"], "expiry_precision": lot["expiry_precision"]}

    def _own_worth(self, ctx: Context, branch_id: str, item_id: str, batch_id: str | None, diff: int, average: Decimal,
                   on_a_lot: bool) -> Decimal | None:
        """What a difference is worth once each box has its own cost, as `_post_adjust` would post it; None when it cannot be."""
        from . import adjust
        try:
            parts = [(batch_id, diff)] if diff > 0 or on_a_lot else [(b, -n) for b, n in adjust.plan_take(
                self.db, ctx, item_id, -diff, batch_id=None, reason="lost", branch_id=branch_id, pharmacy_only=True)]
        except Conflict:                       # more than the shelf holds: the line says so itself, and is not posted
            return None
        return layers.would_be(self.db, ctx.org_id, branch_id, item_id, parts, average)

    def _variances(self, ctx: Context, sid: str) -> dict:
        from ..sales.service import local_today

        s = self._session(ctx, sid)
        from ..purchasing import entry_settings
        require_expiry = entry_settings.require_expiry(self.db, ctx.org_id)
        entries = [dict(e) for e in self.db.all(
            "SELECT * FROM count_entries WHERE org_id=? AND session_id=? AND superseded_by IS NULL",
            (ctx.org_id, sid))]
        # request (أ): the lot the counter picked for an item-level increase, one row per session and item
        assigned: dict[str, dict] = {}
        for a in self.db.all("SELECT item_id, batch_key FROM count_line_batches WHERE org_id=? AND session_id=?",
                             (ctx.org_id, sid)):
            # read again here, with the same ownership rule as the choice: a lot that stopped being the pharmacy's
            # between the choice and the approval must not take an increase, so the line asks for a lot again
            lot = self.db.one("SELECT id, batch_no, expiry_date, expiry_precision FROM batches b"
                              " WHERE b.id=? AND b.org_id=?" + PHARMACY_OWNED, (a["batch_key"], ctx.org_id))
            if lot:                     # the lot a line is booked on, as the screen prints it beside the line
                assigned[a["item_id"]] = {"id": lot["id"], "batch_no": lot["batch_no"],
                                           "expiry_date": lot["expiry_date"],
                                           "expiry_precision": lot["expiry_precision"]}
        rows: dict[tuple, dict] = {}
        for e in entries:
            k = (e["item_id"], e["batch_key"])
            r = rows.setdefault(k, {"item_id": e["item_id"], "batch_key": e["batch_key"],
                                    "counted": 0, "seq": e["ledger_seq"], "last_seq": e["ledger_seq"],
                                    "level": "batch" if e["batch_key"] else "item"})
            r["counted"] += e["qty"]
            r.setdefault("_entries", []).append(e["id"])
            r.setdefault("_places", []).append((e["location"] or "", e["qty"]))   # "" is the line with no place
            r["seq"] = min(r["seq"], e["ledger_seq"])
            r["last_seq"] = max(r["last_seq"], e["ledger_seq"])
        # an item counted both by batch and at item level is ambiguous
        # M-011: a hospital-owned lot is not ours to count or write off; its line is reported and skipped
        hospital = {k for k in rows if k[1] and (self.db.one(
            "SELECT coalesce(owner,'pharmacy') o FROM batches WHERE id=? AND org_id=?",
            (k[1], ctx.org_id)) or {"o": "pharmacy"})["o"] != "pharmacy"}
        large_reasons = self._large_entry_reasons(ctx.org_id, sid)
        today, stops_first = local_today(), month_stops_first(self.db, ctx.org_id)
        open_session = s["status"] == "open"
        expired_entries, expired_choices = self._expired_reason_dates(ctx.org_id, sid) if open_session else ({}, {})
        # review v12: the ceiling and the reason are the item's, across its batches and places (hospital lots apart)
        item_counted: dict[str, int] = {}
        item_entries: dict[str, list] = {}
        item_places: dict[str, list] = {}
        for k, r in rows.items():
            if k not in hospital:
                item_counted[k[0]] = item_counted.get(k[0], 0) + r["counted"]
                item_entries.setdefault(k[0], []).extend(r["_entries"])
                item_places.setdefault(k[0], []).extend(r["_places"])
        per_lot = layers.on(self.db, ctx.org_id)
        items_level = {k[0] for k in rows if k[1] == ""}
        items_batch = {k[0] for k in rows if k[1] != "" and k not in hospital}
        out = []
        for (item_id, bk), r in rows.items():
            if item_id in items_level and item_id in items_batch:
                r["problem"] = "mixed_levels"
            if bk:
                system = inventory.batch_qty(self.db, ctx.org_id, s["branch_id"], item_id, bk)
                after = self._moves_after(ctx, s["branch_id"], item_id, bk, r["seq"])
            else:
                # review b7: an item-level count is the pharmacy's shelf; a hospital-owned lot is not ours to
                # count or write off, so the system figure and the moves after it leave those lots out
                system = self.db.one("SELECT coalesce(sum(sb.qty),0) q FROM stock_balances sb LEFT JOIN batches b"
                                     " ON b.id=nullif(sb.batch_key,'') WHERE sb.org_id=? AND sb.branch_id=?"
                                     " AND sb.item_id=?" + PHARMACY_OWNED,
                                     (ctx.org_id, s["branch_id"], item_id))["q"]
                after = self._moves_after(ctx, s["branch_id"], item_id, None, r["seq"], pharmacy_only=True)
            expected_now = r["counted"] + after
            r.update(system_qty=system, moves_after_count=after, counted_now=expected_now,
                     difference=expected_now - system)
            c = self.db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?",
                            (ctx.org_id, s["branch_id"], item_id))
            costed = bool(c) and not inventory.no_cost(c["avg_cost"])
            worth = Decimal(c["avg_cost"]) * r["difference"] if costed else None
            if costed and per_lot and r["difference"]:       # the very boxes the approval takes or adds (ADR-032)
                own = self._own_worth(ctx, s["branch_id"], item_id, bk or (assigned.get(item_id) or {}).get("id"),
                                      r["difference"], Decimal(c["avg_cost"]), bool(bk))
                if own is not None:
                    worth, costed = own, bool(own)           # boxes at 0.00 have none, whatever the item's mean is
            r["value"] = str(worth.quantize(Decimal("0.01"), ROUND_HALF_UP)) \
                if costed and ctx.can("costs.read") else None
            # the same figure in integer piasters, through the sale's own cost rule and nothing of its own: the
            # screen weighs the whole adjustment without a float (ADR-003), and a line whose cost is not recorded is
            # marked so the screen says the money leaves it out. No rounding lives here (Codex P1 on this patch):
            # cost_piasters is the one half-up rule for a cost, the way discount_of is for a discount.
            r["value_piasters"] = (cost_piasters(worth * 100)
                                   if costed and ctx.can("costs.read") else None)
            r["cost_known"] = costed
            # U3-5: the order of the report is by value (cost of the difference), high -> low, whoever reads it;
            # the figure itself is shown only with costs.read
            # items with a cost rank by money; an item without one comes after them, by units (review P2)
            r["_order"] = (1, abs(worth)) if costed else (0, Decimal(abs(r["difference"])))
            if bk:          # the lot a line is about (a lot found on the shelf shows as «جديدة»: the books had none)
                b = self.db.one("SELECT batch_no, expiry_date, expiry_precision FROM batches WHERE id=? AND org_id=?",
                                (bk, ctx.org_id))
                if b:
                    r.update(batch_no=b["batch_no"], expiry_date=b["expiry_date"], expiry_precision=b["expiry_precision"],
                             is_new=system == 0)
            item_row = self.db.one("SELECT coalesce(name_en,name_ar) n, pack_size, base_unit_name, pack_unit_name,"
                                   " coalesce(is_service,0) is_service, coalesce(hidden,0) hidden, is_drug FROM items"
                                   " WHERE id=? AND org_id=?", (item_id, ctx.org_id))
            # a hidden item counted by the owner keeps its line (the figures are the count's), its name masked for
            # who may not see hidden items (review M-040 on #779)
            r["label"] = "صنف مخفي" if item_row["hidden"] and not ctx.can("items.hidden") else item_row["n"]
            # the screen reads the difference in the item's own boxes and units, as the sale screen does: «28 علبة + 4»
            # beside the bare base-unit figure, never the number alone. The stored model stays base units (no migration).
            r.update(pack_size=item_row["pack_size"] or 1, base_unit_name=item_row["base_unit_name"],
                     pack_unit_name=item_row["pack_unit_name"], is_service=bool(item_row["is_service"]))
            held = not bk and r["difference"] > 0 and self._has_expired_or_recalled_lot(ctx.org_id, item_id)
            # review 14/12/2026 F6, behind the pharmacy's switch (off by default): the surplus of a drug counted
            # with no lot would enter as stock with no expiry date. It is booked on a lot, like the case above.
            drug_gate = (r["difference"] > 0 and item_row["is_drug"] != 0 and not item_row["is_service"]
                         and require_expiry)
            undated = not bk and not held and drug_gate
            no_date = (f"«{r['label']}»: التشغيلة اللي عليها الزيادة من غير تاريخ صلاحية. صحّح تاريخها من بطاقة"
                       " الصنف («تصحيح الصلاحية») أو اختر أو عدّ تشغيلة لها تاريخ، وبعدها اعتمد الجرد")
            if bk and drug_gate and not r.get("expiry_date"):
                # Codex on #798: the switch looked for a missing lot, not a missing date. A drug counted on a lot
                # that has a number and no date entered as stock with no expiry all the same.
                self._problem(r, "surplus_requires_batch", no_date)
            if held or undated:
                # request (أ) (owner 08/12/2026): the increase is booked on a lot the counter picks on this screen.
                # The old message («ألغِ الجرد … أعد العدّ بالتشغيلة») named a path the count screen did not have:
                # it sent no batch, so the whole count could never be approved.
                # owner 09/12/2026 (batch 3, item 1): the list goes with the line every time, not only until the
                # first choice, and the chosen lot is marked inside it. The report reads itself again after every
                # choice and the screen is reloaded, and a line that came back without its list drew the badge
                # alone: the lot could not be read or changed after a reload.
                chosen = assigned.get(item_id)
                r["batch_choices"] = self._lot_choices(ctx.org_id, s["branch_id"], item_id)
                if chosen:
                    r["surplus_batch"] = chosen
                    r["batch_no"], r["expiry_date"], r["expiry_precision"] = (
                        chosen["batch_no"], chosen["expiry_date"], chosen["expiry_precision"])
                    for c in r["batch_choices"]:
                        c["chosen"] = c["id"] == chosen["id"]
                    if drug_gate and not chosen["expiry_date"]:      # Codex on #798: the chosen lot has no date
                        self._problem(r, "surplus_requires_batch", no_date)
                elif undated:
                    self._problem(r, "surplus_requires_batch",
                                  f"«{r['label']}»: زيادة رصيد دواء لازم تتسجل على تشغيلة لها تاريخ صلاحية."
                                  " في سطر الصنف تحت «الزيادة على تشغيلة» اختر التشغيلة، أو أعد عدّ الصنف"
                                  " بتشغيلة جديدة بتاريخها، وبعدها اعتمد الجرد")
                else:
                    self._problem(r, "surplus_requires_batch",
                                  f"«{r['label']}»: فيه تشغيلة منتهية أو مسحوبة، والزيادة لازم تتسجل على تشغيلة."
                                  " في سطر الصنف تحت «الزيادة على تشغيلة» اختر التشغيلة التي الزيادة عليها،"
                                  " وبعدها اعتمد الجرد")
            if expected_now < 0:
                self._problem(r, "negative_after_sales")
            if item_row["is_service"] and r["difference"] > 0:            # counted before services were refused above
                self._problem(r, "service_no_stock", f"«{r['label']}»: خدمة وليس لها مخزون. أعد عدّها بصفر قبل الاعتماد")
            if r["last_seq"] > r["seq"] and self._moved_between(ctx, s["branch_id"], item_id, bk or None,
                                                                 r["seq"], r["last_seq"]):
                # counted in two places with a sale or receipt in between: which place it touched is unknown,
                # so "counted + moves after the first count" may deduct it twice (#324 S13)
                self._problem(r, "moved_between_counts",
                              f"«{r['label']}»: اتباع أو اتحرك بين عدّه في مكانين؛ أعد عدّه قبل الاعتماد")
            if self._adjusted_after(ctx, sid, s["branch_id"], item_id, bk or None, r["seq"]):
                self._problem(r, "adjusted_since_count",
                              f"«{r['label']}»: تم تعديل رصيده (تسوية يدوية أو جرد آخر) بعد عدّه"
                              " في هذا الجرد؛ أعد عدّه قبل الاعتماد")
            # review v2: approval re-checks the ceilings the recording step applies, so a count stored before
            # this patch (or by an older client) cannot be approved unchecked
            own = (item_id, bk) not in hospital
            total = item_counted[item_id] if own else r["counted"]
            shown = (item_places[item_id] if own else r.get("_places")) or []
            places = "، ".join(f"«{p or 'بدون مكان'}» {q:,}" for p, q in shown)
            where = f" ({places})" if len(shown) > 1 else ""
            if total > COUNT_HARD_MAX:
                self._problem(r, "count_qty_over_ceiling",
                              f"«{r['label']}»: الإجمالي المجرود {total:,} وحدة{where} أكبر من 100,000"
                              " ومش مقبول. صحّح رقم المكان اللي فيه الزيادة قبل الاعتماد")
            elif total > COUNT_REASON_ABOVE and not any(
                    large_reasons.get(x) for x in (item_entries[item_id] if own else r.get("_entries")) or []):
                self._problem(r, "count_reason_required",
                              f"«{r['label']}»: الإجمالي المجرود {total:,} وحدة{where} كبير ومفيش سبب"
                              " مكتوب له. اعد عدّ المكان اللي فيه الرقم الغلط واكتب السبب قبل الاعتماد")
            # the places a line was counted in, kept for the pre-approval check (owner 08/12/2026, request ج-2):
            # «""» is the line counted with no place, and it is what the check has to see
            expiry = r.get("expiry_date")
            if open_session and not r.get("problem") and own and r["difference"] > 0 and is_expired(last_day(r, stops_first) if expiry else None, today):
                # A lot can expire (or its date can be corrected) after the shelf count or lot choice.
                if bk and any(expired_entries.get(eid) != expiry for eid, (_, qty) in
                              zip(r["_entries"], r["_places"]) if qty > 0):
                    self._problem(r, "expired_count_reason_required",
                                  f"«{r['label']}»: التشغيلة منتهية. أعد عدّها واكتب سبب تسجيلها قبل الاعتماد")
                elif not bk and expired_choices.get(item_id) != (r["surplus_batch"]["id"], expiry):
                    self._problem(r, "expired_choice_reason_required",
                                  f"«{r['label']}»: التشغيلة المختارة منتهية. اخترها تاني واكتب سبب تسجيل الزيادة عليها")
            r["places"] = [{"location": p, "qty": q} for p, q in (r.get("_places") or [])]
            r.pop("_entries", None)
            r.pop("_places", None)
            r.pop("last_seq")
            if (item_id, bk) in hospital:       # M-011: shown as counted, but approval leaves it alone
                r.pop("problem", None)
                r.pop("problem_message", None)
                r["skipped"] = "hospital_batch"
                r["skipped_message"] = f"«{r['label']}»: تشغيلة ملك المستشفى؛ اتسابت كما هي ولم تدخل في الاعتماد"
            out.append(r)
        # A line the approval skips (a hospital-owned lot, M-011) is not a count of our own shelf: an item whose
        # only entry is that line was never counted for us, so it stays on the «not counted» list and
        # «صفّر اللي ماتجردش» really zeroes it (Codex audit 10/12/2026 S5: the pharmacy's units stayed on the shelf).
        counted_items = {r["item_id"] for r in out if not r.get("skipped")}
        uncounted, reviewed_stock = [], []
        # Use each item's last branch movement as well as its quantity. A transfer between lots can
        # change which units would be zeroed even when the total is unchanged.
        # review b7: "zero what was not counted" zeroes the pharmacy's own stock only, never a hospital-owned lot
        for it in self.db.all("SELECT i.id, i.name_en, i.name_ar, i.location, sum(sb.qty) q,"
                              " (SELECT max(m.rowid) FROM stock_movements m WHERE m.org_id=i.org_id"
                              " AND m.branch_id=sb.branch_id AND m.item_id=i.id) last_movement"
                              " FROM items i JOIN stock_balances sb"
                              " ON sb.item_id=i.id AND sb.org_id=i.org_id AND sb.branch_id=?"
                              " LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
                              " WHERE i.org_id=? AND i.status='active'" + PHARMACY_OWNED +
                              " GROUP BY i.id HAVING sum(sb.qty) <> 0"
                              " ORDER BY i.id", (s["branch_id"], ctx.org_id)):
            if it["id"] in counted_items or not self._in_scope(s, dict(it)):
                continue
            uncounted.append({"item_id": it["id"], "label": it["name_en"] or it["name_ar"], "system_qty": it["q"]})
            reviewed_stock.append((it["id"], it["q"], it["last_movement"]))
        confirmation = hashlib.sha256(json.dumps([sid, reviewed_stock]).encode("ascii")).hexdigest()
        # The counted lines as the approver reads them (Codex audit 10/12/2026 S3): the approval carries this
        # revision back, so a recount or a correction recorded between the report and the press is refused
        # instead of posted unseen. It covers what was counted and the difference he read: the same number counted
        # again after goods came is another difference (2 missing became 12, 26/12/2026). A sale after the report
        # moves neither — it is handled by the ledger position, not by a new count.
        lines_revision = hashlib.sha256(json.dumps(
            [sid, [[r["item_id"], r["batch_key"] or "", int(r["counted"]), r["difference"]] for r in out
                   if not r.get("skipped")]]).encode("ascii")).hexdigest()
        out.sort(key=lambda r: (*r["_order"], abs(r["difference"])), reverse=True)
        for r in out:
            r.pop("_order", None)
        # what the whole adjustment is worth, in piasters, over exactly the lines approval posts (M-011 v3): the
        # screen shows it before the one press that writes the stock off. It is a sum of the lines' own figures,
        # never a new valuation, and it is null for a reader without costs.read (their permission, unchanged).
        posted = [r for r in out if not r.get("skipped") and r["difference"]]
        visible = ctx.can("costs.read")
        shortage_value = sum(abs(r["value_piasters"]) for r in posted
                             if r["difference"] < 0 and r.get("value_piasters") is not None) if visible else None
        excess_value = sum(abs(r["value_piasters"]) for r in posted
                           if r["difference"] > 0 and r.get("value_piasters") is not None) if visible else None
        return {"session": s, "lines": out, "uncounted_with_stock": uncounted,
                "uncounted_confirmation": confirmation,
                "lines_confirmation": lines_revision,
                # M-011 v3: the totals count only what approval posts; a skipped hospital line is left out of both
                "summary": {"counted_lines": len(out),
                            "shortage_units": -sum(r["difference"] for r in out
                                                    if r["difference"] < 0 and not r.get("skipped")),
                            "excess_units": sum(r["difference"] for r in out
                                                if r["difference"] > 0 and not r.get("skipped")),
                            "uncounted_items": len(uncounted),
                            "shortage_value_piasters": shortage_value,
                            "excess_value_piasters": excess_value,
                            "adjustment_value_piasters": (excess_value - shortage_value) if visible else None,
                            "uncosted_lines": sum(1 for r in posted if not r.get("cost_known")),
                            "values_visible": visible}}

    def _refusals(self, ctx: Context, s: dict, v: dict, *, zero_uncounted: bool = False,
                  reason: str | None = None, reasons: dict | None = None, shortage_reason: str | None = None,
                  zero_reason: str | None = None, uncounted_item_ids: list[str] | None = None,
                  uncounted_confirmation: str | None = None, lines_confirmation: str | None = None) -> list[dict]:
        """Every refusal approve() would raise for this count, in the same order and with the same codes, as a
        list instead of an exception. The one place both the approval and the pre-approval check read, so the
        two can never disagree (independent review 08/12/2026: an «expired» reason on a shortage bigger than the
        expired stock was refused by the approval and not by the check). Reads only; it posts nothing."""
        from . import adjust
        out: list[dict] = []

        def add(kind: str, code: str, message: str, r: dict | None = None, group: str | None = None,
                tag: str | None = None) -> None:
            # code is what approve() raises, unchanged; tag is the check's own name for the same refusal, so the
            # screen can say where it is fixed without inventing a second error code
            item = {"kind": kind, "code": code, "message": message, "group": group, "tag": tag or code}
            if r is not None:
                item.update(item_id=r["item_id"], batch_key=r["batch_key"] or "", label=r.get("label"),
                            batch_no=r.get("batch_no"), expiry_date=r.get("expiry_date"),
                            places=[p["location"] for p in r.get("places") or []],
                            difference=r.get("difference"))
            out.append(item)

        # 1. what approve() checks before it touches anything
        if zero_uncounted is not True and zero_uncounted is not False:
            add("validation", "validation_failed", "قيمة تصفير الأصناف غير المجرودة غير صحيحة", tag="zero_flag_invalid")
        if zero_uncounted and len((reason or "").strip()) < 5:
            add("validation", "validation_failed", "تصفير الأصناف غير المجرودة يحتاج إلى سبب مكتوب", tag="zero_note_required")
        if zero_uncounted and not isinstance(uncounted_item_ids, list):
            add("validation", "uncounted_list_required", "قائمة الأصناف غير المجرودة المعروضة مطلوبة للتصفير")
        reasons = reasons if isinstance(reasons, dict) else {}
        for code in [shortage_reason, zero_reason, *reasons.values()]:
            if code is not None and code not in adjust.REASONS:
                add("validation", "validation_failed", "سبب غير معروف", tag="unknown_reason")
        zero_ok = False        # a zeroing reason approve() accepts: the one it would post the removal with
        if zero_uncounted:
            if zero_reason is None:
                add("validation", "zero_reason_required", "اختر سبب تصفير الأصناف اللي ماتجردتش")
            else:
                try:
                    adjust.check_reason(zero_reason, reason, False)
                    zero_ok = True
                except ValidationFailed as e:
                    add("validation", "validation_failed", e.message, tag="zero_reason_not_allowed")
        if s["status"] != "open":
            add("conflict", "session_closed", "الجرد مغلق")
        # 2. the counted lines: a problem first (the approval refuses them as one group), then the revision of
        # what was not counted, then each line's own reason and the stock its removal would take
        for r in v["lines"]:
            if r.get("problem"):
                add("conflict", r["problem"], r.get("problem_message") or "", r, "problems")
        if lines_confirmation is not None and lines_confirmation != v.get("lines_confirmation"):
            # Codex audit 10/12/2026 S3: the approver's report is the thing he agrees to. A recount or a
            # correction recorded after he read it would be posted here without him ever seeing the figure.
            add("conflict", "count_changed",
                "الأرقام اللي في تقرير الجرد اتغيّرت بعد ما فتحته (عدّ جديد أو تصحيح)؛ اعرض الفروق تاني قبل الاعتماد")
        if zero_uncounted and isinstance(uncounted_item_ids, list) and (
                uncounted_confirmation != v["uncounted_confirmation"]
                or {u["item_id"] for u in v["uncounted_with_stock"]} != {str(x) for x in uncounted_item_ids}):
            add("conflict", "uncounted_changed",
                "رصيد الأصناف اللي لم تُجرد اتغيّر أو التقرير قديم؛ اعرض الفروق تاني قبل التصفير")
        for r in v["lines"]:
            if r.get("skipped") or r.get("problem") or not r["difference"]:
                continue
            name = f"«{r.get('label') or r['item_id']}»"
            why = reasons.get(f"{r['item_id']}|{r['batch_key'] or ''}") or \
                ("found" if r["difference"] > 0 else shortage_reason)
            if why is None:
                add("validation", "shortage_reason_required", f"{name}: اختر سبب العجز", r)
                continue
            if why not in adjust.REASONS:      # an unknown code was already reported once, above
                continue
            try:
                adjust.check_reason(why, "تسوية جرد" if why == "other" else None, r["difference"] > 0)
            except ValidationFailed as e:
                add("validation", "validation_failed", e.message, r, tag="reason_not_allowed")
                continue
            if r["difference"] < 0:
                # the removal the approval posts: take() asks this same question, from the same function
                try:
                    adjust.plan_take(self.db, ctx, r["item_id"], -r["difference"],
                                     batch_id=r["batch_key"] or None, reason=why, branch_id=s["branch_id"],
                                     pharmacy_only=not r["batch_key"])
                except Conflict as e:
                    if e.code == "insufficient_stock":     # the same words and code _post_adjust refuses with
                        add("conflict", "shortage_exceeds_stock", "العجز أكبر من الرصيد المسجل", r)
                    else:
                        tag = None
                        if e.code == "expired_exceeds_expired_stock":   # a counted line: fixed on that line
                            tag = "expired_exceeds_expired_stock_counted"
                        add("conflict", e.code, f"{name}: {e.message}", r, tag=tag)
        # 3. zeroing what was not counted: the approval asks plan_take this same question when it posts that
        # removal, so a count the check calls approvable is a count the approval accepts. An «expired» reason on
        # more than the expired stock was refused by the approval (409) after the check had said nothing was wrong.
        if zero_uncounted and zero_ok and isinstance(uncounted_item_ids, list) and (
                uncounted_confirmation == v["uncounted_confirmation"]
                and {u["item_id"] for u in v["uncounted_with_stock"]} == {str(x) for x in uncounted_item_ids}):
            for u in v["uncounted_with_stock"]:
                qty = int(u["system_qty"])         # what the approval removes: the item's whole pharmacy stock
                if qty <= 0:                       # a negative balance is an increase, and an increase takes no lot
                    continue
                line = {"item_id": u["item_id"], "batch_key": "", "label": u["label"], "places": []}
                try:
                    adjust.plan_take(self.db, ctx, u["item_id"], qty, batch_id=None, reason=zero_reason,
                                     branch_id=s["branch_id"], pharmacy_only=True)
                except Conflict as e:
                    if e.code == "expired_exceeds_expired_stock":   # the same words _post_adjust refuses with
                        name = self.db.one("SELECT coalesce(name_en,name_ar) n FROM items WHERE id=? AND org_id=?",
                                           (u["item_id"], ctx.org_id))
                        add("conflict", e.code, f"«{name['n'] if name else u['item_id']}»: {e.message}", line)
                    else:                                          # the same code _post_adjust refuses with
                        add("conflict", "shortage_exceeds_stock", "العجز أكبر من الرصيد المسجل", line)
        return out

    def precheck(self, ctx: Context, sid: str, *, reasons: dict | None = None, shortage_reason: str | None = None,
                 zero_uncounted: bool = False, reason: str | None = None, zero_reason: str | None = None,
                 uncounted_item_ids: list[str] | None = None,
                 uncounted_confirmation: str | None = None,
                 lines_confirmation: str | None = None) -> dict:
        """What stops the approval, and what would leave its money or its shelf unclear, one line at a time,
        before the money step (owner 08/12/2026, request ج).

        Reads only: it posts nothing, decides nothing and changes no approval rule — approve() stays the only
        judge. Its 'blocking' list is built by the very function approve() refuses from, so a count the check
        calls approvable is a count the approval accepts (barring a race between the two). Everything else is a
        'warning' the approval accepts today and a person should still see before the one press. The arguments
        are what the approver has chosen on the screen so far."""
        ctx.require("inventory.adjust")
        s = self._session(ctx, sid)
        with self.db.read_snapshot():
            v = self._variances(ctx, sid)
        refusals = self._refusals(ctx, s, v, zero_uncounted=zero_uncounted, reason=reason, reasons=reasons,
                                  shortage_reason=shortage_reason, zero_reason=zero_reason,
                                  uncounted_item_ids=uncounted_item_ids,
                                  uncounted_confirmation=uncounted_confirmation,
                                  lines_confirmation=lines_confirmation)
        blocking: list[CheckIssue] = []
        for f in refusals:
            fix, where = CHECK_FIXES.get(f["tag"], ("راجع السطر قبل الاعتماد", "تقرير الجرد"))
            blocking.append(CheckIssue(level="error", code=f["code"], message=f["message"],
                                       item_id=f.get("item_id"), batch_key=f.get("batch_key", ""),
                                       label=f.get("label"), batch_no=f.get("batch_no"),
                                       expiry_date=f.get("expiry_date"), places=f.get("places") or [],
                                       difference=f.get("difference"), fix=fix, fix_where=where))
        lines = v["lines"]
        warnings: list[CheckIssue] = []

        def note(r: dict, code: str, message: str) -> None:
            fix, where = CHECK_FIXES.get(code, ("راجع السطر قبل الاعتماد", "تقرير الجرد"))
            warnings.append(CheckIssue(level="warning", code=code, message=message, item_id=r["item_id"],
                                       batch_key=r["batch_key"] or "", label=r.get("label"),
                                       batch_no=r.get("batch_no"), expiry_date=r.get("expiry_date"),
                                       places=[p["location"] for p in r.get("places") or []],
                                       difference=r.get("difference"), fix=fix, fix_where=where))

        # the places this item was counted in, the line with no place left out (request ج-2)
        placed: dict[str, set] = {}
        for r in lines:
            for p in r.get("places") or []:
                if p["location"]:
                    placed.setdefault(r["item_id"], set()).add(p["location"])
        for r in lines:
            if r.get("skipped"):
                continue
            name = f"«{r.get('label') or r['item_id']}»"
            if any(not p["location"] for p in r.get("places") or []) and placed.get(r["item_id"]):
                where = "، ".join(f"«{p}»" for p in sorted(placed[r["item_id"]]))
                note(r, "missing_location",
                     f"{name}: السطر ده مسجّل من غير مكان، ونفس الصنف متسجّل في {where}. حدّد مكان السطر قبل الاعتماد")
            if r["difference"] and not r.get("cost_known"):
                note(r, "uncosted_line",
                     f"{name}: مفيش تكلفة مسجّلة للصنف، فالفرق ({r['difference']:+,} وحدة) مش داخل في قيمة التسوية"
                     " — الفلوس هتطلع أقل من الحقيقة")
            if r["difference"]:
                pack = max(1, int(r.get("pack_size") or 1))
                money_big = (r.get("value_piasters") is not None
                             and abs(r["value_piasters"]) >= CHECK_LARGE_LINE_PIASTERS)
                units_big = abs(r["difference"]) >= (pack if pack > 1 else CHECK_LARGE_UNITS)
                if money_big or units_big:
                    # integer piasters to «جنيه.قرش» by // and %: no float on money (AGENTS.md, Codex P1 on 718)
                    big_p = abs(r["value_piasters"]) if r.get("value_piasters") is not None else None
                    worth = f"، قيمته {big_p // 100:,}.{big_p % 100:02d} ج" if big_p is not None else ""
                    note(r, "large_difference",
                         f"{name}: الفرق {r['difference']:+,} وحدة{worth} — كبير، راجع العدّ"
                         " (هيتأكد منه مرة كمان قبل الاعتماد)")
        if not ctx.can("costs.read"):
            warnings.append(CheckIssue(level="warning", code="values_hidden",
                                       message="قيمة التسويات مش ظاهرة لك: الاعتماد هيحصل من غير ما تشوف الفلوس",
                                       fix=CHECK_FIXES["values_hidden"][0],
                                       fix_where=CHECK_FIXES["values_hidden"][1]))
        return {"session": {"id": s["id"], "title": s["title"], "status": s["status"]},
                "can_approve": not blocking,
                "blocking": [i.as_dict() for i in blocking],
                "warnings": [i.as_dict() for i in warnings],
                "summary": {"blocking": len(blocking), "warnings": len(warnings), "lines": len(lines),
                            "uncounted_items": len(v["uncounted_with_stock"]),
                            "values_visible": ctx.can("costs.read")}}

    def approve(self, ctx: Context, sid: str, *, zero_uncounted: bool = False,
                reason: str | None = None, reasons: dict | None = None,
                shortage_reason: str | None = None, zero_reason: str | None = None,
                uncounted_item_ids: list[str] | None = None, uncounted_confirmation: str | None = None,
                lines_confirmation: str | None = None) -> dict:
        """reasons: {"item_id|batch_key": reason code} for single lines; others take
        shortage_reason (less than the system) or "found" (more than the system).
        zero_uncounted requires the list and stock revision from the approver's preview."""
        from . import adjust
        ctx.require("inventory.adjust")
        reasons = reasons or {}
        with self.db.transaction():
            s = self._session(ctx, sid, open_only=True)
            v = self.variances(ctx, sid)
            refusals = self._refusals(ctx, s, v, zero_uncounted=zero_uncounted, reason=reason, reasons=reasons,
                                      shortage_reason=shortage_reason, zero_reason=zero_reason,
                                      uncounted_item_ids=uncounted_item_ids,
                                      uncounted_confirmation=uncounted_confirmation,
                                      lines_confirmation=lines_confirmation)
            if refusals:
                first = refusals[0]
                if first["group"] == "problems":
                    # الطلب: فحص المشاكل قبل خطوة الفلوس. The refusal itself keeps its old words; the screen's
                    # check is what lists every line with its fix.
                    bad = [r for r in v["lines"] if r.get("problem")]
                    messages = [r["problem_message"] for r in bad if r.get("problem_message")]
                    msg = "توجد أصناف تحتاج إلى مراجعة قبل الاعتماد"
                    if messages:
                        msg = "لا يمكن اعتماد الجرد: " + messages[0]
                    raise Conflict(msg, code="count_problems", details={"lines": bad})
                error = Conflict if first["kind"] == "conflict" else ValidationFailed
                raise error(first["message"], code=first["code"])
            posted = 0
            loss_lines = loss_units = loss_value = 0
            loss_nocost = 0
            skipped_hospital = [{"item_id": r["item_id"], "batch_key": r["batch_key"], "label": r["label"],
                                 "message": r["skipped_message"]} for r in v["lines"] if r.get("skipped")]
            for r in v["lines"]:
                if r.get("skipped"):
                    continue
                diff = r["difference"]
                if diff == 0:
                    continue
                # the reason of every line was checked by _refusals, above: one place, one rule
                why = reasons.get(f"{r['item_id']}|{r['batch_key'] or ''}") or ("found" if diff > 0 else shortage_reason)
                # request (أ): an increase the counter booked on a lot posts on that lot, not on the bare shelf
                lot = (r.get("surplus_batch") or {}).get("id") if diff > 0 else None
                value = self._post_adjust(ctx, s, r["item_id"], r["batch_key"] or lot or None, diff, sid, why)
                posted += 1
                if diff < 0:
                    loss_lines, loss_units, loss_value = loss_lines + 1, loss_units - diff, loss_value + value
                    if not r["cost_known"]:
                        loss_nocost += 1
            if zero_uncounted:
                for u in v["uncounted_with_stock"]:
                    value = self._post_adjust(ctx, s, u["item_id"], None, -u["system_qty"], sid, zero_reason)
                    posted += 1
                    loss_lines, loss_units, loss_value = loss_lines + 1, loss_units + u["system_qty"], loss_value + value
                    if inventory.no_cost(adjust.avg_cost(self.db, ctx.org_id, s["branch_id"], u["item_id"])):
                        loss_nocost += 1
            # the reason is demanded for the ITEM's total across its batches and places (review v12), so the
            # notice speaks the same figure: 8,000 in two batches of one item is 16,000 and must not pass
            # unwatched, and one item crossing the line tells the owner and the managers once
            item_totals: dict[str, int] = {}
            item_labels: dict[str, str] = {}
            for r in v["lines"]:
                if r.get("skipped"):
                    continue
                item_totals[r["item_id"]] = item_totals.get(r["item_id"], 0) + r["counted"]
                item_labels.setdefault(r["item_id"], r["label"])
            large = sorted(({"label": item_labels[item_id], "counted": total}
                            for item_id, total in item_totals.items() if total > COUNT_REASON_ABOVE),
                           key=lambda x: -x["counted"])
            if large:
                # owner 14:01: a large quantity that passes with a written reason tells the owner and the managers,
                # the same way a short-expiry purchase acceptance does
                notify.emit(self.db, ctx, "count_large_accepted", "warning",
                            "جرد: كمية كبيرة اتقبلت بكتابة سبب",
                            "، ".join(f"{r['label']}: {r['counted']:,} وحدة" for r in large)[:500],
                            "count_session", sid)
            report = {"summary": v["summary"], "adjustment_lines": posted,
                      "zero_uncounted": zero_uncounted, "reason": reason, "shortage_reason": shortage_reason,
                      "zero_reason": zero_reason if zero_uncounted else None, "line_reasons": reasons or None,
                      # request (أ): which lot each booked increase went to, kept with the approved count
                      "surplus_lots": [{"item_id": r["item_id"], "label": r["label"],
                                        "batch_no": r["surplus_batch"]["batch_no"],
                                        "expiry_date": r["surplus_batch"]["expiry_date"]}
                                       for r in v["lines"]
                                       if r.get("surplus_batch") and r["difference"] > 0 and not r.get("skipped")] or None,
                      "skipped_hospital_lines": skipped_hospital}
            if skipped_hospital:
                report["skipped_hospital_message"] = "تم تخطي تشغيلات ملك المستشفى (لم يتغير رصيدها): " + \
                    "، ".join(x["label"] for x in skipped_hospital)
            # the approval writes stock off with nobody watching the shelf: the owner hears about it, as he
            # does for a hand adjustment (review full-2026-12-04, M-051)
            if loss_lines:
                # adjust.take returns the loss as a positive number of piasters, as a hand adjustment's notice
                # shows it: the count notice says the same figure the same way. A figure that leaves out lines
                # with no recorded cost must say «مش شامل», or it reads as the total; with no costed line at all
                # there is no figure to print, only that the cost is not recorded (M-051 review).
                costed = loss_lines - loss_nocost
                if costed:
                    # «للسطور اللي ليها تكلفة» only when some line really has no cost: with every line costed
                    # the clause is true but makes the owner wonder what was left out (M-051 review)
                    worth = f"{loss_value / 100:,.2f} ج بالتكلفة" + (" للسطور اللي ليها تكلفة" if loss_nocost else "")
                    if loss_nocost:
                        worth += f"، ومش شامل {loss_nocost} بدون تكلفة مسجلة"
                else:
                    worth = "بدون تكلفة مسجلة"
                how_many = {1: "سطر", 2: "سطرين"}.get(loss_lines, f"{loss_lines} سطر")
                notify.emit(self.db, ctx, "stock_loss", "warning",
                            f"تسوية جرد «{s['title']}»: شطب {how_many} — {loss_units} وحدة ({worth})",
                            "اعتُمد الجرد، واتسجلت الفروق كتسويات. راجع تقرير الخسائر للتفاصيل.",
                            "count_session", sid)
            self.db.execute("UPDATE count_sessions SET status='approved', approved_by=?, approved_at=?,"
                            " report=? WHERE id=?",
                            (ctx.user_id, _now(), json.dumps(report, ensure_ascii=False), sid))
            audit.record(self.db, ctx, "count.approve", "count_session", sid, after=report)
        return report

    def _post_adjust(self, ctx: Context, s: dict, item_id: str, batch_id: str | None, diff: int,
                     sid: str, why: str = "lost") -> int:
        """Posts one variance line and returns its value in piasters (0 for a surplus or an unknown cost)."""
        from . import adjust
        if diff > 0:
            inventory.post_movement(self.db, ctx, item_id=item_id, qty_delta=diff, batch_id=batch_id,
                                    movement_type="adjustment", ref_type="count_session", ref_id=sid,
                                    branch_id=s["branch_id"], note="تسوية جرد", reason=why,
                                    unit_cost=adjust.avg_cost(self.db, ctx.org_id, s["branch_id"], item_id))
            return 0
        try:   # shortage: from the counted batch, or the earliest expiry first
            return adjust.take(self.db, ctx, item_id, -diff, batch_id=batch_id, reason=why, note="تسوية جرد",
                        ref_type="count_session", ref_id=sid, branch_id=s["branch_id"],
                        pharmacy_only=batch_id is None)
        except Conflict as e:
            if e.code == "expired_exceeds_expired_stock":     # its own message: how much is really expired (Codex P1)
                name = self.db.one("SELECT coalesce(name_en,name_ar) n FROM items WHERE id=? AND org_id=?",
                                   (item_id, ctx.org_id))
                raise Conflict(f"«{name['n'] if name else item_id}»: {e.message}", code=e.code)
            raise Conflict("العجز أكبر من الرصيد المسجل", code="shortage_exceeds_stock")

    def cancel(self, ctx: Context, sid: str) -> None:
        ctx.require("inventory.adjust")
        with self.db.transaction():
            self._session(ctx, sid, open_only=True)
            self.db.execute("UPDATE count_sessions SET status='cancelled' WHERE id=?", (sid,))
            audit.record(self.db, ctx, "count.cancel", "count_session", sid)

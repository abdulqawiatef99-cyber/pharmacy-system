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
from decimal import ROUND_HALF_UP, Decimal

from ..core import audit, notify
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.permissions import Context
from ..db import Database, new_id
from . import service as inventory


REPEAT_SECONDS = 2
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


def _now() -> str:
    from ..core.accounts import iso, utcnow
    return iso(utcnow())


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
        diff = [r["item_id"] for r in self.db.all(
            "SELECT item_id, sum(abs(qty_delta)) s FROM stock_movements WHERE org_id=? AND branch_id=?"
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
        if self.db.one("SELECT 1 FROM count_sessions WHERE org_id=? AND branch_id=? AND status='open' AND title=?",
                       (ctx.org_id, ctx.branch_id, f"جرد يومي صغير {local_today().isoformat()}")):
            raise Conflict("جرد النهارده الصغير مفتوح بالفعل: كمّله من القايمة", code="daily_open")
        picks = self.daily_pick(ctx, n)
        if not picks:
            raise ValidationFailed("مفيش أصناف تتجرد النهارده (كل اللي عليه رصيد اتجرد في آخر أسبوعين)")
        return self.create(ctx, title=f"جرد يومي صغير {local_today().isoformat()}", scope="items",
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

    def record(self, ctx: Context, sid: str, *, item_id: str, qty: int, batch_id: str | None = None,
               location: str = "", mode: str = "set", recount: bool = False,
               device: str | None = None, confirm_repeat: bool = False) -> dict:
        ctx.require("inventory.count")
        if mode not in ("set", "add"):
            raise ValidationFailed("وضع غير صحيح")
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 0:        # true is not 1 unit
            raise ValidationFailed("الكمية يجب أن تكون عددًا صحيحًا موجبًا")
        with self.db.transaction():
            s = self._session(ctx, sid, open_only=True)
            item = self.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
            if not item:
                raise NotFound("الصنف غير موجود")
            if not self._in_scope(s, dict(item)):
                raise ValidationFailed("الصنف خارج نطاق هذا الجرد", code="out_of_scope")
            if batch_id and not self.db.one("SELECT 1 FROM batches WHERE id=? AND item_id=? AND org_id=?",
                                            (batch_id, item_id, ctx.org_id)):
                raise NotFound("التشغيلة غير موجودة لهذا الصنف")
            key = batch_id or ""
            loc = (location or "").strip()
            live = self.db.one("SELECT * FROM count_entries WHERE session_id=? AND item_id=? AND"
                               " batch_key=? AND location=? AND superseded_by IS NULL",
                               (sid, item_id, key, loc))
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
            eid = new_id()
            seq = self.db.one("SELECT coalesce(max(rowid),0) s FROM stock_movements")["s"]
            if live:
                self.db.execute("UPDATE count_entries SET superseded_by=? WHERE id=?", (eid, live["id"]))
            self.db.execute("INSERT INTO count_entries (id, session_id, org_id, item_id, batch_key,"
                            " location, qty, counted_by, device, counted_at, ledger_seq)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (eid, sid, ctx.org_id, item_id, key, loc, new_qty, ctx.user_id, device,
                             _now(), seq))
        out = {"entry_id": eid, "qty": new_qty}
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

    def variances(self, ctx: Context, sid: str) -> dict:
        ctx.require("inventory.adjust")
        with self.db.read_snapshot():
            return self._variances(ctx, sid)

    def _variances(self, ctx: Context, sid: str) -> dict:
        from ..sales.service import local_today

        s = self._session(ctx, sid)
        entries = [dict(e) for e in self.db.all(
            "SELECT * FROM count_entries WHERE session_id=? AND superseded_by IS NULL", (sid,))]
        rows: dict[tuple, dict] = {}
        for e in entries:
            k = (e["item_id"], e["batch_key"])
            r = rows.setdefault(k, {"item_id": e["item_id"], "batch_key": e["batch_key"],
                                    "counted": 0, "seq": e["ledger_seq"], "last_seq": e["ledger_seq"],
                                    "level": "batch" if e["batch_key"] else "item"})
            r["counted"] += e["qty"]
            r["seq"] = min(r["seq"], e["ledger_seq"])
            r["last_seq"] = max(r["last_seq"], e["ledger_seq"])
        # an item counted both by batch and at item level is ambiguous
        # M-011: a hospital-owned lot is not ours to count or write off; its line is reported and skipped
        hospital = {k for k in rows if k[1] and (self.db.one(
            "SELECT coalesce(owner,'pharmacy') o FROM batches WHERE id=? AND org_id=?",
            (k[1], ctx.org_id)) or {"o": "pharmacy"})["o"] != "pharmacy"}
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
            r["value"] = str((Decimal(c["avg_cost"]) * r["difference"]).quantize(Decimal("0.01"), ROUND_HALF_UP)) \
                if c and ctx.can("costs.read") else None
            # U3-5: the order of the report is by value (cost of the difference), high -> low, whoever reads it;
            # the figure itself is shown only with costs.read
            # items with a cost rank by money; an item without one comes after them, by units (review P2)
            r["_order"] = (1, abs(Decimal(c["avg_cost"]) * r["difference"])) if c and c["avg_cost"] and Decimal(c["avg_cost"]) \
                else (0, Decimal(abs(r["difference"])))
            r["label"] = self.db.one("SELECT coalesce(name_en,name_ar) n FROM items WHERE id=? AND org_id=?",
                                     (item_id, ctx.org_id))["n"]
            if not bk and r["difference"] > 0 and self.db.one(
                    "SELECT 1 FROM batches b WHERE b.org_id=? AND b.item_id=?"
                    " AND (b.expiry_date<? OR EXISTS (SELECT 1 FROM recall_matches m"
                    " WHERE m.org_id=b.org_id AND m.batch_id=b.id AND m.status IN ('confirmed','handled')))"
                    " LIMIT 1", (ctx.org_id, item_id, local_today().isoformat())):
                self._problem(r, "surplus_requires_batch",
                              f"«{r['label']}»: فيه تشغيلة منتهية أو مسحوبة؛"
                              " ألغِ الجرد ده وأعد العدّ بالتشغيلة الفعلية قبل الاعتماد")
            if expected_now < 0:
                self._problem(r, "negative_after_sales")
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
            r.pop("last_seq")
            if (item_id, bk) in hospital:       # M-011: shown as counted, but approval leaves it alone
                r.pop("problem", None)
                r.pop("problem_message", None)
                r["skipped"] = "hospital_batch"
                r["skipped_message"] = f"«{r['label']}»: تشغيلة ملك المستشفى؛ اتسابت كما هي ولم تدخل في الاعتماد"
            out.append(r)
        counted_items = {r["item_id"] for r in out}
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
        out.sort(key=lambda r: (*r["_order"], abs(r["difference"])), reverse=True)
        for r in out:
            r.pop("_order", None)
        return {"session": s, "lines": out, "uncounted_with_stock": uncounted,
                "uncounted_confirmation": confirmation,
                # M-011 v3: the totals count only what approval posts; a skipped hospital line is left out of both
                "summary": {"counted_lines": len(out),
                            "shortage_units": -sum(r["difference"] for r in out
                                                    if r["difference"] < 0 and not r.get("skipped")),
                            "excess_units": sum(r["difference"] for r in out
                                                if r["difference"] > 0 and not r.get("skipped")),
                            "uncounted_items": len(uncounted)}}

    def approve(self, ctx: Context, sid: str, *, zero_uncounted: bool = False,
                reason: str | None = None, reasons: dict | None = None,
                shortage_reason: str | None = None, zero_reason: str | None = None,
                uncounted_item_ids: list[str] | None = None, uncounted_confirmation: str | None = None) -> dict:
        """reasons: {"item_id|batch_key": reason code} for single lines; others take
        shortage_reason (less than the system) or "found" (more than the system).
        zero_uncounted requires the list and stock revision from the approver's preview."""
        from . import adjust
        ctx.require("inventory.adjust")
        if zero_uncounted is not True and zero_uncounted is not False:
            raise ValidationFailed("قيمة تصفير الأصناف غير المجرودة غير صحيحة")
        if zero_uncounted and len((reason or "").strip()) < 5:
            raise ValidationFailed("تصفير الأصناف غير المجرودة يحتاج إلى سبب مكتوب")
        if zero_uncounted and not isinstance(uncounted_item_ids, list):
            raise ValidationFailed("قائمة الأصناف غير المجرودة المعروضة مطلوبة للتصفير", code="uncounted_list_required")
        reasons = reasons or {}
        for code in [shortage_reason, zero_reason, *reasons.values()]:
            if code is not None and code not in adjust.REASONS:
                raise ValidationFailed("سبب غير معروف")
        # owner 28/11 (review b-stock 3): the shortage reason starts empty and is chosen; nothing is "lost" by
        # default. Zeroing what was not counted is a shortage too: its reason is checked like any other (b-stock 6)
        if zero_uncounted:
            if zero_reason is None:
                raise ValidationFailed("اختر سبب تصفير الأصناف اللي ماتجردتش", code="zero_reason_required")
            adjust.check_reason(zero_reason, reason, False)
        with self.db.transaction():
            s = self._session(ctx, sid, open_only=True)
            v = self.variances(ctx, sid)
            bad = [r for r in v["lines"] if r.get("problem")]
            if bad:
                messages = [r["problem_message"] for r in bad if r.get("problem_message")]
                msg = "توجد أصناف تحتاج إلى مراجعة قبل الاعتماد"
                if messages:
                    msg = "لا يمكن اعتماد الجرد: " + messages[0]
                raise Conflict(msg, code="count_problems",
                               details={"lines": bad})
            if zero_uncounted and (
                    uncounted_confirmation != v["uncounted_confirmation"]
                    or {u["item_id"] for u in v["uncounted_with_stock"]} != {str(x) for x in uncounted_item_ids}):
                raise Conflict("رصيد الأصناف اللي لم تُجرد اتغيّر أو التقرير قديم؛ اعرض الفروق تاني قبل التصفير",
                               code="uncounted_changed")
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
                why = reasons.get(f"{r['item_id']}|{r['batch_key'] or ''}") or ("found" if diff > 0 else shortage_reason)
                if why is None:
                    raise ValidationFailed(f"«{r.get('label') or r['item_id']}»: اختر سبب العجز",
                                           code="shortage_reason_required")
                adjust.check_reason(why, "تسوية جرد" if why == "other" else None, diff > 0)
                value = self._post_adjust(ctx, s, r["item_id"], r["batch_key"] or None, diff, sid, why)
                posted += 1
                if diff < 0:
                    loss_lines, loss_units, loss_value = loss_lines + 1, loss_units - diff, loss_value + value
                    if adjust.avg_cost(self.db, ctx.org_id, s["branch_id"], r["item_id"]) is None:
                        loss_nocost += 1
            if zero_uncounted:
                for u in v["uncounted_with_stock"]:
                    value = self._post_adjust(ctx, s, u["item_id"], None, -u["system_qty"], sid, zero_reason)
                    posted += 1
                    loss_lines, loss_units, loss_value = loss_lines + 1, loss_units + u["system_qty"], loss_value + value
                    if adjust.avg_cost(self.db, ctx.org_id, s["branch_id"], u["item_id"]) is None:
                        loss_nocost += 1
            report = {"summary": v["summary"], "adjustment_lines": posted,
                      "zero_uncounted": zero_uncounted, "reason": reason, "shortage_reason": shortage_reason,
                      "zero_reason": zero_reason if zero_uncounted else None, "line_reasons": reasons or None,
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

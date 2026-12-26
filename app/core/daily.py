"""Once-a-day checks that turn into notifications for the owner and managers:
expired stock still on the shelf, stock expiring within 30 days, and items selling much
faster than usual (may run short). Runs in the background while the program is open."""
from __future__ import annotations

import json
import logging
import threading
from datetime import date, timedelta

from ..db import Database
from . import notify
from .expiry_rules import LAST_DAY
from .messages import day_read
from .permissions import Context

log = logging.getLogger("pharm.daily")

# review b-stock 9: the expiry notices count only the pharmacy's own lots, not the hospital's
PHARMACY_OWNED = " AND coalesce(b.owner,'pharmacy')='pharmacy'"
SPIKES_APART = 3          # more items than this that sell faster than usual are one line of the bell


def _state(db: Database, org_id: str) -> dict:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='daily_state'", (org_id,))
    try:
        return json.loads(r["value"]) if r else {}
    except ValueError:
        return {}


def run(db: Database, today: date | None = None) -> int:
    from ..sales.service import local_day_bounds, local_today
    today = today or local_today()
    sent = 0
    from . import dbhealth, retention
    try:
        retention.clean(db)
    except Exception:
        log.exception("cleanup failed")
    try:                                  # once a day: WAL checkpoint, log trim, sizes (dbhealth.py)
        from pathlib import Path
        dbhealth.daily_maintenance(db, log_dir=Path(db.path).parent.parent / "logs")
    except Exception:
        log.exception("database maintenance failed")
    for o in db.all("SELECT id FROM organizations WHERE status='active'"):
        st = _state(db, o["id"])
        if st.get("last") == today.isoformat():
            continue
        ctx = Context(user_id="system", org_id=o["id"], branch_id=None)
        # The reads first, with no lock: in the database's WAL mode they never make a sale wait. Inside the write
        # transaction they held every sale behind them (206 ms on a synthetic 30,000-item, 2-year pharmacy,
        # tests/test_daily_never_blocks_a_sale.py). Only the notifications and the state are written under the lock.
        # a hospital-owned lot (E-Stock's store 2) is not the pharmacy's shelf: same owner test as the purchase
        # plan (review b-stock 4). A recalled lot still counts here: expired, it still has to come off the shelf.
        # One that was put apart for its supplier is off it already.
        from ..procurement import expired_returns as er
        expired = db.one("SELECT count(*) c FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key"
                         f" WHERE sb.org_id=? AND sb.qty>0 AND b.expiry_date IS NOT NULL AND {LAST_DAY}<?" + PHARMACY_OWNED + er.STILL_ON_THE_SHELF,
                         (o["id"], today.isoformat()))["c"]
        # batches entering the last 30 days: one notice for the ones that are new since last time
        soon = (today + timedelta(days=30)).isoformat()
        soon_ids = {r["batch_key"] for r in db.all(
            "SELECT DISTINCT sb.batch_key FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key WHERE sb.org_id=?"
            f" AND sb.qty>0 AND {LAST_DAY} BETWEEN ? AND ?" + PHARMACY_OWNED, (o["id"], today.isoformat(), soon))}
        asks, first = er.to_ask(db, o["id"], today) if expired and er.enabled(db, o["id"]) else (0, None)
        # selling much faster than usual: last 7 days vs the 8 weeks before
        lo7, _ = local_day_bounds(today - timedelta(days=7))
        lo63, _ = local_day_bounds(today - timedelta(days=63))
        spikes = db.all(
            "WITH s AS (SELECT l.item_id, sum(CASE WHEN x.completed_at>=? THEN l.qty_base ELSE 0 END) recent,"
            "  sum(CASE WHEN x.completed_at<? THEN l.qty_base ELSE 0 END) before FROM sale_lines l JOIN sales x ON x.id=l.sale_id"
            "  WHERE x.org_id=? AND x.status='completed' AND x.completed_at>=? GROUP BY l.item_id)"
            " SELECT s.*, i.name_en, i.name_ar, i.pack_size, coalesce((SELECT sum(qty) FROM stock_balances b WHERE b.item_id=s.item_id"
            "  AND b.org_id=?),0) stock FROM s JOIN items i ON i.id=s.item_id"
            " WHERE s.recent >= 5 AND s.recent >= 3 * (s.before / 8.0) AND s.before > 0 AND i.is_service=0",
            (lo7, lo7, o["id"], lo63, o["id"]))         # a service (delivery...) never runs short
        with db.transaction():
            st = _state(db, o["id"])                     # read again under the lock: the notices go out once
            if st.get("last") == today.isoformat():
                continue
            # expired stock still on the shelf: when the number changes, and again once a week while it stays
            last_exp = st.get("expired_at")
            if expired and (expired != st.get("expired_count") or not last_exp
                            or date.fromisoformat(last_exp) <= today - timedelta(days=7)):
                notify.emit(db, ctx, "expired_stock", "error", f"{expired} تشغيلة انتهت صلاحيتها وما زال لها رصيد",
                            f"{asks} منها لم تُطلب من المورد بعد، وآخر يوم لأقربها {day_read(first)}" if asks
                            else "البيع منها ممنوع تلقائيًا — ارفعها من الرف وسجّلها (مرتجع للمورد أو إعدام)", *(("screen", "expired-returns") if asks else ("report", "expiry")))
                st["expired_at"] = today.isoformat()
                sent += 1
            st["expired_count"] = expired
            new_soon = soon_ids - set(st.get("soon_ids", []))
            if new_soon:
                notify.emit(db, ctx, "expiry_soon", "warning", f"{len(new_soon)} تشغيلة جديدة تنتهي صلاحيتها خلال 30 يومًا",
                            f"كلها الآن {len(soon_ids)} تشغيلة — قدّم بيعها أو أرجعها للمورد قبل انتهائها", "report", "expiry")
                sent += 1
            st["soon_ids"] = sorted(soon_ids)
            st.pop("soon_count", None)
            notified = st.get("spikes", {})
            told = []
            for r in spikes:
                last = notified.get(r["item_id"])
                if last and date.fromisoformat(last) > today - timedelta(days=7):
                    continue
                weekly = r["before"] / 8.0
                days_left = r["stock"] / (r["recent"] / 7.0) if r["recent"] else None
                told.append((r["item_id"], r["name_en"] or r["name_ar"], f"آخر 7 أيام: {r['recent']} وحدة، والمعتاد نحو {weekly:.0f} في الأسبوع"
                             + (f" · الرصيد يكفي نحو {days_left:.0f} يوم" if days_left is not None else ""), days_left))
                notified[r["item_id"]] = today.isoformat()
            if len(told) > SPIKES_APART:
                # one line for all of them: forty stood over a drawer that was short and a discount (the owner's day, 23/12/2026).
                # The names are all in it, the one that runs out first on top; as many notices as they need, for each is told once a week
                told.sort(key=lambda t: (t[3] is None, t[3] if t[3] is not None else 0, t[1] or ""))
                pages = ["الأقرب للنفاد أولًا: "]
                for _i, name, _t, days in told:
                    one = f"{name}" + (f" ({days:.0f} يوم)" if days is not None else "")
                    if len(pages[-1]) + len(one) + 2 > notify.BODY:
                        pages.append("")
                    pages[-1] += ("، " if pages[-1] and not pages[-1].endswith(": ") else "") + one
                for n, page in reversed(list(enumerate(pages, 1))):                  # the first of them last, so that it stands on top
                    notify.emit(db, ctx, "sales_spike", "warning", f"{len(told)} صنف زاد بيعهم كثيرًا عن المعتاد" + (f" ({n} من {len(pages)})" if len(pages) > 1 else ""),
                                page, "report", "spikes")
                    sent += 1
            else:
                for item_id, name, text, _days in told:
                    notify.emit(db, ctx, "sales_spike", "warning", f"بيع {name} زاد كثيرًا عن المعتاد", text, "item", item_id)
                    sent += 1
            st["spikes"] = {k: v for k, v in notified.items() if date.fromisoformat(v) > today - timedelta(days=30)}
            from ..finance import schedules
            sent += schedules.remind(db, ctx, today, st)
            st["last"] = today.isoformat()
            db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'daily_state', ?) ON CONFLICT(org_id, key)"
                       " DO UPDATE SET value=excluded.value", (o["id"], json.dumps(st)))
    return sent


class DailyChecks:
    def __init__(self, db: Database):
        self.db, self.stop_event, self.thread = db, threading.Event(), None

    def _loop(self) -> None:
        self.stop_event.wait(60)
        while not self.stop_event.is_set():
            try:
                run(self.db)
            except Exception:
                log.exception("daily checks failed")
            self.stop_event.wait(1800)

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, name="daily-checks", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

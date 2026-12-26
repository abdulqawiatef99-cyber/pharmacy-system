"""Inventory: batches, the immutable stock ledger, balances and average cost.

All quantity changes go through post_movement(); nothing else writes
stock_balances or item_costs. Balances can always be re-derived from the
ledger and verify_balances() proves they match.
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id
from . import layers

COST_Q = Decimal("0.000001")
HALF_PIASTER = Decimal("0.005")          # EGP: less than this no screen can show

# A hospital-owned lot is not the pharmacy's (migration 0039): a figure or move for the pharmacy's own shelf
# leaves it out (review b7; independent review 03/12 item 4). SQL fragment; expects aliases sb + b as below.
PHARMACY_OWNED = " AND coalesce(b.owner,'pharmacy')='pharmacy'"


def _now() -> str:
    from ..core.accounts import iso, utcnow
    return iso(utcnow())


def no_cost(unit_cost: str | Decimal | None) -> bool:
    """No cost on record for these units: nothing stored, or the 0.00 that the move from the old program writes for stock it accepted
    without one (owner 05/12/2026). Whoever counts what has no cost asks this, so that every screen counts the same."""
    return unit_cost is None or Decimal(unit_cost) <= 0


def get_or_create_batch(db: Database, ctx: Context, item_id: str, batch_no: str | None,
                        expiry_date: str | None, expiry_precision: str | None = None, *,
                        owner: str = "pharmacy", public_price: int | None = None) -> str | None:
    """Returns a batch id, or None when neither batch number nor expiry is known
    (untracked stock).
    owner: whose lot this is. A pharmacy movement never lands in a hospital lot, which the sale screen never
    sells from, so a unit returned that way used to vanish with no error (review full-2026-12-04, M-045).
    public_price: the price printed on the batch, when the caller knows it. One lot can carry several price
    variants (0045); the variant with this price is the one meant, not variant 0."""
    if not db.one("SELECT 1 FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id)):
        raise NotFound(msg("inventory.item_not_found"))
    batch_no = (batch_no or "").strip().upper()
    if not batch_no and not expiry_date:
        return None
    if expiry_date:
        try:
            date.fromisoformat(expiry_date)
        except ValueError as e:
            raise ValidationFailed(msg("inventory.expiry_date_invalid")) from e
    owns = _owner_column(db)
    variants = _variant_column(db)         # 0045: absent on a database the upgrade has not reached yet
    rows = db.all("SELECT id, public_price FROM batches WHERE org_id=? AND item_id=? AND batch_no=?"
                  " AND expiry_date IS ?" + (" AND coalesce(owner,'pharmacy')=?" if owns else "")
                  + (" ORDER BY price_variant, rowid" if variants else " ORDER BY rowid"),
                  (ctx.org_id, item_id, batch_no, expiry_date, *((owner,) if owns else ())))
    if public_price is None:
        if rows:
            return rows[0]["id"]
    else:
        for r in rows:
            if r["public_price"] == public_price:     # the variant printed at this price
                return r["id"]
    # a new lot of this number and expiry: the next price variant, because (org, item, number, expiry,
    # variant) is unique (0045) and an existing lot of another owner already holds the lower variants
    variant = 0
    if variants:
        variant = db.one("SELECT coalesce(max(price_variant),-1)+1 v FROM batches WHERE org_id=? AND item_id=?"
                         " AND batch_no=? AND expiry_date IS ?",
                         (ctx.org_id, item_id, batch_no, expiry_date))["v"]
    bid = new_id()
    cols = ["id", "org_id", "item_id", "batch_no", "expiry_date", "expiry_precision", "public_price"]
    values = [bid, ctx.org_id, item_id, batch_no, expiry_date, expiry_precision if expiry_date else None, public_price]
    if variants:
        cols.append("price_variant")
        values.append(variant)
    if owns:
        cols.append("owner")
        values.append(owner)
    db.execute(f"INSERT INTO batches ({', '.join(cols)}) VALUES ({', '.join('?' * len(values))})", tuple(values))
    return bid


def _item_qty(db: Database, org_id: str, branch_id: str, item_id: str) -> int:
    """The pharmacy's own units of the item (the weight of its average cost): the Hikma hospital's lots (0039)
    are not the pharmacy's stock and never weigh on its cost (owner 04/12/2026)."""
    if not _owner_column(db):          # a database before 0039 (an upgrade in progress): all its lots are the pharmacy's
        r = db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE org_id=? AND branch_id=?"
                   " AND item_id=?", (org_id, branch_id, item_id))
        return int(r["q"])
    r = db.one("SELECT coalesce(sum(sb.qty),0) q FROM stock_balances sb LEFT JOIN batches b"
               " ON b.id=nullif(sb.batch_key,'') AND b.org_id=sb.org_id WHERE sb.org_id=? AND sb.branch_id=?"
               " AND sb.item_id=?" + PHARMACY_OWNED, (org_id, branch_id, item_id))
    return int(r["q"])


def _owner_column(db: Database) -> bool:
    """0039 applied? Asked of the schema each time: a database is migrated while the program runs."""
    return any(r["name"] == "owner" for r in db.all("PRAGMA table_info(batches)"))


def _ever_used_column(db: Database) -> bool:
    """0059's column. A database older than the candidate's migrations — the 0036 upgrade rehearsal imports a
    whole E-Stock move before the installer runs — has no `ever_used`, and the ledger write must not crash there;
    migration 0059's backfill marks those items once it is applied."""
    return any(r["name"] == "ever_used" for r in db.all("PRAGMA table_info(items)"))


def _variant_column(db: Database) -> bool:
    """0045 applied? Same reason as _owner_column, and one more: the E-Stock import runs on a database that is
    still at an older schema and only upgrades after it, so get_or_create_batch must work without the column
    (tests/test_upgrade_0036_to_candidate.py died here with «no such column: price_variant»)."""
    return any(r["name"] == "price_variant" for r in db.all("PRAGMA table_info(batches)"))


def _merges_table(db: Database) -> bool:
    """0091 applied? Same reason as _owner_column."""
    return db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_merges'") is not None


def _hospital_lot(db: Database, org_id: str, batch_id: str | None) -> bool:
    if not batch_id:
        return False
    r = db.one("SELECT * FROM batches WHERE id=? AND org_id=?", (batch_id, org_id))
    return bool(r and "owner" in r.keys() and r["owner"] == "hospital")


def batch_qty(db: Database, org_id: str, branch_id: str, item_id: str, batch_id: str | None) -> int:
    r = db.one("SELECT qty FROM stock_balances WHERE org_id=? AND branch_id=? AND item_id=?"
               " AND batch_key=?", (org_id, branch_id, item_id, batch_id or ""))
    return int(r["qty"]) if r else 0


def post_movement(db: Database, ctx: Context, *, item_id: str, qty_delta: int,
                  movement_type: str, batch_id: str | None = None,
                  unit_cost: Decimal | None = None, ref_type: str | None = None,
                  ref_id: str | None = None, ref_line_id: str | None = None,
                  note: str | None = None, allow_negative: bool = False,
                  branch_id: str | None = None, reason: str | None = None) -> str:
    """Must be called inside db.transaction() together with the business
    document that causes it."""
    branch_id = branch_id or ctx.branch_id
    if not branch_id:
        raise ValidationFailed(msg("sale.branch_required"))
    if not isinstance(qty_delta, int) or isinstance(qty_delta, bool) or qty_delta == 0:     # true is not 1 unit
        raise ValidationFailed(msg("inventory.qty_invalid"))
    item = db.one("SELECT coalesce(is_service,0) is_service, coalesce(name_ar, name_en) name FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    if not item:
        raise NotFound(msg("inventory.item_not_found"))
    # a service is sold without the shelf, so what came in would never leave. What a sale took from the shelf comes back to it, and taking units out stays open
    if item["is_service"] and qty_delta > 0 and movement_type != "sale_return":
        raise ValidationFailed(msg("inventory.service_no_stock").format(name=item["name"]), code="service_no_stock")
    if not db.one("SELECT 1 FROM branches WHERE id=? AND org_id=?", (branch_id, ctx.org_id)):
        raise NotFound(msg("inventory.branch_not_found"))
    if batch_id and not db.one("SELECT 1 FROM batches WHERE id=? AND org_id=? AND item_id=?",
                               (batch_id, ctx.org_id, item_id)):
        raise NotFound(msg("inventory.batch_item_mismatch"))
    if movement_type in ("sale_return", "purchase_reversal", "supplier_return"):
        from ..catalog.repack import guard_reversal          # U3-1: no old-size units back after a pack fix
        guard_reversal(db, ctx.org_id, item_id, movement_type, ref_type, ref_id, batch_id)
    current_batch = batch_qty(db, ctx.org_id, branch_id, item_id, batch_id)
    if qty_delta < 0 and current_batch + qty_delta < 0 and not allow_negative:
        raise Conflict(msg("inventory.stock_gone"), code="insufficient_stock",
                       details={"item_id": item_id, "available": current_batch,
                                "requested": -qty_delta})
    item_qty_before = _item_qty(db, ctx.org_id, branch_id, item_id)
    # the cost of the box that left (owner 23/12/2026, ADR-032): `kept` is None unless the owner opened the switch, and
    # then nothing below differs from the moving average; the hospital's lots have their own cost and stay out of it
    chosen = layers.setting(db, ctx.org_id)
    per_lot, kept = layers.state_of(chosen), None
    if per_lot != layers.OFF and not _hospital_lot(db, ctx.org_id, batch_id):
        if per_lot == layers.ON and not chosen.get("begun"):
            layers.begin(db, ctx.org_id, lambda branch, item, mean: _update_avg_cost(
                db, ctx.org_id, branch, item, 0, 0, mean, exact=True))
        kept = layers.prepare(db, ctx.org_id, branch_id, item_id, batch_id, qty=qty_delta, kind=movement_type,
                              ref_type=ref_type, ref_id=ref_id, line=ref_line_id, cost=unit_cost)
        if per_lot == layers.ON and movement_type in ("damage", "adjustment", "supplier_return") and ref_type != layers.PACK_FIX:
            unit_cost = kept.unit_cost()           # callers pass the average; what each layer gave is in cost_takes

    mid = new_id()
    cost_str = str(unit_cost.quantize(COST_Q, ROUND_HALF_UP)) if unit_cost is not None else None
    db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, batch_id, qty_delta,"
               " unit_cost, movement_type, ref_type, ref_id, ref_line_id, note, created_by, reason)"
               " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (mid, ctx.org_id, branch_id, item_id, batch_id, qty_delta, cost_str, movement_type,
                ref_type, ref_id, ref_line_id, note, ctx.user_id, reason))
    db.execute("INSERT INTO stock_balances (org_id, branch_id, item_id, batch_key, qty)"
               " VALUES (?,?,?,?,?) ON CONFLICT(org_id, branch_id, item_id, batch_key)"
               " DO UPDATE SET qty = qty + excluded.qty",
               (ctx.org_id, branch_id, item_id, batch_id or "", qty_delta))
    # 0059 (owner 06/12/2026): «الأكواد المستخدمة تظهر بلون أخضر». An item is used once it has a balance, a
    # sale or a purchase — and every one of those is a movement in this ledger, the only writer of both tables,
    # so the first movement marks it and nothing has to be read again on the search. One update by primary key,
    # and only while it is still 0.
    if _ever_used_column(db):
        db.execute("UPDATE items SET ever_used=1 WHERE id=? AND org_id=? AND ever_used=0", (item_id, ctx.org_id))

    if kept:
        kept.save(mid)
        if per_lot == layers.ON:                   # the shelf's cost is what its boxes cost, each its own
            mean = layers.mean(db, ctx.org_id, branch_id, item_id)
            if mean is not None:
                _update_avg_cost(db, ctx.org_id, branch_id, item_id, 0, 0, mean, exact=True)
            if mean is not None or movement_type != "purchase_reversal":
                return mid                         # a cancelled purchase and no cost left on the shelf: asked below, as with the average
    # Every addition of a known cost reweighs the shelf cost, and a customer return or a void is one of them
    # (owner 05/12/2026, 18:32: «المرتجع والإلغاء يعيدوا حساب تكلفة الرف بنفس طريقة المتوسط اللي بتتحسب بيها في
    # الشراء»). A unit that left the shelf at 10.00 comes back at 10.00, not at the average it never cost: four
    # back at 10.00 onto sixteen at 22.50 make 20.00, where leaving the average alone said 22.50 forever. The
    # caller passes unit_cost=None where the cost was never known (an E-Stock line, untracked stock), and then
    # there is nothing to reweigh with and the shelf cost stays as it was.
    if unit_cost is not None and movement_type in ("purchase", "opening", "purchase_reversal", "sale_return") \
            and not _hospital_lot(db, ctx.org_id, batch_id):     # the hospital's cost is its lot's own (0039)
        _update_avg_cost(db, ctx.org_id, branch_id, item_id, item_qty_before, qty_delta, unit_cost)
    return mid


def rescale_avg_cost(db: Database, org_id: str, item_id: str, old_pack: int, new_pack: int) -> None:
    """U3-1 pack-size correction: the average cost per base unit × old / new in every branch, so a box keeps its
    cost. Inside the caller's transaction."""
    per_lot = layers.on(db, org_id)
    for r in db.all("SELECT branch_id FROM item_costs WHERE org_id=? AND item_id=?", (org_id, item_id)):
        mean = layers.mean(db, org_id, r["branch_id"], item_id) if per_lot else None
        if mean is not None:                       # its layers are in the new units already, and the average is theirs
            _update_avg_cost(db, org_id, r["branch_id"], item_id, 0, 0, mean, exact=True)
            continue
        _update_avg_cost(db, org_id, r["branch_id"], item_id, 0, 0, Decimal(0), scale=(old_pack, new_pack))


def _update_avg_cost(db: Database, org_id: str, branch_id: str, item_id: str,
                     qty_before: int, delta: int, unit_cost: Decimal, scale: tuple[int, int] | None = None,
                     exact: bool = False) -> None:
    """exact: `unit_cost` is the new average itself (the mean of the shelf's own layers, ADR-032)."""
    r = db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?",
               (org_id, branch_id, item_id))
    old = Decimal(r["avg_cost"]) if r else None
    qty_after = qty_before + delta
    if exact:
        new = unit_cost
        if old is not None and old == new.quantize(COST_Q, ROUND_HALF_UP):
            return                                       # most sales leave the mean where it was: nothing to write
    elif scale is not None:
        if old is None:
            return
        new = old * scale[0] / scale[1]
    elif delta > 0:
        if old is None or qty_before <= 0:
            new = unit_cost
        else:
            new = (old * qty_before + unit_cost * delta) / qty_after
    else:  # reversal of a purchase: take the reversed layer out of the average
        if old is None:
            return
        came, here = _came_at(db, org_id, branch_id, item_id)
        if not any(came):                # it had no cost before this purchase: none on record, or the 0.00 of the old program
            if not came:
                db.execute("DELETE FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?", (org_id, branch_id, item_id))
                return
            new = Decimal(0)
        elif qty_after <= 0:
            new = old
        else:
            left = old * qty_before - unit_cost * (-delta)
            new = left / qty_after
            if here and not any(here) and left < HALF_PIASTER:      # only boxes that came for nothing stay, and nothing is left to charge
                new = Decimal(0)
            elif new <= 0:
                new = old
    db.execute("INSERT INTO item_costs (org_id, branch_id, item_id, avg_cost, updated_at)"
               " VALUES (?,?,?,?,?) ON CONFLICT(org_id, branch_id, item_id)"
               " DO UPDATE SET avg_cost=excluded.avg_cost, updated_at=excluded.updated_at",
               (org_id, branch_id, item_id, str(new.quantize(COST_Q, ROUND_HALF_UP)), _now()))


def _came_at(db: Database, org_id: str, branch_id: str, item_id: str) -> tuple[set[Decimal], set[Decimal]]:
    """The costs (EGP a unit) that the pharmacy's units of an item came in at: what was bought and stands, opening stock, an old program's
    invoice given back. A cancelled purchase is not among them, nor what a merge of two cards had brought once it was taken back, nor what a
    customer gives back of a sale of ours: it brings back the average it was charged. And the costs of the lots still on the shelf, by the
    same arrivals and by what was found there at a cost."""
    undone = (" AND NOT (m.ref_type='item_merge' AND EXISTS (SELECT 1 FROM item_merges g WHERE g.id=m.ref_id AND g.org_id=m.org_id AND g.kept_id=m.item_id"
              " AND g.undone_at IS NOT NULL))" if _merges_table(db) else "")
    rows = db.all(
        "SELECT DISTINCT m.unit_cost, m.movement_type='adjustment' found, coalesce(sb.qty,0)>0 here FROM stock_movements m"
        " LEFT JOIN batches b ON b.id=m.batch_id AND b.org_id=m.org_id"
        " LEFT JOIN stock_balances sb ON sb.org_id=m.org_id AND sb.branch_id=m.branch_id AND sb.item_id=m.item_id"
        " AND sb.batch_key=coalesce(m.batch_id,'')"
        # +: by the item's arrivals (ix_moves_item_type) and not by years of its sales; below, by the invoice's own movements (ix_moves_ref)
        " WHERE m.org_id=? AND +m.branch_id=? AND m.item_id=? AND m.unit_cost IS NOT NULL AND m.qty_delta>0" + PHARMACY_OWNED +
        " AND m.movement_type IN ('purchase','opening','transfer_in','sale_return','adjustment')"
        " AND (m.movement_type<>'sale_return' OR m.ref_type='estock_sale_return') AND coalesce(m.ref_type,'')<>'pack_fix'"
        " AND NOT EXISTS (SELECT 1 FROM stock_movements r WHERE r.ref_type=m.ref_type AND r.ref_id=m.ref_id AND r.ref_line_id=m.ref_line_id"
        " AND +r.movement_type='purchase_reversal' AND +r.org_id=m.org_id)" + undone, (org_id, branch_id, item_id))
    return {Decimal(r["unit_cost"]) for r in rows if not r["found"]}, {Decimal(r["unit_cost"]) for r in rows if r["here"]}


def stock_for_item(db: Database, ctx: Context, item_id: str, branch_id: str | None = None,
                   sellable_only: bool = False) -> dict:
    """sellable_only: leave out the hospital's lots and the expired ones, as the sale does (review M-009).
    A recalled lot still counts (it is held, not gone). Default is everything (count sheet, ledger checks); the item API asks for sellable_only."""
    ctx.require("inventory.read")
    branch_id = branch_id or ctx.branch_id
    only = ""
    args: tuple = ()
    if sellable_only:
        from ..sales.service import local_today
        only = (" AND coalesce(b.owner,'pharmacy')='pharmacy' AND (b.expiry_date IS NULL OR " + LAST_DAY + ">=?)")
        args = (local_today().isoformat(),)
    rows = db.all(
        "SELECT sb.batch_key, sb.qty, b.batch_no, b.expiry_date, b.expiry_precision"
        " FROM stock_balances sb LEFT JOIN batches b ON b.id = nullif(sb.batch_key,'')"
        " WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id=? AND sb.qty<>0" + only +
        " ORDER BY b.expiry_date IS NULL, b.expiry_date",
        (ctx.org_id, branch_id, item_id, *args))
    out = {"item_id": item_id, "total_qty": sum(r["qty"] for r in rows),
           "batches": [dict(r) for r in rows]}
    if ctx.can("costs.read"):
        c = db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?",
                   (ctx.org_id, branch_id, item_id))
        out["avg_cost"] = c["avg_cost"] if c else None
    return out


def verify_balances(db: Database, org_id: str) -> list[dict]:
    """Returns every (branch,item,batch) whose cached balance differs from the
    ledger. Empty list == consistent."""
    # One pass over both sides grouped together: the old FULL OUTER JOIN of the grouped ledger with the balances
    # had no index on either side and compared every pair, ~100 s after a year of sales (#113, PERFORMANCE.md).
    # ledger_qty / balance_qty stay NULL when that side has no row, as before.
    return [dict(r) for r in db.all(
        "SELECT branch_id, item_id, bk batch_key,"
        "  CASE WHEN sum(nl) > 0 THEN sum(lq) END ledger_qty, CASE WHEN sum(nb) > 0 THEN sum(bq) END balance_qty"
        " FROM (SELECT branch_id, item_id, coalesce(batch_id,'') bk, qty_delta lq, 1 nl, 0 bq, 0 nb"
        "       FROM stock_movements WHERE org_id=?"
        "       UNION ALL SELECT branch_id, item_id, batch_key, 0, 0, qty, 1 FROM stock_balances WHERE org_id=?)"
        " GROUP BY branch_id, item_id, bk HAVING sum(lq) <> sum(bq)", (org_id, org_id))]

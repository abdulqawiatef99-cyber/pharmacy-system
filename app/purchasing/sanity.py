"""Checks based on approved purchases in the receiving branch."""
from fractions import Fraction

from ..catalog import repack
from . import entry_settings, validation


def unusual_issues(db, inv, lines, items, settings):
    org, branch = inv["org_id"], inv["branch_id"]
    # Plan item 14 (review 15/12/2026, purchasing N3), the owner's switch, off by default. On: the price check reads
    # the price a box ARRIVES at (paid + free boxes), free boxes above paid x bonus_ratio ask for a reason, and a gap
    # equal to the limit counts. A first purchase has no last cost to compare with, so 1 box with 99 free passed and
    # posted 0.30 a box instead of 30.00. Off: exactly the checks before this change.
    strict = entry_settings.first_purchase_checks(settings)
    by_item = {}
    for line in lines:
        if line["item_id"] in items and line["qty"] and line["qty"] > 0 and (line["bonus_qty"] or 0) >= 0:
            by_item.setdefault(line["item_id"], []).append(line)
    amounts = {line["id"]: validation.effective_amount(line, draft=True) for line in lines}
    gross = sum(amount for amount in amounts.values() if amount is not None)
    total = gross - inv["extra_discount"] + inv["extra_tax"]
    cost_check = (gross > 0 or total > 0) and total >= 0 and all(
        amount is not None and amount >= 0 for amount in amounts.values())
    all_units = sum((line["qty"] + (line["bonus_qty"] or 0)) * items[item_id]["pack_size"]
                    for item_id, group in by_item.items() for line in group) if gross == 0 else 0

    def issue(code, line, field, **details):
        return validation.Issue("error", code, validation.MESSAGES[code], line["id"], field, details)

    found, older = [], repack.older_packs(db, org, by_item) if cost_check else {}       # their packs before a correction
    for item_id, group in by_item.items():
        item = items[item_id]
        qty = sum(l["qty"] + (l["bonus_qty"] or 0) for l in group)
        recent = None
        if qty >= settings["qty_min"]:
            recent = _recent_purchases(db, org, branch, item_id)
            multiplier = settings["qty_multiple"]
            usual_total = sum(r["qty"] or 0 for r in recent)
            if usual_total > 0 and qty * len(recent) > usual_total * multiplier:
                found.append(issue("unusual_qty", group[0], "qty", qty=qty,
                                   max_qty=max(settings["qty_min"] - 1, usual_total * multiplier // len(recent)),
                                   item_id=item_id))
        if qty > validation.QTY_NO_HISTORY_MAX and not any(f.code == "unusual_qty" and f.details.get("item_id") == item_id
                                                           for f in found):
            # an item never bought here has nothing to compare with: a typo of extra zeros passed silently
            if recent is None:
                recent = _recent_purchases(db, org, branch, item_id)
            if not recent:
                found.append(validation.Issue("error", "unusual_qty", validation.MESSAGES["unusual_qty_no_history"],
                                              group[0]["id"], "qty",
                                              {"qty": qty, "max_qty": validation.QTY_NO_HISTORY_MAX,
                                               "no_history": True, "item_id": item_id}))
        if qty > validation.QTY_HARD_MAX:
            # the ceiling is the item's total on this invoice, bonus included: three lines of 90,000 are the same
            # 270,000 boxes as one line of 270,000, and 2 boxes with a 500,000 bonus are 500,002 (review v2).
            # Imported or older drafts reach this too: the typed line is refused earlier.
            found.append(validation.Issue("error", "qty_too_large", validation.MESSAGES["qty_too_large"],
                                          group[0]["id"], "qty",
                                          {"qty": qty, "max_qty": validation.QTY_HARD_MAX, "item_id": item_id}))
        last = db.one(
            "SELECT m.id, m.unit_cost, m.rowid position FROM stock_movements m JOIN purchase_invoices p"
            " ON p.id=m.ref_id AND p.org_id=m.org_id AND p.status='approved'"
            " WHERE m.org_id=? AND m.branch_id=? AND m.item_id=? AND m.ref_type='purchase_invoice'"
            " AND m.movement_type='purchase' AND m.unit_cost IS NOT NULL"
            " ORDER BY +m.rowid DESC LIMIT 1", (org, branch, item_id)) if cost_check else None
        last_cost = repack.cost_now(last, item["pack_size"], older.get(item_id, [])) if last else None
        for line in group:
            bonus = line["bonus_qty"] or 0
            if strict and bonus > line["qty"] * settings["bonus_ratio"]:
                # whole boxes only: no money in the figures, so an acceptance names the same boxes it accepted
                found.append(issue("unusual_bonus", line, "bonus_qty", qty=line["qty"], bonus=bonus,
                                   max_bonus=line["qty"] * settings["bonus_ratio"], item_id=item_id))
            amount = amounts[line["id"]]
            if amount is None or amount < 0:
                continue
            public, official = line["public_price"], item["public_price"]
            boxes, figures = (line["qty"] + bonus, {"bonus": bonus}) if strict else (line["qty"], {})
            pct = settings["public_delta_pct"]
            if (amount > 0 and _far(Fraction(amount, boxes), public or official, pct, strict)) or (
                    public is not None and _far(public, official, pct, strict)):
                found.append(issue("unusual_public_price", line, "public_price", public=public,
                                   official=official, amount=amount, qty=line["qty"], item_id=item_id, **figures))
            received = (line["qty"] + bonus) * item["pack_size"]
            if last and received > 0:
                cost = validation.allocated_unit_cost(amount, gross, total, received, all_units)
                if _far(cost, last_cost, settings["last_cost_delta_pct"], strict):
                    # A ledger entry identifies the reference without returning its restricted price.
                    found.append(issue("unusual_last_cost", line, "unit_net_price", movement=last["id"],
                                       cost=str(cost), received=received))
    validation.apply_acknowledgements(inv, found)
    return found


def _recent_purchases(db, org, branch, item_id):
    """Quantity of the item on each of its last 10 approved purchase invoices in the receiving branch."""
    return db.all(
        "SELECT SUM(l.qty + l.bonus_qty) qty FROM purchase_invoice_lines l"
        " JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
        " WHERE l.org_id=? AND l.item_id=? AND p.branch_id=? AND p.status='approved'"
        " GROUP BY p.id ORDER BY p.approved_at DESC, p.id DESC LIMIT 10", (org, item_id, branch))


def _far(value, reference, percentage, inclusive=False):
    """value is more than `percentage`% away from reference; `inclusive` (the owner's switch on): that much or more.
    Exact arithmetic on whole piasters (int, Fraction or Decimal): nothing is rounded before the comparison."""
    if reference is None or reference <= 0:
        return False
    gap, limit = abs(value - reference) * 100, reference * percentage
    return gap >= limit if inclusive else gap > limit

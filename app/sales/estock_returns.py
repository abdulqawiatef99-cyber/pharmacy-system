"""Return against an old E-Stock invoice (ج1). Design: docs/specs/09-estock-old-invoice-returns.md.

The invoice lives in the read-only E-Stock archive, not in `sales`, so `Sales.return_items` cannot take it.
Here: the line is found in the archive (this pharmacy's only), what was already returned counts from E-Stock and
from the program, the money goes back the way it came in and never more than was received, the stock goes back
into the item's batch for that E-Stock batch with its original expiry and cost, and one audit record holds it
all. Idempotent by the caller's key. Backend only: no route, no screen yet.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from ..core import audit
from ..dataimport.estock_db import CONFLICT_REASON, COPY_REASON
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id
from ..inventory import service as inventory
from ..purchasing.model import printed_month
from . import cash
from .service import return_window_days
from ..core.clock import local_today

REF = "estock_sale_return"
ACTION = "estock.sale_return"
SCALE = "in_sold_units"       # on a return's record: its lines count the unit that was really sold (a sachet is 1 of 24)
COST_Q = Decimal("0.000001")
WAYS = (("cash", "cash"), ("card", "card"), ("account", "credit"))      # a record's part -> the refund method of `sale_returns`


def _dec(v) -> Decimal | None:
    try:
        d = Decimal(str(v).strip()) if v not in (None, "") else None
    except InvalidOperation:
        return None
    return d if d is not None and d.is_finite() else None


def _piasters(d: Decimal) -> int:
    """EGP -> piasters, half up (the program's one rounding mode, as discount_of)."""
    return int((d * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def _ident(v) -> str:
    s = str(v or "").strip()
    d = _dec(s)
    return str(int(d)) if d is not None and d == d.to_integral_value() else s


def _archive(db: Database, ctx: Context) -> sqlite3.Connection:
    from ..dataimport import estock_archive
    if db.path == ":memory:":
        raise NotFound(msg("estock.no_history"), code="no_estock_history")
    con = estock_archive.open_for(Path(db.path).parent / estock_archive.NAME, ctx.org_id)
    con.row_factory = sqlite3.Row
    return con


def _cols(con, t: str) -> dict[str, str]:
    return {r[1].lower(): r[1] for r in con.execute(f'PRAGMA table_info("e_{t}")')}


def _has(con, t: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (f"e_{t}",)).fetchone())


def _rows(con, t: str, where: dict) -> list[dict]:
    """Rows of an archived table whose columns equal `where` (E-Stock ids compared as ids: 1 = 1.0). The database leaves out
    the rows whose number is another one: read whole, the archive's 100,000 rows made one old invoice take three seconds to
    open. What it lets through (a text that is not plain is let through as well) is compared here as before."""
    if not _has(con, t):
        return []
    c = _cols(con, t)
    out, by = [], [k for k, v in where.items() if k in c and _number(v)]
    near = " AND ".join(f"(CAST(\"{c[k]}\" AS REAL)=CAST(? AS REAL) OR \"{c[k]}\" GLOB '*[^ -~]*')" for k in by)
    for r in con.execute(f'SELECT * FROM "e_{t}"' + (f" WHERE {near}" if by else ""), [where[k] for k in by]):
        d = {k.lower(): r[k] for k in r.keys()}
        if all(_ident(d.get(k)) == v for k, v in where.items() if k in c):
            out.append(d)
    return out


def _column(con, t: str, name: str) -> list:
    """One column of an archived table, or nothing when it is not there."""
    col = _cols(con, t).get(name)
    return [r[0] for r in con.execute(f'SELECT "{col}" FROM "e_{t}"')] if col else []


def _local_read(con) -> bool:
    """Sales_details was read: it has rows in use or rows set apart at the move. A local table that quarantine
    emptied is still the source; the Branches_ mirror never brings its lines back (Codex on #385)."""
    if not _has(con, "Sales_details"):
        return False
    if con.execute('SELECT 1 FROM "e_Sales_details" LIMIT 1').fetchone():
        return True
    q = con.execute("SELECT 1 FROM sqlite_master WHERE name='q_Sales_details'").fetchone()
    return bool(q and con.execute('SELECT 1 FROM "q_Sales_details" LIMIT 1').fetchone())


def _local_lines(con, sales_id: str) -> list[dict]:
    """The invoice's lines from the local table: Sales_details when it was read, else this branch's mirror."""
    if _local_read(con):
        return _rows(con, "Sales_details", {"sales_id": sales_id})
    branch = None
    if _has(con, "co_inf"):
        r = con.execute('SELECT * FROM "e_co_inf" LIMIT 1').fetchone()
        if r is not None:
            branch = _ident({k.lower(): r[k] for k in r.keys()}.get("branch_id")) or None
    lines = _rows(con, "Branches_sales_details", {"sales_id": sales_id})
    return [l for l in lines if branch is None or _ident(l.get("branch_id")) == branch]


def _map(con, kind: str) -> dict[str, str]:
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (f"map_{kind}",)).fetchone():
        return {}
    return {r[0]: r[1] for r in con.execute(f'SELECT estock_id, program_id FROM "map_{kind}"')}


RETURN_TABLES = ("Back_sales_header", "Back_Sales_details")
QUARANTINE_TABLES = ("Sales_header", "Sales_details", "Branches_sales_details", *RETURN_TABLES)
SAID = 20          # readable return documents, every one of them on its sold line too, before the lines are believed


def program_packs(db: Database, org_id: str, items: dict[str, str]):
    """For SoldUnits.cards_now: the pack today's card has for an E-Stock product (`items`: the move's map, product to item)."""
    def pack(pid: str) -> int:
        r = db.one("SELECT pack_size FROM items WHERE id=? AND org_id=?", (items[pid], org_id)) if pid in items else None
        return max(1, int(r["pack_size"] or 1)) if r else 1
    return pack


def _number(v) -> str | None:
    """An id that can be one: whole, above zero, and one the old program could have counted to."""
    d = _dec(v)
    return str(int(d)) if d is not None and d == d.to_integral_value() and 0 < d < 2 ** 53 else None


def _day(v) -> str:
    """The day of a row, when it can be one. A damaged day (2026-00-00) reads as text before any other and says nothing
    of what came before what, so it frees no invoice (Codex on 922)."""
    text = str(v or "")[:10]
    try:
        return text if date.fromisoformat(text).isoformat() == text else ""
    except ValueError:
        return ""


def _lot_day(v) -> str | None:
    """The expiry of the lot a line came from, as the move read it: 1900-01-01 is E-Stock's «no date», so that lot has none
    here either. A box of it came back into a lot of its own, expired since 1900, that nobody could sell."""
    day = _day(v)
    return day if "2000" <= day[:4] <= "2100" else None


HEAD_PAID = ("total_disc_per", "total_disc_money", "total_after_disc", "total_bill_net", "bill_other_expenses")      # what `_nets` reads of a head


def _nets(head: dict, lines: list[dict]) -> list[int]:
    """What was paid for each line, in piasters: its own total less its share of a discount given on the whole invoice, as a
    return of the program's own invoice does. E-Stock keeps that discount in the head alone (`total_disc_per`, or its money)
    and the lines as they were before it: a box of 100.00 on an invoice with 10% off went back for 100.00, and the whole
    invoice was refused as more than was paid. The shares add up to what the goods were paid, to the piaster."""
    own = []
    for l in lines:
        ts = _dec(l.get("total_sell"))
        own.append(ts if ts is not None else (_dec(l.get("amount")) or 0) * (_dec(l.get("sell_price")) or 0) - (_dec(l.get("disc_money")) or 0))
    total, per, money = sum(own, Decimal(0)), _dec(head.get("total_disc_per")) or 0, _dec(head.get("total_disc_money")) or 0
    if total <= 0 or min(own) < 0 or not (0 < per < 100 or 0 < money < total):
        return [_piasters(v) for v in own]
    paid = total * (100 - per) / 100 if 0 < per < 100 else total - money
    # the head's own totals say which it is, whichever of the two was filled: the goods after the discount, or the whole
    # invoice less the delivery and other charges on it
    net, other = _dec(head.get("total_bill_net")), _dec(head.get("bill_other_expenses")) or 0
    said = [v for v in (_dec(head.get("total_after_disc")), None if net is None else net - other) if v is not None and v > 0]
    fits = lambda want: next((v for v in said if abs(v - want) <= Decimal("0.01") * (len(own) + 1)), None)      # noqa: E731
    if fits(paid) is not None:
        paid = fits(paid)                                     # the lines are before the discount; the figure as it was rounded there
    elif fits(total) is not None:
        paid = total                                          # the lines carry it already
    elif said and said[-1] < total:
        paid = said[-1]                                       # neither: no more than was charged for the goods
    out, run, before = [], Decimal(0), 0
    for v in own:
        run += v
        upto = _piasters(run * paid / total)
        out.append(upto - before)
        before = upto
    return out


def _quarantine_guard(con, sales_id: str) -> list[tuple[str, dict]]:
    """A row of this invoice (its lines or a return of it) was quarantined at the move (impossible values, #380):
    what was sold or already returned is not known, so no refund is made (Codex on #380).

    Answers the quarantined RETURNS whose invoice number cannot be read: `_loose_returns` says whether one of them can
    be this invoice's. A sale's head or line with no readable number holds nobody else: this invoice has its own, and an
    unknown line of it would only add to what may come back. One such row had refused every old invoice in the pharmacy
    (40 of 40 tried on 22/12/2026)."""
    loose, ids, clash = [], set(), set()
    # only this pharmacy's lines count (Codex on #381), as _local_lines reads them: Sales_details when it was read,
    # else this branch's rows of the Branches_ mirror; another branch's quarantined row says nothing about ours
    local_details = _local_read(con)
    branch = None
    if _has(con, "co_inf"):
        r = con.execute('SELECT * FROM "e_co_inf" LIMIT 1').fetchone()
        if r is not None:
            branch = _ident({k.lower(): r[k] for k in r.keys()}.get("branch_id")) or None
    for t in QUARANTINE_TABLES:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (f"q_{t}",)).fetchone():
            continue
        if t == "Branches_sales_details" and local_details:
            continue                                   # the local lines are Sales_details: the mirror is not used
        # an exact second copy of a row (Codex on #385) is set apart and read once: it hides nothing
        for row in con.execute(f'SELECT * FROM "q_{t}" WHERE coalesce(_reason, \'\') <> ?', (COPY_REASON,)):
            r = {k.lower(): row[k] for k in row.keys()}
            if t == "Branches_sales_details" and branch is not None and "branch_id" in r and _ident(r["branch_id"]) != branch:
                bd = _dec(r["branch_id"])
                # a readable other branch is not ours; an impossible id (the importer's rule, #383 review) keeps the hold
                if bd is not None and bd == bd.to_integral_value() and -1 <= bd <= 2 ** 53:
                    continue
            of = _number(r.get("sales_id"))
            if of is None:
                if t in RETURN_TABLES:
                    loose.append((t, r))
            else:
                ids.add(of)
                if r["_reason"] == CONFLICT_REASON:
                    clash.add(of)
    if sales_id in clash:
        raise Conflict(msg("estock.dup_invoice"),
                       code="estock_history_duplicate")
    if sales_id in ids:
        raise Conflict(msg("estock.impossible_line"), code="estock_history_quarantined",
                       details={"invoice": sales_id, "all_invoices": False})
    return loose


def _lines_say_it(con) -> bool:
    """Does the old program mark the sold line at every return? Its own readable return documents answer: every one of
    them, twenty or more, has a mark on its line. Then the one with no readable number marked its line as well, and an
    invoice with no mark on its lines had no return. (A mark says that something came back, not how much.)"""
    from ..dataimport.estock_history import _Arch
    a, t = _Arch(con), "Back_Sales_details"
    lines, extra, params = a.lines()
    if not (a.has(t) and a.has(lines)):
        return False
    of = {n: (a.col(t, n, "b"), a.col(lines, n, "l")) for n in ("sales_id", "product_id")}
    back = a.col(lines, "back_amount", "l")
    if "NULL" in (back, *of["sales_id"], *of["product_id"]):
        return False
    n, said = con.execute(
        f'SELECT count(*), coalesce(sum(EXISTS (SELECT 1 FROM "e_{lines}" l WHERE {of["sales_id"][1]}={of["sales_id"][0]}'
        f' AND {of["product_id"][1]}={of["product_id"][0]} AND CAST({back} AS REAL)>0{extra})), 0) FROM "e_{t}" b', params).fetchone()
    return n >= SAID and said == n


def _loose_returns(con, loose: list[tuple[str, dict]], sales_id: str, day: str, lines: list[dict]) -> None:
    """Refuses while a return with no readable invoice number can be this invoice's: a refund here might be its second.

    What such a row still says is used, as long as it does not contradict itself: its other half (the head of the lines,
    or the lines of the head) names the invoice; it came back of a product this invoice does not hold; or it came back
    before this invoice was sold. And where the old program marks the sold line at every return, a line of that product
    with no mark had none; one that has a mark is held, for how much of it is this row's, and its money, are not known."""
    if not loose:
        return
    of = lambda ls: {_ident(l.get("product_id")) for l in ls}   # noqa: E731
    products, marked = of(lines), of(l for l in lines if (_dec(l.get("back_amount")) or 0) != 0)
    marks = _lines_say_it(con)
    known = {_number(v) for v in _column(con, "Products", "product_id")} - {None}
    first = max("2000", min((str(v)[:4] for v in _column(con, "Sales_header", "insert_date") if v), default=""))
    for t, r in loose:
        other = next(x for x in RETURN_TABLES if x != t)
        doc = _number(r.get("back_sales_id"))
        pid, at = _number(r.get("product_id")), _day(r.get("insert_date"))
        named = {_number(x.get("sales_id")) for x in _rows(con, other, {"back_sales_id": doc})} - {None} if doc else set()
        if named and (pid not in known or any(pid in of(_local_lines(con, n)) for n in named)):
            ours = sales_id in named
        else:
            ours = not (pid in known and pid not in products) and \
                not (day and at and first <= at[:4] and at < day) and \
                not (marks and not (marked & {pid} if pid in known else marked))
        if ours:
            raise Conflict(msg("estock.loose_return"), code="estock_history_quarantined",
                           details={"invoice": sales_id, "all_invoices": False, "loose_return": True})


def _owner(db: Database, con, org_id: str, customer_id: str | None, store_id: str) -> str:
    """Whose goods an old invoice sold. The hospital's own only when all of it is known: its customer is a branch of the hospital
    this pharmacy bills, its store had stock when the move was made, and the move, which wrote on every row it took the store
    the row came from, took none of it. Anything less proves nothing, and the goods are the pharmacy's."""
    from ..dataimport.estock_db import SOURCE
    from ..reports import hikma_claim
    if not store_id or not customer_id or not hikma_claim.bills(db, org_id) or \
            customer_id not in {v["customer_id"] for v in hikma_claim.settings(db, org_id).values()}:
        return "pharmacy"
    move = db.one("SELECT id, json_extract(report, '$.source') source FROM import_runs WHERE org_id=? AND kind='opening_stock'"
                  " AND source_system=? AND status='applied' AND json_extract(options, '$.step')='stock'", (org_id, SOURCE))
    table, _, branch = str(move["source"] or "").partition(":") if move else ("", "", "")      # «Product_Amount:3»
    if not table or not any(_dec(r.get("amount")) for r in _rows(con, table, {"store_id": store_id, "branch_id": _ident(branch)})):
        return "pharmacy"
    took = db.one("SELECT 1 FROM import_rows WHERE run_id=? AND json_extract(raw, '$.store_id')=? LIMIT 1", (move["id"], store_id))
    return "pharmacy" if took else "hospital"


def _invoice(db: Database, ctx: Context, sales_id: str) -> dict:
    """Everything a return needs, read from the archive (no write). A line's amount counts the unit it was sold in
    (estock_units): 3 sachets of a 24-sachet box are 3 base units at a twenty-fourth of the box's cost, not 72."""
    from ..dataimport.estock_history import _Arch
    from ..dataimport.estock_units import COLUMNS, SoldUnits
    with closing(_archive(db, ctx)) as con:
        loose = _quarantine_guard(con, sales_id)
        heads = _rows(con, "Sales_header", {"sales_id": sales_id})
        if not heads:
            raise NotFound(msg("estock.not_in_history"))
        if len(heads) > 1:
            # one invoice number twice with different cells (an exact copy is set apart at the move): which
            # payment the refund follows is not known (Codex on #385)
            raise Conflict(msg("estock.dup_twice"),
                           code="estock_history_duplicate")
        h = heads[0]
        items, customers = _map(con, "items"), _map(con, "customers")
        lines = _local_lines(con, sales_id)
        _loose_returns(con, loose, sales_id, _day(h.get("insert_date")), lines)
        back_lines = _rows(con, "Back_Sales_details", {"sales_id": sales_id})
        back_heads = _rows(con, "Back_sales_header", {"sales_id": sales_id})
        units = SoldUnits(_Arch(con), only={l.get("product_id") for l in lines})
        cid = customers.get(_ident(h.get("customer_id")))
        owner = _owner(db, con, ctx.org_id, cid, _ident(h.get("store_id")))
    # E-Stock's own returns are spread over the lines there, once, in boxes: a box and a strip are never added as they are
    units.cards_now(program_packs(db, ctx.org_id, items))      # a strip of a card that knew only the box is a strip, not ten
    old = units.invoice(*([{c: r.get(c) for c in COLUMNS} for r in rows] for rows in (lines, back_lines)))
    out_lines = {}
    keys = [_ident(l.get("details_id")) or str(n) for n, l in enumerate(lines, start=1)]
    if len(set(keys)) != len(keys):
        # E-Stock holds one line number of this invoice twice with different cells: what was sold is not known
        raise Conflict(msg("estock.dup_line"), code="estock_history_duplicate")
    nets = _nets(h, lines)
    for n, l in enumerate(lines, start=1):
        key = _ident(l.get("details_id")) or str(n)
        pid = _ident(l.get("product_id"))
        iid = items.get(pid)
        item = db.one("SELECT id, pack_size, is_service, coalesce(name_en, name_ar) name FROM items WHERE id=? AND org_id=?",
                      (iid, ctx.org_id)) if iid else None
        o = old[n - 1]
        pack = item["pack_size"] if item else 1
        sold, ret = o.sold * pack, (o.back + o.more) * pack
        whole = lambda v: int(v) if o.known and v.denominator == 1 else None   # noqa: E731 - a guessed unit moves no stock
        out_lines[key] = {
            "line_key": key, "product_id": pid, "item_id": item["id"] if item else None, "item": item["name"] if item else None,
            "is_service": bool(item["is_service"]) if item else False, "pack": pack, "per_box": o.per_box,
            "sold_units": whole(sold), "estock_returned_units": whole(ret),
            "net": nets[n - 1], "expiry": _lot_day(l.get("exp_date")),
            "unit_cost": ((_dec(l.get("buy_price")) or 0) * o.per_box / pack).quantize(COST_Q, ROUND_HALF_UP)
            if _dec(l.get("buy_price")) is not None and _dec(l.get("buy_price")) >= 0 else None,
            "batch_no": f"{_ident(h.get('store_id'))}-{_ident(l.get('counter_id'))}" if _ident(l.get("counter_id")) else None}
    net = _dec(h.get("total_bill_net")) or Decimal(0)
    card = max(Decimal(0), _dec(h.get("network_money")) or Decimal(0))
    paid_cash = max(Decimal(0), (_dec(h.get("bill_cash")) or 0) - (_dec(h.get("money_change")) or 0))
    paid_cash = min(paid_cash, max(Decimal(0), net - card))
    account = max(Decimal(0), net - paid_cash - card)
    return {"sales_id": sales_id, "day": str(h.get("insert_date") or "")[:10], "customer_id": cid,
            "owner": owner, "lines": out_lines,
            "parts": {"account": _piasters(account), "cash": _piasters(paid_cash), "card": _piasters(card)},
            "estock_refunded": sum(_piasters(_dec(b.get("total_bill_net")) or Decimal(0)) for b in back_heads)}


def _program_history(db: Database, ctx: Context, sales_id: str) -> list[dict]:
    return _records(db, ctx.org_id, sales_id)


def _records(db: Database, org_id: str, sales_id: str) -> list[dict]:
    return [json.loads(r["after_json"]) for r in db.all(
        "SELECT after_json FROM audit_log WHERE org_id=? AND action=? AND entity_type='estock_sale' AND entity_id=?"
        " ORDER BY rowid", (org_id, ACTION, sales_id))]


def claim_returns(db: Database, org_id: str, customer_id: str | None, lo: str, hi: str) -> list[dict]:
    """What came back of this customer's old invoices in [lo, hi) and came off his account, one row for each return: its money,
    the cost the goods had on their invoice, and whose goods they were. The hospital's claim reads it (`hikma_claim.claim`).

    Only the account's part: an old invoice paid at the counter was never claimed, and of one paid in part the goods count
    by the account's share of the refund."""
    out = []
    for r in db.all("SELECT entity_id, after_json, at FROM audit_log WHERE org_id=? AND action=? AND at>=? AND at<?"
                    " ORDER BY rowid", (org_id, ACTION, lo, hi)):
        rec = json.loads(r["after_json"])
        account = int((rec.get("parts") or {}).get("account") or 0)
        if not customer_id or rec.get("customer_id") != customer_id or account <= 0:
            continue
        goods = _goods_of(db, org_id, r["entity_id"], rec["return_id"])
        cost = sum((Decimal(m["unit_cost"] or 0) * m["qty_delta"] * 100 for m in goods), Decimal(0))
        # a return written before the claim read them says nothing of whose goods they were: they went onto our own shelf
        out.append({"return_id": rec["return_id"], "sales_id": r["entity_id"], "returned_at": r["at"], "value": account,
                    "cost": cost * account / int(rec["refund"]), "owner": rec.get("owner") or "pharmacy",
                    "no_cost": not goods or any(not Decimal(m["unit_cost"] or 0) for m in goods)})
    return out


def day_returns(db: Database, org_id: str, branch_id: str, lo: str, hi: str) -> list[dict]:
    """The returns of old invoices this branch made in [lo, hi), one row each: how the money went back and what the goods had
    cost. They are not in `sale_returns`, so every report that counts a day's returns from there adds these: the drawer paid
    them, and a return of an invoice of an earlier period counts on the day it was made."""
    out = []
    for r in db.all("SELECT a.entity_id, a.after_json, a.at, a.user_id, u.full_name FROM audit_log a LEFT JOIN users u ON u.id=a.user_id"
                    " WHERE a.org_id=? AND a.action=? AND a.at>=? AND a.at<? ORDER BY a.rowid", (org_id, ACTION, lo, hi)):
        rec = json.loads(r["after_json"])
        goods = _goods_of(db, org_id, r["entity_id"], rec["return_id"])
        if (rec.get("branch_id") or _branch_of(db, org_id, rec["return_id"], goods)) != branch_id:
            continue
        out.append({"return_id": rec["return_id"], "sales_id": r["entity_id"], "at": r["at"], "user_id": r["user_id"],
                    "by_name": r["full_name"], "reason": rec.get("reason"), "customer_id": rec.get("customer_id"), "age_days": rec.get("age_days"),
                    "refund": rec["refund"], "by_method": {way: rec["parts"][part] for part, way in WAYS if rec["parts"].get(part)},
                    "goods": goods, "unknown": sum(inventory.no_cost(m["unit_cost"]) for m in goods),
                    "cost": sum((Decimal(m["unit_cost"]) * m["qty_delta"] for m in goods if m["unit_cost"] is not None), Decimal(0))})
    return out


def _branch_of(db: Database, org_id: str, return_id: str, goods: list) -> str:
    """The branch of a return written before its record kept it: where its goods went back; a service has none, so the drawer that
    paid it, and with no cash either the branch the old program's data was moved into. Always one, so it counts once."""
    if goods:
        return goods[0]["branch_id"]
    paid = db.one("SELECT h.branch_id FROM cash_movements m JOIN cash_shifts h ON h.id=m.shift_id AND h.org_id=m.org_id"
                  " WHERE m.org_id=? AND m.kind='refund' AND m.ref_id=?", (org_id, return_id))
    moved = paid or db.one("SELECT branch_id FROM import_runs WHERE org_id=? AND source_system='estock_db' AND status='applied'"
                           " ORDER BY created_at DESC LIMIT 1", (org_id,))
    return (moved or db.one("SELECT id branch_id FROM branches WHERE org_id=? ORDER BY created_at, id LIMIT 1", (org_id,)))["branch_id"]


def _goods_of(db: Database, org_id: str, sales_id: str, return_id: str) -> list:
    """The stock movements one return wrote. They name the invoice and its line, not the return, so all of the invoice's are
    dealt out to its returns in the order both were written: one for each line a return took, none for a service."""
    waiting: dict[str, list] = {}
    for m in db.all("SELECT ref_line_id, item_id, branch_id, qty_delta, unit_cost FROM stock_movements WHERE org_id=? AND ref_type=? AND ref_id=?"
                    " ORDER BY rowid", (org_id, REF, sales_id)):
        waiting.setdefault(m["ref_line_id"], []).append(m)
    for rec in _records(db, org_id, sales_id):
        mine = []
        for key, units in rec["lines"].items():
            line = waiting.get(key)
            if line and line[0]["qty_delta"] == int(units):
                mine.append(line.pop(0))
        if rec["return_id"] == return_id:
            return mine
    return []


def returned_units(record: dict, key: str, per_box: int) -> int:
    """Units of the line one of the program's returns took back. A return recorded before 22/12/2026 counted every sold
    sachet as a whole box's units (SCALE is not on it): its number is brought to the units that really came back."""
    n = int((record.get("lines") or {}).get(key, 0))
    return n if record.get(SCALE) else -(-n // per_box)


def _returned_in_program(hist: list[dict], key: str, per_box: int) -> int:
    """Units of the line the program already took back, from the audit records of its returns: a service line
    has no stock movement, so the movements cannot count it (#346 review)."""
    return sum(returned_units(hh, key, per_box) for hh in hist)


def invoice_lines(db: Database, ctx: Context, sales_id: str) -> list[dict]:
    """The old invoice's lines with what was sold, what came back (E-Stock + program) and the line's net."""
    ctx.require("sales.return")
    inv = _invoice(db, ctx, str(sales_id))
    hist = _program_history(db, ctx, str(sales_id))
    out = []
    for k, l in inv["lines"].items():
        refunded = sum(int(hh.get("line_refunds", {}).get(k, 0)) for hh in hist)
        out.append({**{x: l[x] for x in ("line_key", "item_id", "item", "pack", "sold_units", "net", "expiry")},
                    "returned_units": (l["estock_returned_units"] or 0) + _returned_in_program(hist, k, l["per_box"]),
                    "refunded_in_program": refunded})
    return out


def _left(inv: dict, hist: list[dict]) -> dict[str, int]:
    """What is still refundable from each part: the invoice's parts less E-Stock's refunds (account part first,
    then cash, then card) and the program's earlier returns of this invoice."""
    left = dict(inv["parts"])
    rest = inv["estock_refunded"]
    for part in ("account", "cash", "card"):
        take = min(rest, left[part])
        left[part] -= take
        rest -= take
    for hh in hist:
        for part, v in hh.get("parts", {}).items():
            left[part] -= int(v)
    return left


def return_items(db: Database, ctx: Context, sales_id: str, lines: dict, *, reason: str, key: str) -> dict:
    """lines: {line_key: base_units}. Returns {return_id, refund, parts, lines}; the same key twice returns the
    first result and writes nothing."""
    ctx.require("sales.return")
    ctx.require("sales.return_others")            # an E-Stock invoice was never sold by a program user
    sales_id = str(sales_id)
    if not isinstance(key, str) or not key.strip() or len(key) > 128:
        raise ValidationFailed(msg("estock.key_required"), code="key_required")
    if len((reason or "").strip()) < 3:
        raise ValidationFailed(msg("sale.return_reason"))
    if not isinstance(lines, dict) or not lines:
        raise ValidationFailed(msg("sale.return_items"), code="empty_return")
    norm: dict[str, int] = {}
    for k, q in lines.items():
        if isinstance(q, bool) or not isinstance(q, int) or q <= 0:
            raise ValidationFailed(msg("sale.return_qty_invalid"))
        sk = str(k).strip()
        if sk in norm:                             # '1' and 1 are one line: never counted twice (#346 review)
            raise ValidationFailed(msg("estock.duplicate_line"), code="duplicate_line")
        norm[sk] = q
    lines = norm
    inv = _invoice(db, ctx, sales_id)
    try:
        age = (local_today() - date.fromisoformat(inv["day"])).days
    except ValueError:
        age = 10 ** 6
    if age > return_window_days(db, ctx.org_id):
        ctx.require("sales.return_late")
    with db.transaction():
        hist = _program_history(db, ctx, sales_id)
        same = next((hh for hh in hist if hh.get("key") == key), None)
        if same:
            return {k: same[k] for k in ("return_id", "refund", "parts", "lines")}
        refund, line_refunds = 0, {}
        for k, q in lines.items():
            l = inv["lines"].get(str(k))
            if not l:
                raise NotFound(msg("estock.line_missing"))
            if not l["item_id"]:
                raise ValidationFailed(msg("estock.item_unmapped"), code="unmapped_item")
            nr = db.one("SELECT c.name FROM items i JOIN categories c ON c.id=i.category_id"
                        " WHERE i.id=? AND i.org_id=? AND c.no_return=1", (l["item_id"], ctx.org_id))
            if nr and not ctx.allowed("sales.return_restricted"):     # as Sales.return_items (#346 review)
                raise Forbidden(msg("sale.return_restricted").format(section=nr["name"]),
                                code="approval_required",
                                details={"permission": "sales.return_restricted",
                                         "label": f"مرتجع صنف من قسم «{nr['name']}»"})
            if l["sold_units"] is None or l["estock_returned_units"] is None:
                raise ValidationFailed(msg("estock.fractional_line"), code="fractional_line")
            done = l["estock_returned_units"] + _returned_in_program(hist, str(k), l["per_box"])
            left_units = l["sold_units"] - done
            if q > left_units:
                raise Conflict(msg("estock.return_exceeds_sold").format(qty=max(0, left_units)), code="return_exceeds_sold",
                               details={"left": max(0, left_units)})
            already = sum(int(hh.get("line_refunds", {}).get(str(k), 0)) for hh in hist)
            # E-Stock's own returns of the line were refunded at its price: what remains of the line's net
            est = _piasters(Decimal(l["net"]) * l["estock_returned_units"] / l["sold_units"] / 100) \
                if l["sold_units"] else 0
            rest_net = l["net"] - est - already
            if q == left_units:
                value = rest_net                       # the return that empties the line settles it exactly
            else:
                value = min(rest_net, _piasters(Decimal(l["net"]) * q / l["sold_units"] / 100))
            value = max(0, value)
            line_refunds[str(k)] = value
            refund += value
        left = _left(inv, hist)
        parts, rest = {"account": 0, "cash": 0, "card": 0}, refund
        for part in ("account", "cash", "card"):       # a debt is reduced first, never turned into cash
            if part == "account" and not inv["customer_id"]:
                continue
            take = max(0, min(rest, left[part]))
            parts[part] = take
            rest -= take
        most = max(line_refunds, key=lambda k: line_refunds[k])
        if 0 < rest <= min(len(inv["lines"]), line_refunds[most]):
            # each line is rounded to the piaster and the old invoice was once, as were its own returns: two boxes at 10.005 were
            # paid 20.01, not 20.02. The piaster comes off the refund; it had refused the customer all of it
            line_refunds[most] -= rest
            refund, rest = refund - rest, 0
        if rest > 0:
            raise Conflict(msg("estock.refund_exceeds_received"), code="refund_exceeds_received",
                           details={"refund": refund, "left": left})
        rid = new_id()
        for k, q in lines.items():
            l = inv["lines"][str(k)]
            if l["is_service"]:
                continue
            no = l["batch_no"]
            if inv["owner"] == "hospital" and not no and not l["expiry"]:
                no = f"HK-{sales_id}-{k}"          # goods with neither would fall among our own untracked stock
            bid = inventory.get_or_create_batch(db, ctx, l["item_id"], no, *printed_month(l["expiry"], "day" if l["expiry"] else None),
                                                owner=inv["owner"])
            inventory.post_movement(db, ctx, item_id=l["item_id"], qty_delta=q, movement_type="sale_return",
                                    batch_id=bid, unit_cost=l["unit_cost"], ref_type=REF, ref_id=sales_id,
                                    ref_line_id=str(k), note=f"مرتجع فاتورة إي ستوك {sales_id}: {reason.strip()}")
        if parts["account"]:
            if not db.one("SELECT 1 FROM customers WHERE id=? AND org_id=?", (inv["customer_id"], ctx.org_id)):
                raise NotFound(msg("estock.customer_missing"))
            db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, ref_id, note, created_by)"
                       " VALUES (?,?,?,?, 'return', ?, ?, ?)",
                       (new_id(), ctx.org_id, inv["customer_id"], -parts["account"], rid,
                        f"مرتجع فاتورة إي ستوك {sales_id}", ctx.user_id))
        if parts["cash"]:
            cash.record(db, ctx, -parts["cash"], "refund", rid, f"مرتجع فاتورة إي ستوك {sales_id}")
        if parts["card"]:
            # the card part leaves the card account as a program sale's card return does (review a-money 6)
            from ..finance import money
            money.refund_tender(db, ctx, sales_id, "card", None, parts["card"], return_id=rid,
                                note=f"مرتجع فاتورة إي ستوك {sales_id}")
        out = {"return_id": rid, "refund": refund, "parts": parts, "lines": {str(k): q for k, q in lines.items()}}
        audit.record(db, ctx, ACTION, "estock_sale", sales_id,
                     after={**out, SCALE: 1, "key": key, "reason": reason.strip(), "line_refunds": line_refunds,
                            "customer_id": inv["customer_id"], "owner": inv["owner"], "branch_id": ctx.branch_id,
                            "age_days": age if age < 10 ** 6 else None})
    return out

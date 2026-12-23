"""Contracts: a company / union / club whose members get an agreed discount — one rate for
local items and another for imported ones. The owner sets them and links customers; the
cashier only picks the customer, and the discount is applied by itself (still never below
cost without the owner)."""
from __future__ import annotations

from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction

from ..core import audit
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id

MAX_BP = 5000


def listing(db: Database, ctx: Context) -> list[dict]:
    ctx.require("sales.read")
    return [dict(r) for r in db.all(
        "SELECT c.*, (SELECT count(*) FROM customers x WHERE x.contract_id=c.id) customers FROM contracts c"
        " WHERE c.org_id=? ORDER BY c.is_active DESC, c.name", (ctx.org_id,))]


def save(db: Database, ctx: Context, data: dict, cid: str | None = None) -> list[dict]:
    ctx.require("contracts.manage")
    cur = None
    if cid:
        cur = db.one("SELECT * FROM contracts WHERE id=? AND org_id=?", (cid, ctx.org_id))
        if not cur:
            raise NotFound(msg("contract.not_found"))
    v = dict(cur) if cur else {"discount_local_bp": 0, "discount_imported_bp": 0, "note": None, "is_active": 1}
    for k in ("name", "discount_local_bp", "discount_imported_bp", "note", "is_active"):
        if k in data:
            v[k] = data[k]
    v["name"] = str(v.get("name") or "").strip()[:80]
    if len(v["name"]) < 2:
        raise ValidationFailed(msg("contract.name_required"))
    for k in ("discount_local_bp", "discount_imported_bp"):
        if isinstance(v[k], bool) or not isinstance(v[k], int) or not 0 <= v[k] <= MAX_BP:   # true is not 1 bp
            raise ValidationFailed(msg("contract.discount_range"))
    v["note"] = (str(v.get("note") or "").strip()[:200]) or None
    v["is_active"] = int(bool(v["is_active"]))
    cols = ("name", "discount_local_bp", "discount_imported_bp", "note", "is_active")
    with db.transaction():
        try:
            if cur:
                db.execute(f"UPDATE contracts SET {', '.join(f'{k}=?' for k in cols)} WHERE id=?", (*[v[k] for k in cols], cid))
                audit.record(db, ctx, "contract.update", "contract", cid, before={k: cur[k] for k in cols}, after={k: v[k] for k in cols})
            else:
                cid = new_id()
                db.execute(f"INSERT INTO contracts (id, org_id, created_by, {', '.join(cols)}) VALUES (?,?,?{',?' * len(cols)})",
                           (cid, ctx.org_id, ctx.user_id, *[v[k] for k in cols]))
                audit.record(db, ctx, "contract.create", "contract", cid, after={k: v[k] for k in cols})
        except Exception as e:
            if "UNIQUE" in str(e):
                raise Conflict(msg("contract.name_taken")) from e
            raise
    return listing(db, ctx)


def link_customer(db: Database, ctx: Context, customer_id: str, contract_id: str | None) -> None:
    ctx.require("contracts.manage")
    c = db.one("SELECT contract_id FROM customers WHERE id=? AND org_id=?", (customer_id, ctx.org_id))
    if not c:
        raise NotFound(msg("contract.customer_not_found"))
    if contract_id is not None and not isinstance(contract_id, str):
        raise ValidationFailed(msg("contract.choose"))
    if contract_id and not db.one("SELECT 1 FROM contracts WHERE id=? AND org_id=?", (contract_id, ctx.org_id)):
        raise NotFound(msg("contract.not_found"))
    with db.transaction():
        db.execute("UPDATE customers SET contract_id=? WHERE id=?", (contract_id, customer_id))
        audit.record(db, ctx, "customer.contract", "customer", customer_id, before={"contract": c["contract_id"]},
                     after={"contract": contract_id})


def apply(db: Database, sid: str) -> None:
    """Sets the contract of the sale's customer on its lines (inside the caller's transaction).
    Lines with a discount someone typed by hand are left alone."""
    s = db.one("SELECT customer_id FROM sales WHERE id=?", (sid,))
    k = db.one("SELECT k.* FROM customers c JOIN contracts k ON k.id=c.contract_id AND k.is_active=1 WHERE c.id=?",
               (s["customer_id"],)) if s and s["customer_id"] else None
    db.execute("UPDATE sales SET contract_id=? WHERE id=?", (k["id"] if k else None, sid))
    for l in db.all("SELECT l.id, l.discount_bp, l.discount_amount, l.discount_source, l.discount_by, l.discount_approved_by,"
                    " i.is_imported FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.sale_id=?", (sid,)):
        if (l["discount_bp"] and l["discount_source"] != "contract") or l["discount_amount"]:
            continue                       # a typed percent or a typed EGP discount (update 1) stays
        bp = (k["discount_imported_bp"] if l["is_imported"] else k["discount_local_bp"]) if k else 0
        now = (bp, "contract" if bp else None, None, None)
        if now != (l["discount_bp"], l["discount_source"], l["discount_by"], l["discount_approved_by"]):     # not written again as it is
            db.execute("UPDATE sale_lines SET discount_bp=?, discount_source=?, discount_by=?, discount_approved_by=? WHERE id=?",
                       (*now, l["id"]))


TICKET_FIELDS = {"name": ("ticket_name", 80), "ref": ("ticket_ref", 40), "number": ("ticket_no", 40)}


def set_ticket(db: Database, ctx: Context, sid: str, data: dict) -> dict:
    """The ticket a contract sale is made on (hospital / company: name, id, number), all optional.
    On an open invoice by the cashier; on a completed one only by who manages contracts (a correction,
    audited). Only on a sale that carries a contract."""
    ctx.require("sales.create")
    if not isinstance(data, dict):
        raise ValidationFailed(msg("contract.claim_invalid"))
    vals = {}
    for key, (col, size) in TICKET_FIELDS.items():
        v = data.get(key)
        if isinstance(v, bool) or (v is not None and not isinstance(v, (str, int))):
            raise ValidationFailed(msg("contract.claim_invalid"))
        vals[col] = (str(v).strip()[:size] if v is not None else "") or None
    with db.transaction():
        s = db.one("SELECT id, status, contract_id, created_by, ticket_name, ticket_ref, ticket_no FROM sales"
                   " WHERE id=? AND org_id=?", (sid, ctx.org_id))
        if not s:
            raise NotFound(msg("sale.invoice_not_found"))
        if s["status"] == "voided":
            raise Conflict(msg("sale.invoice_void"))
        if s["status"] == "completed":
            ctx.require("contracts.manage")
        else:     # an open invoice is written by its own seller, or by someone with sales.totals, as every other
                  # draft change now is (Codex audit 4 P1-4)
            from .service import Sales
            Sales._may_edit(ctx, dict(s))
        if not s["contract_id"] and any(vals.values()):
            raise ValidationFailed(msg("contract.needs_contract_customer"), code="no_contract")
        before = {c: s[c] for c in vals}
        if before != vals:
            db.execute("UPDATE sales SET ticket_name=?, ticket_ref=?, ticket_no=? WHERE id=? AND org_id=?",
                       (vals["ticket_name"], vals["ticket_ref"], vals["ticket_no"], sid, ctx.org_id))
            audit.record(db, ctx, "sale.ticket", "sale", sid, before=before, after=vals)
    return vals


def _archive(db: Database, ctx: Context):
    """This pharmacy's E-Stock archive, read only, or None: through estock_archive.open_for, so another
    pharmacy in the same database reads nothing from it (#345 review)."""
    from ..core.errors import NotFound
    from ..dataimport import estock_history as eh
    if not eh.available(db):
        return None
    try:
        return eh._con(db, ctx)
    except NotFound:
        return None


def estock_history(db: Database, ctx: Context, contract_id: str, d1: date, d2: date) -> list[dict]:
    """E-Stock invoices of this contract's customers in the period, with their tickets, from the read-only
    archive next to the database (estock_archive.py). Empty when there is no archive. Never mixed into
    the program's totals: E-Stock history is shown apart."""
    customers = {r["id"]: r["name"] for r in db.all("SELECT id, name FROM customers WHERE org_id=? AND contract_id=?",
                                                    (ctx.org_id, contract_id))}
    con = _archive(db, ctx) if customers else None
    if con is None:
        return []
    with closing(con):
        have = {r[1].lower() for r in con.execute('PRAGMA table_info("e_Sales_header")')}
        if not {"sales_id", "customer_id", "insert_date"} <= have or not con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='map_customers'").fetchone():
            return []
        pick = lambda c: c if c in have else "NULL"   # noqa: E731 - a column E-Stock may not have
        from .estock_returns import _ident as idn          # E-Stock ids as ids: 1 = 1.0 (Codex on #381)
        ids = {idn(r["estock_id"]): r["program_id"] for r in con.execute("SELECT estock_id, program_id FROM map_customers")
               if r["program_id"] in customers}
        if not ids:
            return []
        out = []
        q = (f'SELECT sales_id, customer_id, insert_date, {pick("bill_number")} bill_number, {pick("total_bill_net")} total,'
             f' {pick("ticket_name")} ticket_name, {pick("ticket_id")} ticket_ref, {pick("ticket_num")} ticket_no'
             f' FROM "e_Sales_header" WHERE substr(insert_date, 1, 10) BETWEEN ? AND ? ORDER BY insert_date')
        for r in con.execute(q, (d1.isoformat(), d2.isoformat())):
            if idn(r["customer_id"]) not in ids:
                continue
            try:
                total = int((Decimal(r["total"] or "0") * 100).quantize(Decimal(1), ROUND_HALF_UP))
            except InvalidOperation:
                total = None
            out.append({"estock_sales_id": r["sales_id"], "bill_number": r["bill_number"], "day": (r["insert_date"] or "")[:10],
                        "customer": customers[ids[idn(r["customer_id"])]], "total": total,
                        "ticket_name": r["ticket_name"], "ticket_ref": r["ticket_ref"], "ticket_no": r["ticket_no"]})
        return out


def report(db: Database, ctx: Context, contract_id: str, date_from: str, date_to: str) -> dict:
    """Invoices of a contract's customers in a period (for settling with the company), with their tickets;
    `estock` = the same customers' invoices from E-Stock's archive, apart from the program's totals."""
    from .service import local_day_bounds
    ctx.require("sales.totals")
    k = db.one("SELECT * FROM contracts WHERE id=? AND org_id=?", (contract_id, ctx.org_id))
    if not k:
        raise NotFound(msg("contract.not_found"))
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed(msg("sale.period_required"))
    rows = [dict(r) for r in db.all(
        "SELECT s.id, s.sale_no, s.completed_at, s.total, s.discount_total, s.returned_total, s.on_credit, c.name customer,"
        " s.ticket_name, s.ticket_ref, s.ticket_no"
        " FROM sales s JOIN customers c ON c.id=s.customer_id WHERE s.org_id=? AND s.contract_id=? AND s.status='completed'"
        " AND s.completed_at>=? AND s.completed_at<? ORDER BY s.completed_at",
        (ctx.org_id, contract_id, local_day_bounds(d1)[0], local_day_bounds(d2)[1]))]
    keys = ("total", "discount_total", "returned_total", "on_credit")
    return {"contract": dict(k), "from": d1.isoformat(), "to": d2.isoformat(), "rows": rows,
            "totals": {x: sum(r[x] or 0 for r in rows) for x in keys},
            "estock": estock_history(db, ctx, contract_id, d1, d2)}


def _egp(d: Decimal) -> str:
    return str(d.quantize(Decimal("0.01"), ROUND_HALF_UP))


def _dec(v) -> Decimal | None:
    try:
        d = Decimal(str(v).strip()) if v not in (None, "") else None
    except InvalidOperation:
        return None
    return d if d is not None and d.is_finite() else None


def claim(db: Database, ctx: Context, contract_id: str, date_from: str, date_to: str) -> dict:
    """One claim for a period that spans E-Stock and the program (owner 18/11: Hikma, November = E-Stock
    from the 1st to the launch + the program to the 30th): every invoice line of the contract's customers,
    net of what came back, with its ticket, store, sale value and (with costs.read) its cost, from both
    sources, in one list, plus totals per customer and store. The claim's own rule (cost + half the margin
    for the pharmacy store, half the margin for the hospital's store) is applied by whoever makes the claim
    from these figures; this only gathers them, each line marked with its source.

    E-Stock line values come from its archive: sale = total_sell (else amount x sell_price - disc_money), less its share of
    a discount on the whole invoice, minus what came back at the money E-Stock kept for it; cost = what stayed x buy_price. To be checked once against
    E-Stock's own «مبيعات أصناف عميل» report in the rehearsal before a real claim."""
    from .service import _local_date, line_fixed, local_day_bounds, outstanding_value, returns_history
    ctx.require("sales.totals")
    show_cost = ctx.can("costs.read")
    k = db.one("SELECT * FROM contracts WHERE id=? AND org_id=?", (contract_id, ctx.org_id))
    if not k:
        raise NotFound(msg("contract.not_found"))
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed(msg("sale.period_required"))
    lines: list[dict] = []
    # the program: completed sales of this contract, each line at what the customer kept (outstanding_value)
    sales = {r["id"]: dict(r) for r in db.all(
        "SELECT s.id, s.sale_no, s.completed_at, s.ticket_name, s.ticket_ref, s.ticket_no, c.id customer_id, c.name customer"
        " FROM sales s JOIN customers c ON c.id=s.customer_id WHERE s.org_id=? AND s.contract_id=?"
        " AND s.status='completed' AND s.completed_at>=? AND s.completed_at<?",
        (ctx.org_id, contract_id, local_day_bounds(d1)[0], local_day_bounds(d2)[1]))}
    history = returns_history(db, ctx.org_id, list(sales)) if sales else {}
    for l in db.all("SELECT l.id, l.sale_id, l.discount_bp, l.discount_amount, l.invoice_share, l.line_total, i.code, coalesce(i.name_en, i.name_ar) name"
                    " FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.org_id=? AND l.sale_id IN"
                    f" ({','.join('?' * len(sales)) or 'NULL'}) ORDER BY l.sale_id, l.line_no", (ctx.org_id, *sales)):
        allocs = [dict(a) for a in db.all(       # scoped through the parent line (allocations have no org_id)
            "SELECT a.id, a.rowid rid, a.qty_base, a.returned_qty, a.unit_price, a.unit_cost, a.pack_price, a.pack_size"
            " FROM sale_allocations a JOIN sale_lines pl ON pl.id=a.sale_line_id"
            " WHERE a.sale_line_id=? AND pl.org_id=?", (l["id"], ctx.org_id))]
        kept = {a["id"]: a["qty_base"] - a["returned_qty"] for a in allocs}
        if not sum(kept.values()):
            continue
        s = sales[l["sale_id"]]
        cost = sum((Decimal(a["unit_cost"]) * kept[a["id"]] for a in allocs if a["unit_cost"] is not None), Decimal(0))
        sale = Decimal(outstanding_value(allocs, kept, l["discount_bp"], l["line_total"], l["id"],
                                         history.get(l["sale_id"], []), fixed=line_fixed(l))) / 100
        # the local day, as the period filter counts it (completed_at is UTC)
        row = {"source": "program", "day": _local_date(s["completed_at"]).isoformat(), "invoice": str(s["sale_no"]),
               "customer_id": s["customer_id"], "customer": s["customer"], "ticket_name": s["ticket_name"], "ticket_ref": s["ticket_ref"],
               "ticket_no": s["ticket_no"], "store": "الصيدلية", "item_code": l["code"], "item": l["name"],
               "qty": str(sum(kept.values())), "qty_unit": "base", "sale": _egp(sale), "_sale": sale}
        if show_cost:
            known = all(a["unit_cost"] is not None for a in allocs)
            row["cost"], row["_cost"] = (_egp(cost), cost) if known else (None, None)
        lines.append(row)
    lines += _estock_claim_lines(db, ctx, contract_id, d1, d2, show_cost)
    lines.sort(key=lambda r: (r["day"], r["source"], r["invoice"]))
    # per customer (by id: two customers may share a name) and store; exact values summed, rounded once
    totals: dict = {}
    for r in lines:
        c = totals.setdefault(r["customer_id"], {"name": r["customer"], "stores": {}})
        t = c["stores"].setdefault(r["store"], {"lines": 0, "sale": Decimal(0), "cost": Decimal(0), "cost_unknown": 0})
        t["lines"] += 1
        t["sale"] += r.pop("_sale")
        cost = r.pop("_cost", None)
        if show_cost:
            if cost is None:
                t["cost_unknown"] += 1
            else:
                t["cost"] += cost
    for c in totals.values():
        for t in c["stores"].values():
            t["sale"] = _egp(t["sale"])
            if show_cost:
                t["cost"] = _egp(t["cost"])
            else:
                t.pop("cost")
                t.pop("cost_unknown")
    return {"contract": dict(k), "from": d1.isoformat(), "to": d2.isoformat(), "lines": lines, "totals": totals,
            "sources": sorted({r["source"] for r in lines}), "show_cost": show_cost}


def _store_label(name) -> str:
    """E-Stock's pharmacy store and the program's stock are the same shelf: one name in the totals
    (spelling forms ة/ه and spaces do not matter); the hospital's store keeps its own name."""
    from ..catalog.normalize import normalize_text
    key = lambda v: normalize_text(str(v or "")).replace(" ", "")   # noqa: E731
    return "الصيدلية" if key(name) == key("الصيدلية") else str(name or "")


def _estock_claim_lines(db: Database, ctx: Context, contract_id: str, d1: date, d2: date, show_cost: bool) -> list[dict]:
    from ..dataimport.estock_history import _Arch
    from ..dataimport.estock_units import COLUMNS, SoldUnits, as_text
    customers = {r["id"]: r["name"] for r in db.all("SELECT id, name FROM customers WHERE org_id=? AND contract_id=?",
                                                    (ctx.org_id, contract_id))}
    con = _archive(db, ctx) if customers else None
    if con is None:
        return []
    out = []
    with closing(con):
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # the local lines only: Sales_details, else this branch's rows of the Branches_ mirror (#345 review)
        lt, lwhere, lparams = _Arch(con).lines() if "e_Sales_header" in tables else ("", "", ())
        if not {"e_Sales_header", f"e_{lt}", "map_customers"} <= tables:
            return []
        ids = {r["estock_id"]: r["program_id"] for r in con.execute("SELECT estock_id, program_id FROM map_customers")
               if r["program_id"] in customers}
        if not ids:
            return []
        cols = lambda t: {r[1].lower(): r[1] for r in con.execute(f'PRAGMA table_info("{t}")')}   # noqa: E731
        hc, lc = cols("e_Sales_header"), cols(f"e_{lt}")
        pc = cols("e_Products") if "e_Products" in tables else {}
        sc = cols("e_Stores") if "e_Stores" in tables else {}
        h = lambda c: f'h."{hc[c]}"' if c in hc else "NULL"   # noqa: E731 - E-Stock columns may be missing
        ln = lambda c: f'l."{lc[c]}"' if c in lc else "NULL"  # noqa: E731
        stores = {r[0]: r[1] for r in con.execute(
            f'SELECT "{sc["store_id"]}", coalesce("{sc.get("store_name_ar", sc["store_id"])}", "{sc["store_id"]}") FROM "e_Stores"')} \
            if "store_id" in sc else {}
        prods = {r[0]: (r[1], r[2]) for r in con.execute(
            f'SELECT "{pc["product_id"]}", "{pc.get("product_code", pc["product_id"])}",'
            f' coalesce("{pc.get("product_name_en", pc["product_id"])}", "{pc.get("product_name_ar", pc["product_id"])}")'
            f' FROM "e_Products"')} if "product_id" in pc else {}
        from . import estock_returns as er
        idn = er._ident                       # E-Stock ids as ids: 1 = 1.0 (Codex on #340/#381), as the old-invoice return
        ids = {idn(k): v for k, v in ids.items()}
        heads = {}
        for r in con.execute(f"SELECT {h('sales_id')} sid, {h('bill_number')} bill, {h('insert_date')} at,"
                             f" {h('customer_id')} cust, {h('store_id')} store, {h('ticket_name')} tname,"
                             f" {', '.join(f'{h(c)} {c}' for c in er.HEAD_PAID)},"
                             f" {h('ticket_id')} tref, {h('ticket_num')} tno FROM \"e_Sales_header\" h"
                             f" WHERE substr({h('insert_date')}, 1, 10) BETWEEN ? AND ?", (d1.isoformat(), d2.isoformat())):
            if idn(r["cust"]) in ids:
                heads[idn(r["sid"])] = dict(r, cust=idn(r["cust"]))
        found = []
        if heads:
            for r in con.execute(f"SELECT {ln('sales_id')} lsid, {ln('total_sell')} ts, {ln('disc_money')} dm, {ln('details_id')} did,"
                                 f" {', '.join(f'{ln(c)} {c}' for c in COLUMNS)}"
                                 f' FROM "e_{lt}" l WHERE 1=1{lwhere}', lparams):
                hd = heads.get(idn(r["lsid"]))
                if hd:
                    found.append({**hd, **dict(r)})
        # what E-Stock itself took back, by the line and by its return documents, as the old-invoice return counts it
        # (Codex on #381): in boxes, since a box back from 24 sachets sold is all of them
        docs: dict[str, list] = {}
        if "e_Back_Sales_details" in tables and found:
            bc = cols("e_Back_Sales_details")
            if {"sales_id", "product_id", "back_amount"} <= set(bc):
                sids, bcol = {idn(r["sid"]) for r in found}, lambda c: f'"{bc[c]}"' if c in bc else "NULL"
                for b in con.execute(f"SELECT {bcol('sales_id')} sid, {', '.join(f'{bcol(c)} {c}' for c in COLUMNS)}"
                                     ' FROM "e_Back_Sales_details"'):
                    if idn(b["sid"]) in sids:
                        docs.setdefault(idn(b["sid"]), []).append(b)
        item_map = {idn(r["estock_id"]): r["program_id"] for r in con.execute("SELECT estock_id, program_id FROM map_items")} \
            if "map_items" in tables else {}
        units = SoldUnits(_Arch(con), only={r["product_id"] for r in found}) if found else None
        if units:
            units.cards_now(er.program_packs(db, ctx.org_id, item_map))        # as the return of an old invoice reads them
        of: dict[str, list] = {}
        for r in found:
            of.setdefault(idn(r["sid"]), []).append(r)
        for sid, rows in of.items():
            for r, old in zip(rows, units.invoice(rows, docs.get(sid, []))):
                r["old"] = old
            # a discount given on the whole invoice stands in its head alone: each line carries its share of it, as a line of
            # the program's own invoice does, and what came back of it comes off at the same
            own = [{"total_sell": r["ts"], "disc_money": r["dm"], "amount": r["amount"], "sell_price": r["sell_price"]} for r in rows]
            shared = er._nets(rows[0], own)
            if shared != er._nets({}, own):
                for r, net in zip(rows, shared):
                    r["paid"] = Decimal(net) / 100
        # returns the program made on these old invoices (estock_returns, audit records): base units and refunds
        packs = {r["id"]: r["pack_size"] or 1 for r in db.all(
            f"SELECT id, pack_size FROM items WHERE org_id=? AND id IN ({','.join('?' * len(item_map)) or 'NULL'})",
            (ctx.org_id, *item_map.values()))}
        program = {sid: er._program_history(db, ctx, sid) for sid in of}
        for r in found:
            # the line in the unit it was sold in: what E-Stock took back is in boxes, the program's returns in base units
            old, key, pack = r["old"], idn(r["did"]), packs.get(item_map.get(idn(r["product_id"])), 1)
            in_sold = lambda boxes: Decimal((boxes * old.per_box).numerator) / (boxes * old.per_box).denominator   # noqa: E731
            amt, line_back, take = _dec(r["amount"]) or Decimal(0), in_sold(old.back), in_sold(old.more)
            hist = program[idn(r["sid"])]
            given_back = Fraction(sum(er.returned_units(hh, key, old.per_box) for hh in hist), pack)
            prefund = sum(int((hh.get("line_refunds") or {}).get(key, 0)) for hh in hist)
            sp, bp, ts, dm, bpr = (_dec(r[x]) for x in ("sell_price", "buy_price", "ts", "dm", "back_price"))
            left = old.sold - old.back - old.more - given_back                     # exact: thirds of a box add up to it
            if left <= 0:
                continue
            gross = ts if ts is not None else amt * (sp or 0) - (dm or 0)
            gross = r.get("paid", gross)
            # a returned pack comes off at what it was charged (Codex on #340/#381): the line's own return at its
            # back_price when E-Stock kept one, else, and for a return kept only in the return documents, at the
            # line's net price per pack (its discount included); the program's own returns by their exact refund.
            # E-Stock's return documents keep in back_price the money of all that came back (estock_units); whether the
            # line's own is that too, or for one, is not checked yet: the one nearer to what was charged is taken
            net_unit = gross / amt if amt else Decimal(0)
            charged, given, q = line_back * net_unit, bpr or Decimal(0), _dec(r["back_amount"]) or Decimal(0)
            if given > 0 and q > 0 and "paid" not in r:
                charged = min(given, given * q, key=lambda v, near=charged: abs(v - near))
            sale = gross - charged - take * net_unit - Decimal(prefund) / 100
            code, name = prods.get(r["product_id"], (r["product_id"], None))
            row = {"source": "estock", "day": (r["at"] or "")[:10], "invoice": r["bill"] or r["sid"],
                   "customer_id": ids[r["cust"]], "customer": customers[ids[r["cust"]]], "ticket_name": r["tname"], "ticket_ref": r["tref"],
                   "ticket_no": r["tno"], "store": _store_label(stores.get(r["store"], r["store"])), "item_code": code,
                   "item": name,
                   "qty": as_text(left * old.per_box, 3), "qty_unit": "estock", "sale": _egp(sale), "_sale": sale}
            if show_cost:
                # a negative E-Stock buy price is invalid (the import leaves it unknown): an unknown cost here too
                exact = in_sold(left) * bp if bp is not None and bp >= 0 else None
                row["cost"], row["_cost"] = (_egp(exact) if exact is not None else None), exact
            out.append(row)
    return out

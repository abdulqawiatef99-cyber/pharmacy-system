"""Two cards of one item made one card. Built switched off (`on`): nothing below changes a thing until the owner opens it.

The card that stays (`kept`) gets what is on the shelf, the barcodes, the codes and the spellings of the card that goes (`gone`).
The card that goes is stopped, and its code, its label and its name go on finding the item: they answer with the card that stayed.
The ledger and the old invoices are never rewritten: every lot moves by two movements («تحويل صادر» from one card, «تحويل وارد» to
the other) at the cost and the price it has, and an old sale stays on the card it was made on; the plan reads both as one item.
When the cost of each box is kept («التكلفة: كل علبة بخصمها»), every arrival of a lot moves by itself, at its own cost.
What two cards say differently (strength, shape, maker, pack, the marks of a prescription) stops it: a wrong merge puts one drug
under another's name. One press takes it all back: what is still on the shelf of the moved lots returns to its own card."""
from __future__ import annotations

import json
from decimal import Decimal
from fractions import Fraction

from ..core import audit
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.permissions import Context
from ..db import Database, new_id
from . import matching
from .normalize import FORM_GROUP, ingredient_key, normalize_text, parse_name, strength_norm

KEY = "item_merge"
REF = "item_merge"                       # the ref_type of the movements (layers.MERGE)
RIGHTS = ("items.price", "items.write", "inventory.adjust")
LIKELY = 0.9                             # how close two names are before one card offers the other
# what points at a card and is not history: (table, the columns that name one row of it)
POINTERS = (("item_barcodes", ("barcode",)), ("supplier_item_codes", ("supplier_id", "code")), ("item_aliases", ("id",)),
            ("supplier_list_lines", ("id",)), ("customer_refills", ("id",)))


def allowed(ctx: Context) -> None:
    for right in RIGHTS:
        ctx.require(right)


def on(db: Database, org_id: str) -> bool:
    row = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    return bool(row) and row["value"] == "1"


def set_on(db: Database, ctx: Context, body) -> dict:
    ctx.require("settings.manage")
    if not isinstance(body, dict) or not isinstance(body.get("on"), bool):
        raise ValidationFailed("اختر مفتوح أو مقفول", code="invalid")
    with db.transaction():
        audit.record(db, ctx, "settings.item_merge", "organization", ctx.org_id, before={"on": on(db, ctx.org_id)}, after={"on": body["on"]})
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                   (ctx.org_id, KEY, "1" if body["on"] else "0"))
    return {"on": on(db, ctx.org_id)}


# ------------------------------------------------------------------ the card that stayed, wherever the other is asked for
def _table(db: Database) -> bool:
    """0091 applied? A database is upgraded while the program runs, and the old program's move writes one that is older."""
    return db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_merges'") is not None


def pairs(db: Database, org_id: str) -> dict[str, str]:
    """{the card that went: the card that stayed}, the merges that stand."""
    if not _table(db):
        return {}
    return {r["gone_id"]: r["kept_id"] for r in db.all("SELECT gone_id, kept_id FROM item_merges WHERE org_id=? AND undone_at IS NULL", (org_id,))}


def follow(db: Database, org_id: str, rows: list[dict]) -> list[dict]:
    """The rows a search found, a card that went replaced by the one that stayed (`asked`: the code that was asked for)."""
    if all(r["status"] == "active" for r in rows):
        return rows
    into, out = pairs(db, org_id), {}
    for r in rows:
        if r["id"] in into:
            r = {**dict(db.one("SELECT * FROM items WHERE id=? AND org_id=?", (into[r["id"]], org_id))), "asked": r["code"]}
        out.setdefault(r["id"], r)
    return list(out.values())


def by_old_name(db: Database, org_id: str, q: str) -> list[dict]:
    """The cards that stayed, found by the name of the one that went: every word typed begins a word of it, so he named it."""
    words = normalize_text(q).split()
    if not words or not _table(db):
        return []
    rows = db.all("SELECT m.kept_id, coalesce(g.name_norm,'')||' '||coalesce(g.name_ar_norm,'') names FROM item_merges m JOIN items g ON g.id=m.gone_id AND g.org_id=m.org_id"
                  " WHERE m.org_id=? AND m.undone_at IS NULL", (org_id,))
    ids = dict.fromkeys(r["kept_id"] for r in rows if all(f" {w}" in f" {r['names']}" for w in words))
    stayed = (db.one("SELECT * FROM items WHERE id=? AND org_id=? AND status='active'", (i, org_id)) for i in ids)          # stopped since: nobody is offered it
    return [dict(r) for r in stayed if r]


# ------------------------------------------------------------------ the two cards beside each other
def _item(db: Database, ctx: Context, item_id):
    it = db.one("SELECT * FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id)) if isinstance(item_id, str) else None
    if not it or (it["hidden"] and not ctx.can("items.hidden")):
        raise NotFound("الصنف غير موجود")
    return it


def _says(it) -> dict[str, set]:
    """What a card says it is: its active ingredient, and every strength, size, kind, shape and maker written on it."""
    read = [parse_name(n) for n in (it["name_en"], it["name_ar"]) if n]
    return {"المادة الفعالة مختلفة": {ingredient_key(it["active_ingredient"])} - {None},
            "التركيز مختلف": {strength_norm(it["strength"]), *(p.strength for p in read)} - {None},
            "الحجم مختلف": {p.content for p in read} - {None},                   # the tube of 15 grams and the one of 30 are counted alike, one box each
            "نوعه مختلف": {" ".join(sorted(p.modifiers)) or "العادي" for p in read},           # «SR», «فورت», «بلس»: another medicine of the brand
            "الرقم في الاسم مختلف": {n for p in read for n in matching._numbers(p)},            # B6 and B12
            # «tab» is written for a capsule; the cream, the ointment and the gel of one brand are three boxes
            "الشكل مختلف": {f if FORM_GROUP.get(f) == "topical" else FORM_GROUP.get(f, f) for f in (it["dosage_form"], *(p.form for p in read)) if f},
            "الشركة مختلفة": {normalize_text(it["manufacturer"])} - {"", "غير معرفه", "غير معروف", "unknown"},
            "العدد في الاسم مختلف": {p.pack_count for p in read} - {None}}


def _lots(db: Database, org_id: str, item_id: str) -> list:
    return db.all("SELECT sb.branch_id, sb.batch_key, sb.qty, b.batch_no, b.expiry_date, b.expiry_precision, b.public_price, coalesce(b.owner,'pharmacy') owner,"
                  " EXISTS (SELECT 1 FROM recall_matches r WHERE r.org_id=sb.org_id AND r.batch_id=b.id AND r.status<>'not_ours') recalled"
                  " FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'') AND b.org_id=sb.org_id"
                  " WHERE sb.org_id=? AND sb.item_id=? AND sb.qty<>0 ORDER BY sb.branch_id, b.expiry_date, sb.batch_key", (org_id, item_id))


def _loose_price(it) -> int | None:
    """The price of the units that belong to no lot."""
    return it["untracked_public_price"] if it["untracked_public_price"] is not None else it["public_price"]


def _egp(p: int | None) -> str:
    return "من غير سعر" if p is None else f"{p // 100:,}.{p % 100:02d}"


def _not_finished(db: Database, org_id: str, it, lots: list) -> list[str]:
    """A lot under a recall, and boxes set aside for their supplier, stay where they are until they are finished: on another card the
    till would sell the one, and the register would point at a lot that is empty."""
    out, name = [], it["name_ar"] or it["name_en"]
    if any(r["recalled"] for r in lots):
        out.append(f"«{name}» عليه تشغيلة مسحوبة: خلّصها الأول")
    if db.one("SELECT 1 FROM expired_register r LEFT JOIN expired_requests q ON q.id=r.request_id AND q.org_id=r.org_id WHERE r.org_id=? AND r.item_id=?"
              " AND r.batch_id IN (SELECT value FROM json_each(?)) AND r.undone_at IS NULL AND q.closed_at IS NULL LIMIT 1",
              (org_id, it["id"], json.dumps([r["batch_key"] for r in lots]))):
        out.append(f"«{name}» له علب منتهية مركونة للمورد: خلّص مرتجعها الأول")
    return out


def _counting(db: Database, org_id: str) -> list[str]:
    return ["فيه جرد مفتوح: اقفله الأول"] if db.one("SELECT 1 FROM count_sessions WHERE org_id=? AND status='open' LIMIT 1", (org_id,)) else []


def _stays(db: Database, org_id: str, kept, gone, lots: list) -> list[str]:
    """What keeps the units of the card that goes where they are, asked whenever they are to move: by the merge, and when the boxes of an old sale are
    brought after it. Units with no number and no date stand on the other card at that card's own price (`_lot_on_kept`): with another price they stay."""
    out, name = _counting(db, org_id), gone["name_ar"] or gone["name_en"]
    if any(r["qty"] < 0 for r in lots):
        out.append(f"رصيد «{name}» بالسالب: اعمله جرد الأول")
    if any(r["owner"] != "pharmacy" for r in lots):
        out.append(f"«{name}» له رصيد في مخزن المستشفى")
    prices = dict.fromkeys(_loose_price(gone) if r["public_price"] is None else r["public_price"] for r in lots if not r["batch_no"] and not r["expiry_date"])
    return out + _not_finished(db, org_id, gone, lots) + [
        f"رصيده من غير تشغيلة بسعر {_egp(price)} والتاني بسعر {_egp(_loose_price(kept))}: وحّد السعر الأول" for price in prices if price != _loose_price(kept)]


def _why_not(db: Database, ctx: Context, kept, gone) -> list[str]:
    """What stops it, in his words. Empty when the two cards can be one."""
    org, why, name = ctx.org_id, [], lambda it: it["name_ar"] or it["name_en"]
    if kept["id"] == gone["id"]:
        return ["اختار صنف تاني غير الصنف ده"]
    for it in (kept, gone):
        if it["status"] != "active":
            why.append(f"«{name(it)}» موقوف أو اتدمج قبل كده")
    if kept["is_service"] or gone["is_service"]:
        why.append("الخدمة مابتتدمجش")
    if (kept["pack_size"], kept["base_unit_name"]) != (gone["pack_size"], gone["base_unit_name"]):
        why.append(f"العلبة هنا {kept['pack_size']} {kept['base_unit_name']} وهناك {gone['pack_size']} {gone['base_unit_name']}: اظبط العبوة الأول من «صحّح العبوة»")
    a, b = _says(kept), _says(gone)
    for what in a:
        if a[what] and b[what] and not a[what] & b[what] and what != "العدد في الاسم مختلف":
            why.append(f"{what}: دول صنفين. ولو واحد منهم مكتوب غلط، صحّح بطاقته الأول")
    for flag, words in (("misuse_risk", "علامة سوء الاستخدام"), ("rx_required", "علامة الروشتة")):
        if bool(kept[flag]) != bool(gone[flag]):
            why.append(f"{words} على واحد منهم بس: وحّدها الأول من البطاقتين")
    if _table(db) and db.one("SELECT 1 FROM item_merges WHERE org_id=? AND kept_id=? AND undone_at IS NULL", (org, gone["id"])):
        why.append(f"«{name(gone)}» مدموج فيه صنف قبل كده: خليه هو اللي يفضل، أو رجّع الدمج القديم الأول")
    draft = db.one("SELECT p.invoice_no FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
                   " WHERE l.org_id=? AND l.item_id=? AND p.status='draft' LIMIT 1", (org, gone["id"]))
    if draft:
        why.append(f"«{name(gone)}» على فاتورة شراء لسه مفتوحة{' رقم ' + draft['invoice_no'] if draft['invoice_no'] else ''}: اعتمدها أو الغيها الأول")
    return why + _stays(db, org, kept, gone, _lots(db, org, gone["id"]))


def _mind(kept, gone, bought: dict) -> list[str]:
    """What he looks at before he presses; it stops nothing."""
    out, a, b = [], _says(kept), _says(gone)
    for what in a:
        if a[what] and b[what] and a[what] != b[what] and (a[what] & b[what] or what == "العدد في الاسم مختلف"):
            said = " و".join(str(x) for x in sorted(a[what] | b[what], key=str))
            out.append(f"{what} ({said}): بص على العلبتين" if what == "العدد في الاسم مختلف" else f"مكتوب بطريقتين ({said}): بص على العلبتين")
    if kept["public_price"] != gone["public_price"]:
        out.append("السعر مختلف: العلب اللي هتتنقل هتفضل بسعرها لحد ما تخلص")
    if (bought[gone["id"]] or "") > (bought[kept["id"]] or ""):
        out.append("آخر شراء كان على الصنف التاني: الأحسن تفتح بطاقته هو وتدمج ده فيه، عشان تاريخ الموردين يفضل قدامك")
    return out


def likely(db: Database, ctx: Context, item_id) -> dict:
    """The cards that look like this one: the same name in either writing, and nothing in it that says another box."""
    allowed(ctx)
    it, best = _item(db, ctx, item_id), {}
    for n in (it["name_en"], it["name_ar"]):
        for c in matching.fuzzy_candidates(db, ctx.org_id, n, limit=6) if n else ():
            if c.item_id != it["id"] and c.score >= LIKELY and not c.reasons:
                best[c.item_id] = max(c.score, best.get(c.item_id, 0))
    rows = [_item(db, ctx, i) for i in sorted(best, key=lambda i: -best[i])[:4]] if on(db, ctx.org_id) else []
    return {"likely": [{k: r[k] for k in ("id", "code", "name_en", "name_ar", "pack_size", "base_unit_name")} for r in rows if r["status"] == "active"]}


def look(db: Database, ctx: Context, kept_id, gone_id) -> dict:
    """The two cards beside each other, what would move, and what stops it. Changes nothing."""
    allowed(ctx)
    if not on(db, ctx.org_id):
        raise Conflict("دمج الأصناف مقفول. صاحب الصيدلية بيفتحه من الإعدادات", code="merge_off")
    kept, gone = _item(db, ctx, kept_id), _item(db, ctx, gone_id)
    lots = _lots(db, ctx.org_id, gone["id"])
    bought = {it["id"]: db.one("SELECT max(p.approved_at) t FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
                               " WHERE l.org_id=? AND l.item_id=? AND p.status='approved'", (ctx.org_id, it["id"]))["t"] for it in (kept, gone)}
    card = lambda it, rows: {**{k: it[k] for k in ("id", "code", "name_en", "name_ar", "public_price", "pack_size", "base_unit_name")},      # noqa: E731
                             "stock": sum(r["qty"] for r in rows), "bought": bought[it["id"]]}
    why = _why_not(db, ctx, kept, gone)
    return {"kept": card(kept, _lots(db, ctx.org_id, kept["id"])), "gone": card(gone, lots), "why_not": why, "mind": [] if why else _mind(kept, gone, bought),
            "units": sum(r["qty"] for r in lots), "barcodes": db.one("SELECT count(*) n FROM item_barcodes WHERE org_id=? AND item_id=?", (ctx.org_id, gone["id"]))["n"]}


# ------------------------------------------------------------------ one press, and back
def _lot_on_kept(db: Database, ctx: Context, kept, gone, lot) -> str | None:
    """The kept card's lot with this number, this date and this price, made when it has none: a box keeps the price it was sold at."""
    from ..inventory import service as inv
    if not lot["batch_key"] or (not lot["batch_no"] and not lot["expiry_date"]):
        return None
    price = lot["public_price"] if lot["public_price"] is not None else gone["public_price"]
    rows = db.all("SELECT id, public_price FROM batches WHERE org_id=? AND item_id=? AND batch_no=? AND expiry_date IS ? AND coalesce(owner,'pharmacy')='pharmacy'"
                  " ORDER BY price_variant, rowid", (ctx.org_id, kept["id"], lot["batch_no"], lot["expiry_date"]))
    for r in rows:
        if (r["public_price"] if r["public_price"] is not None else kept["public_price"]) == price:
            return r["id"]
    follows = lot["public_price"] is None and price == kept["public_price"] and not rows            # it follows the card's price, as before
    return inv.get_or_create_batch(db, ctx, kept["id"], lot["batch_no"], lot["expiry_date"], lot["expiry_precision"], public_price=None if follows else price)


def _move(db: Database, ctx: Context, run: str, src: str, dst: str, branch: str, src_lot: str, dst_lot: str, qty: int, cost: str | None) -> None:
    """Units of one lot from one card to the other, at their cost: each card's average is weighed again, so the shelf is worth the same.
    While the cost of each box is read, the average is the ledger's own work and is what the boxes on the card cost."""
    from ..inventory import layers, service as inv
    average, kept = Decimal(cost) if cost is not None else None, layers.state(db, ctx.org_id)
    moves = [(qty, average, None)] if kept == layers.OFF else layers.parts(db, ctx.org_id, branch, src, src_lot or None, qty, run)
    for n, own, basis in moves:
        for item, lot, delta, kind in ((src, src_lot, -n, "transfer_out"), (dst, dst_lot, n, "transfer_in")):
            held = inv._item_qty(db, ctx.org_id, branch, item)
            inv.post_movement(db, ctx, item_id=item, qty_delta=delta, movement_type=kind, batch_id=lot or None, unit_cost=own, ref_type=REF, ref_id=run,
                              ref_line_id=basis, branch_id=branch, note="دمج صنفين")
            # with each box at its own cost the ledger did it; but where nothing with a cost is left it leaves the average, and the card had none
            if average is not None and (kept != layers.ON or (delta < 0 and layers.mean(db, ctx.org_id, branch, item) is None)):
                inv._update_avg_cost(db, ctx.org_id, branch, item, held, delta, average)


def _bring(db: Database, ctx: Context, run: str, kept, gone, lots: list) -> list:
    """The gone card's units onto the kept one, lot by lot; what undo needs to take them back."""
    done = []
    for lot in lots:
        c = db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?", (ctx.org_id, lot["branch_id"], gone["id"]))
        done.append([lot["branch_id"], lot["batch_key"], _lot_on_kept(db, ctx, kept, gone, lot) or "", lot["qty"], c["avg_cost"] if c else None])
        _move(db, ctx, run, gone["id"], kept["id"], *done[-1])
    from ..recalls.service import Recalls
    Recalls(db).match_new_batches(ctx)                      # as when boxes are bought: a lot that is new on this card may be in an old notice
    return done


def merge(db: Database, ctx: Context, kept_id, gone_id, units) -> dict:
    """`units`: what the screen said would move; another number means the shelf changed since, and he looks again."""
    run, moved = new_id(), {"names": []}
    with db.transaction():
        seen = look(db, ctx, kept_id, gone_id)
        kept, gone = _item(db, ctx, kept_id), _item(db, ctx, gone_id)
        moved["pack"] = kept["pack_size"]                       # the same on both (`_why_not`): what a unit below is a part of
        if seen["why_not"]:
            raise Conflict("مايتدمجوش: " + "، و".join(seen["why_not"]), code="merge_refused")
        if units != seen["units"]:
            raise Conflict("الرصيد اتغيّر من ساعة ما ظهر. بص على الصنفين تاني", code="merge_changed")
        moved["lots"] = _bring(db, ctx, run, kept, gone, _lots(db, ctx.org_id, gone["id"]))
        for table, key in POINTERS:
            rows = db.all(f"SELECT {', '.join(key)} FROM {table} WHERE org_id=? AND item_id=?"
                          + (" AND customer_id NOT IN (SELECT customer_id FROM customer_refills WHERE org_id=? AND item_id=?)" if table == "customer_refills" else ""),
                          (ctx.org_id, gone["id"], *((ctx.org_id, kept["id"]) if table == "customer_refills" else ())))
            moved[table] = [list(r) for r in rows]
            _point(db, ctx.org_id, table, key, moved[table], gone["id"], kept["id"])
        for n in (gone["name_en"], gone["name_ar"]):               # an invoice that writes the old card's name finds the item
            norm = normalize_text(n)
            if norm and not db.one("SELECT 1 FROM item_aliases WHERE org_id=? AND supplier_key='' AND alias_norm=?", (ctx.org_id, norm)):
                moved["names"].append(new_id())
                db.execute("INSERT INTO item_aliases (id, org_id, item_id, supplier_key, alias_norm, alias_raw, source, created_by) VALUES (?,?,?,'',?,?,'manual',?)",
                           (moved["names"][-1], ctx.org_id, kept["id"], norm, n, ctx.user_id))
        if gone["shortage_at"] and not kept["shortage_at"]:
            db.execute("UPDATE items SET shortage_at=?, shortage_by=? WHERE id=? AND org_id=?", (gone["shortage_at"], gone["shortage_by"], kept["id"], ctx.org_id))
        db.execute("UPDATE items SET status='inactive' WHERE id=? AND org_id=?", (gone["id"], ctx.org_id))
        db.execute("INSERT INTO item_merges (id, org_id, gone_id, kept_id, moved, created_by) VALUES (?,?,?,?,?,?)", (run, ctx.org_id, gone["id"], kept["id"], json.dumps(moved), ctx.user_id))
        audit.record(db, ctx, "item.merge", "item", gone["id"], before={"code": gone["code"], "name": gone["name_en"] or gone["name_ar"], "units": units},
                     after={"merge": run, "into": kept["id"], "code": kept["code"], "name": kept["name_en"] or kept["name_ar"]})
    matching.invalidate(ctx.org_id)
    return {"merge": run, "units": units}


def _point(db: Database, org_id: str, table: str, key: tuple, rows: list, was: str, now: str) -> None:
    for r in rows:
        db.execute(f"UPDATE {table} SET item_id=? WHERE org_id=? AND item_id=? AND " + " AND ".join(f"{k}=?" for k in key), (now, org_id, was, *r))


def _live(db: Database, ctx: Context, run):
    """The merge, while it stands. Asked inside the transaction that moves its units: of two presses that come together, the second one finds it
    taken back. Asked before it, both went on, and the units went back twice (Codex, 25/12/2026)."""
    m = db.one("SELECT * FROM item_merges WHERE id=? AND org_id=? AND undone_at IS NULL", (run, ctx.org_id)) if isinstance(run, str) else None
    if not m:
        raise NotFound("الدمج ده مش موجود أو رجع قبل كده", code="merge_gone")
    return m


def _another_pack(kept, gone, moved: dict) -> str | None:
    """Units moved in the pack both cards had. Once the pack of one of them is corrected, a unit that came is no unit that stands there now: nine
    strips of a box of two came back as nine of a box of six, and three boxes too many stood on the shelves (COST's word, 25/12/2026)."""
    for it in (kept, gone):
        if it["pack_size"] != moved["pack"]:
            return (f"عبوة «{it['name_ar'] or it['name_en']}» اتصححت بعد الدمج من {moved['pack']} لـ {it['pack_size']}. رجّعها {moved['pack']} من «صحّح العبوة»،"
                    " واعمل اللي عاوزه هنا، وبعدين صحّحها تاني")
    return None


def _left(db: Database, org_id: str, run: str, branch: str, kept: str, lot: str) -> int:
    """How many units of this merge stand on a lot of the card that stayed, told by its movements one after the other: the units of a lot leave it in the
    order they came; a box that a customer gives back is one of the line it was sold on; and what is cancelled, found in a count and lost again, or brought by
    another merge that was taken back since, takes back its own like. A pack corrected counts every unit anew."""
    line, out = [], []                                      # [the merge or None, what brought it, units]: what stands, the oldest first; and what was sold, with its sale and its line
    for m in db.all("SELECT qty_delta n, movement_type kind, ref_type, ref_id, ref_line_id at FROM stock_movements WHERE org_id=? AND branch_id=? AND item_id=? AND coalesce(batch_id,'')=?"
                    " ORDER BY rowid", (org_id, branch, kept, lot)):
        n, kind, stood = m["n"], m["kind"].replace("_reversal", "").replace("_out", "_in"), sum(x[2] for x in line)
        of = m["ref_id"] if m["ref_type"] == REF else None
        if m["ref_type"] == "pack_fix":
            for x in (*line, *out) if stood else ():
                x[2] *= Fraction(stood + n, stood)
        elif n > 0 and kind == "sale_return" and m["ref_type"] != "estock_sale_return":
            for x in sorted(reversed(out), key=lambda x: (x[3] != m["ref_id"], x[4] != m["at"])):      # one item may stand on two lines of a sale. Its own line, then its sale, then the last
                k = min(n, x[2])
                if k:
                    line.insert(0, [x[0], x[1], k])
                x[2], n = x[2] - k, n - k
        elif n > 0:
            line.append([of, kind, n])
        else:
            for x in (*[x for x in reversed(line) if x[:2] == [of, kind]], *line):
                k = min(-n, x[2])
                if k and m["kind"] == "sale":
                    out.append([x[0], x[1], k, m["ref_id"], m["at"]])
                x[2], n = x[2] - k, n + k
            line = [x for x in line if x[2]]
    return int(sum(x[2] for x in line if x[0] == run))


def undo(db: Database, ctx: Context, run) -> dict:
    """Both cards as they were. What was sold from the moved lots since stays sold on the card that stayed, and what was bought since stays on its shelf: the
    units of a lot leave it in the order they came. The switch does not hold it back: a merge that was done can always be undone."""
    allowed(ctx)
    from ..inventory import service as inv
    with db.transaction():
        m = _live(db, ctx, run)
        kept, gone, moved, back, units = m["kept_id"], m["gone_id"], json.loads(m["moved"]), 0, 0
        if why := _counting(db, ctx.org_id):
            raise Conflict(why[0], code="merge_refused")
        if why := _another_pack(_item(db, ctx, kept), _item(db, ctx, gone), moved):
            raise Conflict("مايرجعش دلوقتي: " + why, code="merge_refused")
        came = {(x[0], x[2]) for x in moved["lots"]}
        if why := _not_finished(db, ctx.org_id, _item(db, ctx, kept), [r for r in _lots(db, ctx.org_id, kept) if (r["branch_id"], r["batch_key"]) in came]):
            raise Conflict("مايرجعش دلوقتي: " + "، و".join(why), code="merge_refused")
        # said first: what this merge brought is then none of the costs that the card's own units came in at (`inventory._came_at`)
        db.execute("UPDATE item_merges SET undone_by=?, undone_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND org_id=?", (ctx.user_id, run, ctx.org_id))
        left, back_to = {}, []
        for branch, src, dst, qty, cost in reversed(moved["lots"]):                   # of two arrivals on one lot the first left it first
            if (branch, dst) not in left:
                left[branch, dst] = min(_left(db, ctx.org_id, run, branch, kept, dst), max(inv.batch_qty(db, ctx.org_id, branch, kept, dst or None), 0))
            back_to.append((branch, src, dst, qty, min(qty, left[branch, dst]), cost))
            left[branch, dst] -= back_to[-1][4]
        for branch, src, dst, qty, n, cost in reversed(back_to):
            if n:
                _move(db, ctx, run, kept, gone, branch, dst, src, n, cost)
            back, units = back + n, units + qty
        for table, key in POINTERS:
            _point(db, ctx.org_id, table, key, moved[table], kept, gone)
        for i in moved["names"]:
            db.execute("DELETE FROM item_aliases WHERE org_id=? AND item_id=? AND id=?", (ctx.org_id, kept, i))
        db.execute("UPDATE items SET status='active' WHERE id=? AND org_id=?", (gone, ctx.org_id))
        audit.record(db, ctx, "item.merge_undo", "item", gone, before={"merge": run, "into": kept}, after={"units": back, "stayed": units - back})
    matching.invalidate(ctx.org_id)
    return {"units": back, "stayed": units - back}


def bring(db: Database, ctx: Context, run) -> dict:
    """An old sale returned after the merge puts its units on the card it was made on. This brings them to the card that stayed."""
    allowed(ctx)
    with db.transaction():
        m = _live(db, ctx, run)
        kept, gone, moved = _item(db, ctx, m["kept_id"]), _item(db, ctx, m["gone_id"]), json.loads(m["moved"])
        lots = [r for r in _lots(db, ctx.org_id, gone["id"]) if r["qty"] > 0]
        if not lots:
            raise Conflict("مفيش رصيد على البطاقة القديمة", code="merge_changed")
        why = _stays(db, ctx.org_id, kept, gone, lots)
        if kept["status"] != "active":
            why.append(f"«{kept['name_ar'] or kept['name_en']}» موقوف")
        if why:
            raise Conflict("مايتنقلش دلوقتي: " + "، و".join(why), code="merge_refused")
        if why := _another_pack(kept, gone, moved):
            raise Conflict("مايتنقلش دلوقتي: " + why, code="merge_refused")
        moved["lots"] += _bring(db, ctx, m["id"], kept, gone, lots)
        db.execute("UPDATE item_merges SET moved=? WHERE id=? AND org_id=?", (json.dumps(moved), m["id"], ctx.org_id))
        units = sum(r["qty"] for r in lots)
        audit.record(db, ctx, "item.merge", "item", gone["id"], after={"merge": m["id"], "into": kept["id"], "units": units})
    return {"units": units}


def of_card(db: Database, ctx: Context, item_id: str) -> dict:
    """What a card shows: the card it went into, or the cards that came into it (and units an old sale's return left there), and
    whether another may. A card that is hidden is not named to who may not see it."""
    if not _table(db):
        return {}
    name, seen = "coalesce(i.name_ar, i.name_en) name, i.code", "" if ctx.can("items.hidden") else " AND i.hidden=0"
    into = db.one(f"SELECT m.id, i.id item_id, {name} FROM item_merges m JOIN items i ON i.id=m.kept_id AND i.org_id=m.org_id WHERE m.org_id=? AND m.gone_id=? AND m.undone_at IS NULL{seen}", (ctx.org_id, item_id))
    may = all(ctx.can(r) for r in RIGHTS)
    here = db.all(f"SELECT m.id, m.created_at at, i.id item_id, {name}, (SELECT coalesce(sum(qty),0) FROM stock_balances b WHERE b.org_id=m.org_id AND b.item_id=m.gone_id) returned"
                  " FROM item_merges m JOIN items i ON i.id=m.gone_id AND i.org_id=m.org_id"
                  f" WHERE m.org_id=? AND m.kept_id=? AND m.undone_at IS NULL{seen} ORDER BY m.rowid DESC", (ctx.org_id, item_id)) if may else []
    return {"merged_into": dict(into) if into else None, "merged_here": [dict(r) for r in here], "may_merge": may and on(db, ctx.org_id)}

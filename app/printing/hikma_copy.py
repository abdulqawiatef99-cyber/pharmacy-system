"""The hospital's copy of the claim, read by people who count boxes: what each item was sold in and the price of its box.

The claim counts base units, so seven boxes of three strips stood on the copy as «21» with no unit and no price beside it.
Nothing here is a figure of the claim: its values, what comes off and what is asked for stay `reports/hikma_claim.py`'s.
"""
from __future__ import annotations

from ..db import Database


def boxes(db: Database, org_id: str, claim: dict) -> dict[str, dict]:
    """{item id: {pack_size, base_unit_name, pack_unit_name, price, discounted}} as the claim's invoices sold them. An item
    sold in two sizes of box inside the period is counted in its smallest unit, and one sold at two prices has none to name."""
    rows: dict[str, list] = {}
    ids = [i["id"] for i in claim["invoices_list"]]
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        for r in db.all("SELECT l.item_id, i.base_unit_name, i.pack_unit_name, coalesce(a.pack_size, i.pack_size) pack_size,"
                        " a.pack_price, max(l.discount_bp + l.discount_amount + l.invoice_share) off"
                        " FROM sale_lines l JOIN sale_allocations a ON a.sale_line_id=l.id"
                        " JOIN items i ON i.id=l.item_id AND i.org_id=l.org_id"
                        f" WHERE l.org_id=? AND l.sale_id IN ({','.join('?' * len(part))}) GROUP BY 1, 4, 5", (org_id, *part)):
            rows.setdefault(r["item_id"], []).append(r)
    out = {}
    for item, sold in rows.items():
        sizes, prices = {r["pack_size"] for r in sold}, {r["pack_price"] for r in sold}
        one_box = len(sizes) == 1
        out[item] = {"pack_size": sizes.pop() if one_box else 1, "base_unit_name": sold[0]["base_unit_name"],
                     "pack_unit_name": sold[0]["pack_unit_name"],
                     "price": prices.pop() if one_box and len(prices) == 1 else None, "discounted": any(r["off"] for r in sold)}
    return out

"""The hospital's copy of the claim, read by people who count boxes: what each item is counted in and the price of its box.

The claim counts base units, so seven boxes of three strips stood on the copy as «21» with no unit and no price beside it.
Nothing here is a figure of the claim: its values, what comes off and what is asked for stay `reports/hikma_claim.py`'s.
"""
from __future__ import annotations

import json

from ..db import Database


def boxes(db: Database, org_id: str, claim: dict) -> dict[str, dict]:
    """{item id: {pack_size, base_unit_name, pack_unit_name, price, discounted}} of the claim's own rows, the ones its files draw: the
    box their quantity is counted in, and its price. One sold at two prices has none to name."""
    counter = claim["counter_store"]
    rows: dict[str, list] = {}
    for part in (claim["pharmacy"], claim["hospital"], *([counter] if counter["applied"] else [])):
        for r in part["lines"]:
            rows.setdefault(r["item_id"], []).append(r)
    out = {}
    for i in db.all("SELECT id, pack_size, base_unit_name, pack_unit_name FROM items WHERE org_id=? AND id IN (SELECT value FROM json_each(?))",
                    (org_id, json.dumps(list(rows)))):
        sold, prices = rows[i["id"]], {r["price"] for r in rows[i["id"]]}
        # counted in an older card's smaller unit (twelve sachets of 24, and the card says «box of 1» now): a unit called a box would read as twelve boxes
        older = sold[0]["pack_size"] != i["pack_size"] and i["base_unit_name"] == i["pack_unit_name"]
        out[i["id"]] = {"pack_size": sold[0]["pack_size"], "base_unit_name": "unit" if older else i["base_unit_name"],
                        "pack_unit_name": i["pack_unit_name"], "price": prices.pop() if len(prices) == 1 else None,
                        "discounted": any(r["discounted"] for r in sold)}
    return out

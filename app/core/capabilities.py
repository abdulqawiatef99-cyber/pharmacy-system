"""What this server really stores, said out loud so a screen never has to infer it from a version number.

A migration number is a date, not a promise. 0066 was reserved by a comment for a patch that never landed, while
another feature had already claimed the number — and a screen that compared "0066 or higher" then drew a field the
server silently dropped: ten boxes at 14 each were stored as 14 (review of part-a-purchase-screen, 22/12/2026).

Each entry names the column the server actually reads and writes, so the claim can be checked against the schema
instead of against a comment. It is added in the change that adds the column and removed in the change that drops it.
A screen shows a control only for a name it finds here.
"""

# name -> (table, column). The column must exist in the migrated schema; tests/test_capabilities.py proves it.
FIELDS: dict[str, tuple[str, str]] = {
    "purchase_unit_tax_milli": ("purchase_invoice_lines", "unit_tax_milli"),       # 0066: the tax of one box, three decimals
}


def names() -> list[str]:
    """The capability names, sorted: what /api/health reports and what a screen tests."""
    return sorted(FIELDS)

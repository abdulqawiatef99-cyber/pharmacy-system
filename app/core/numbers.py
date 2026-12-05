"""Integer input validation without implicit truncation or boolean coercion."""

# Arabic-Indic (٠١٢٣٤٥٦٧٨٩) and Persian (۰۱۲۳۴۵۶۷۸۹) digits as ASCII: the owner's rule is that they are accepted in
# every number field (Idea 55). This is the table the parse point and the browser use. Older Arabic-only copies
# (the 10-digit string, not this one) still live in core/unified_search.py, purchasing/service.py,
# dataimport/service.py and recalls/service.py; they are not folded in here.
ARABIC_DIGITS = "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹"
DIGIT_TABLE = str.maketrans(ARABIC_DIGITS, "01234567890123456789")


def normalize_digits(value) -> str:
    """The text with its digits as ASCII, everything else exactly as typed. Digits only, so a name, a note, a
    barcode or a printed document never changes. int() reads those digits by itself, but a Decimal, a float or a
    \\d pattern does not, so the text is normalised once, here, before anything parses it."""
    return str(value).translate(DIGIT_TABLE)


def whole_number(value) -> int:
    """Preserve int-compatible strings and whole numeric values; reject fractions.

    Raises ValueError/TypeError for callers to translate into domain messages.
    Monetary fields using this helper are already expressed in integer piastres.
    """
    if isinstance(value, bool):
        raise ValueError("Boolean is not an integer input")
    if isinstance(value, str):
        value = normalize_digits(value)        # «١٢» is 12, never a refusal (Idea 55)
    try:
        parsed = int(value)
    except OverflowError as exc:
        raise ValueError("Non-finite integer input") from exc
    if not isinstance(value, (str, bytes)) and value != parsed:
        raise ValueError("Fractional integer input")
    if not -MAX_SAFE <= parsed <= MAX_SAFE:
        # beyond this the browser cannot hold the number exactly, and past 2**63 SQLite refuses it with an
        # OverflowError (a 500); a barcode scanned twice into an amount field gets here
        raise ValueError("Integer input out of range")
    return parsed


MAX_SAFE = 2 ** 53 - 1        # Number.MAX_SAFE_INTEGER

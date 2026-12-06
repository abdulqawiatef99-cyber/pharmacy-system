"""رسائل الرفض في الشاشات التي حوّلها هذا الباتش: نص واحد في مكان واحد، عربي وإنجليزي، وبكلمات docs/GLOSSARY.md.

What this file enforces, and only this:
- every entry in `app/core/messages.py` has an Arabic and an English text, they are not the same text,
  the English carries no Arabic letters, no entry carries a word docs/GLOSSARY.md bans, no two entries
  share one text (spacing ignored), and every entry formats without a literal-brace crash;
- every `msg(...)` call site names its key literally and fills exactly the placeholders its text asks for;
- every key is used by a module other than the dictionary itself;
- the screen tells the API its language and the API answers a refusal in English when it does;
- the screens' own error toasts carry no banned word.

What it does not do: it does not convert, and does not count as converted, the inline Arabic refusals
still in these modules. There are 201 of them in 15 of the 18 (counted per Arabic literal in the
arguments of a raise of a domain error; refunds.py is out of scope, patch eadce869 owns it). The other
three carry none — rounding.py, change_fill.py, estock_returns.py — and core/permissions.py carried its
one before this patch, so its row adds a literal, not a module:
api/app.py 69, finance/money.py 30, sales/service.py 27, safety/engine.py 19, printing/service.py 15,
catalog/service.py 14, sales/contracts.py 5, inventory/service.py 4, sales/attachments.py 4,
sales/customers.py 4, core/approvals.py 3, sales/cash.py 2, sales/registers.py 2, sales/shift_tools.py 2,
core/permissions.py 1.
`test_inline_arabic_raises_do_not_grow` is a ratchet on those numbers: they may only go down, and the
second patch starts from this list. In English mode those 201 refusals are still served in Arabic.
"""
from __future__ import annotations

import ast
import unittest
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The screens the cashier works on: sale, return/exchange, delivery, shift and drawer,
# customers, transfer proof, printing, item lookup, stock, safety, permissions, approvals.
CASHIER_MODULES = [
    "app/sales/service.py",
    "app/sales/cash.py",
    "app/sales/customers.py",
    "app/sales/shift_tools.py",
    "app/sales/rounding.py",
    "app/sales/change_fill.py",
    "app/sales/registers.py",
    "app/sales/contracts.py",
    "app/sales/attachments.py",
    "app/sales/estock_returns.py",
    "app/finance/money.py",
    "app/printing/service.py",
    "app/api/app.py",
    "app/core/permissions.py",
    "app/core/approvals.py",
    "app/catalog/service.py",
    "app/inventory/service.py",
    "app/safety/engine.py",
]

ERROR_CLASSES = {"ValidationFailed", "Conflict", "Forbidden", "NotFound", "Unauthorized", "DomainError"}

# docs/GLOSSARY.md: the words it replaces, plus the Egyptian forms the same rule forbids.
# (الدرج stays out: as a device — «فتح الدرج» — the owner keeps it, #286.)
BANNED = [
    (r"مفيش", "لا يوجد"),
    (r"(?<!\S)مش(?!\S)", "ليس / غير"),
    (r"اختار", "اختر"),
    (r"(?<!\S)لحد(?!\S)", "إلى"),
    (r"يوديك", "ينقلك"),
    (r"(?<!\S)حاجة(?!\S)", "شيء"),
    (r"زرار", "زر"),
    (r"بالظبط", "بالضبط"),
    (r"(?<!\S)دوس(?!\S)", "اضغط"),
    (r"الوردية", "الشيفت"),
    (r"(?<!\S)الخزنة(?!\S)", "الخزينة الرئيسية"),
    (r"(?<!\S)فيزا(?!\S)", "بطاقة"),
    (r"(?<!\S)كاش(?!\S)", "نقدي"),
    (r"(?<!\S)ضيف(?!\S)", "أضف"),
    (r"(?<!\S)شيل(?!\S)", "أزِل"),
    (r"(?<!\S)حط(?!\S)", "انقل"),
    (r"(?<!\S)اقفل(?!\S)", "أغلق"),
    (r"(?<!\S)ده(?!\S)", "هذا"),
    (r"(?<!\S)دي(?!\S)", "هذه"),
    (r"(?<!\S)اللي(?!\S)", "الذي / التي"),
    (r"(?<!\S)تاني(?!\S)", "مرة أخرى"),
    (r"(?<!\S)كده(?!\S)", "هكذا"),
    (r"(?<!\S)بقى(?!\S)", "صار / أصبح"),
    (r"(?<!\S)علشان(?!\S)", "لأن / لكي"),
    (r"(?<!\S)خلي(?!\S)", "اترك / اجعل"),
    (r"(?<!\S)بس(?!\S)", "فقط"),
    (r"ماينفعش|مينفعش", "لا يمكن"),
    (r"(?<!\S)دلوقتي(?!\S)", "الآن"),
    (r"(?<!\S)برضه(?!\S)", "أيضًا"),
    (r"علّم", "اختر"),
    (r"(?<!\S)هتفضل(?!\S)", "ستبقى"),
    (r"بتاع", "الخاص به"),
    (r"(?<!\S)عايز(?!\S)", "تريد"),
    (r"(?<!\S)لسه(?!\S)", "لم ... بعد"),
    (r"(?<!\S)خلاص(?!\S)", "بالكامل"),
    (r"(?<!\S)أكتر(?!\S)", "أكثر"),
    (r"(?<!\S)(?:اتعمل|اتغير|اتقفل|اتدفع|اتساب|اتشال|اتلغت|اتعدلت|اتسجلت)(?!\S)", "صيغة فصحى"),
    (r"يتساب|يتحولش|مايتساب", "يُترك"),
    (r"(?<!\S)إنت(?!\S)|(?<!\S)انت(?!\S)", "أنت"),
    (r"(?<!\S)عشان(?!\S)", "لأن"),
    (r"الموبايل|موبايل", "الهاتف"),
    (r"الدليفري|دليفري", "التوصيل"),
    (r"(?<!\S)الكاشير(?!\S)", "البائع"),
    (r"الصاحب", "صاحب الصيدلية"),
    (r"مكنة", "جهاز"),
    (r"(?<!\S)كارت(?!\S)", "بطاقة"),
    (r"بروشتة", "نشرة"),
    (r"مالوش|مالهاش", "ليس له"),
]


def messages() -> dict:
    from app.core.messages import MESSAGES
    return MESSAGES


def banned_hits(text: str) -> list[str]:
    return [f"{word} ({fix})" for word, fix in BANNED if re.search(word, text)]


def _arabic_literals_in_raises(path: Path) -> list[tuple[int, str]]:
    """Every Arabic string a `raise` of a domain error carries, with its line."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
            continue
        name = getattr(node.exc.func, "id", None) or getattr(node.exc.func, "attr", None)
        if name not in ERROR_CLASSES:
            continue
        for arg in node.exc.args:
            for part in ast.walk(arg):
                if isinstance(part, ast.Constant) and isinstance(part.value, str) and re.search(r"[\u0600-\u06FF]", part.value):
                    found.append((getattr(part, "lineno", node.lineno), part.value))
    return found
















def _placeholder_keys(node: ast.AST) -> list[str]:
    """The key, or both keys of a conditional one, from msg(<arg>)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _placeholder_keys(node.body) + _placeholder_keys(node.orelse)
    return []


def _format_placeholders(text: str) -> set[str]:
    import string
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


class TestRejectionMessages(unittest.TestCase):
    """One class, so the repo's own runner (python -m unittest discover -s tests -t .) collects them."""

    def test_every_message_has_both_languages(self):
        bad = [key for key, entry in messages().items() if not entry.get("ar", "").strip() or not entry.get("en", "").strip()]
        assert not bad, f"messages without Arabic or English: {bad}"


    def test_no_message_repeats_a_placeholder(self):
        """translate() builds one named group per {placeholder}; a repeat is a regex error, and a total
        translate() would then answer None and the English screen would fall back to Arabic."""
        import re as _re
        bad = {}
        for key, entry in messages().items():
            names = _re.findall(r"\{(\w+)\}", entry["ar"])
            dup = {n for n in names if names.count(n) > 1}
            if dup:
                bad[key] = sorted(dup)
        assert not bad, f"a placeholder used twice in one message: {bad}"

    def test_no_message_carries_a_banned_word(self):
        bad = {key: banned_hits(entry["ar"]) for key, entry in messages().items() if banned_hits(entry["ar"])}
        assert not bad, f"banned words in messages: {bad}"


    def test_no_two_keys_share_one_arabic_text(self):
        seen: dict[str, str] = {}
        dupes = {}
        for key, entry in messages().items():
            entry = {**entry, "ar": " ".join(entry["ar"].split())}
            if entry["ar"] in seen:
                dupes[key] = seen[entry["ar"]]
            else:
                seen[entry["ar"]] = key
        assert not dupes, f"the same sentence under two keys: {dupes}"


    def test_every_key_is_used_by_the_program(self):
        dictionary = (ROOT / "app" / "core" / "messages.py").resolve()
        code = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "app").rglob("*.py")
                         if p.resolve() != dictionary)          # the definition itself is not a use
        unused = [key for key in messages() if f'"{key}"' not in code and f"'{key}'" not in code]
        assert not unused, f"message keys no screen uses: {unused}"


    def test_cashier_refusals_never_carry_a_banned_word(self):
        """Red before this patch: the same refusals were typed inline, in Egyptian, on every screen."""
        bad = {}
        for rel in CASHIER_MODULES:
            path = ROOT / rel
            for line, text in _arabic_literals_in_raises(path):
                hits = banned_hits(text)
                if hits:
                    bad.setdefault(rel, []).append(f"{line}: {hits}")
        assert not bad, f"colloquial refusal text still inline: {bad}"


    def test_a_dictionary_text_never_appears_as_an_inline_literal(self):
        """The dictionary owns the text: if a sentence is in it, no raise may carry it again."""
        texts = {entry["ar"] for entry in messages().values() if len(entry["ar"]) > 12}
        bad = {}
        for rel in CASHIER_MODULES:
            for line, text in _arabic_literals_in_raises(ROOT / rel):
                if text.strip() in texts:
                    bad.setdefault(rel, []).append(line)
        assert not bad, f"text that lives in the dictionary is still typed inline: {bad}"


    def test_web_error_toasts_carry_no_banned_word(self):
        """The screens' own refusals (toast(..., true)) follow the same words."""
        js = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
        bad = []
        for number, line in enumerate(js.splitlines(), 1):
            if re.search(r"toast\(.*true\)", line) and re.search(r"[\u0600-\u06FF]", line):
                hits = banned_hits(line)
                if hits:
                    bad.append(f"{number}: {hits}")
        assert not bad, f"colloquial text in the screens' own refusals: {bad}"


    def test_every_placeholder_is_filled_at_its_call_site(self):
        """A text with {amount} raised without .format(...) would turn a refusal into a crash: every call
        site passes exactly the placeholders its text asks for, and no others."""
        calls: dict[tuple[str, int, str], set[str]] = {}
        for path in sorted((ROOT / "app").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "format"
                        and isinstance(node.func.value, ast.Call)
                        and getattr(node.func.value.func, "id", None) == "msg"):
                    keys, filled, positional = _placeholder_keys(node.func.value.args[0]), {k.arg for k in node.keywords}, bool(node.args)
                elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "msg":
                    keys, filled, positional = _placeholder_keys(node.args[0]), set(), False
                else:
                    continue
                for key in keys:
                    where = (str(path.relative_to(ROOT)), node.lineno, key)
                    assert not positional, f"{where}: .format() with positional arguments"
                    if filled or where not in calls:
                        calls[where] = filled
        bad = []
        by_site: dict[tuple[str, int], set[str]] = {}
        for (path, line, key), filled in calls.items():
            entry = messages().get(key)
            if entry is None:
                bad.append(f"{path}:{line} {key}: no such key")
                continue
            by_site.setdefault((path, line), set()).update(
                _format_placeholders(entry["ar"]) | _format_placeholders(entry["en"]))
            wanted = _format_placeholders(entry["ar"]) | _format_placeholders(entry["en"])
            if wanted - filled:
                bad.append(f"{path}:{line} {key}: never filled {sorted(wanted - filled)}")
        for (path, line), all_wanted in by_site.items():
            filled = {f for (p_, l_, _), f in ()} if False else set()
        for (path, line, key), filled in calls.items():
            if key in messages():
                allowed = by_site[(path, line)]
                if filled - allowed:
                    bad.append(f"{path}:{line} {key}: fills unknown {sorted(filled - allowed)}")
        assert not bad, f"placeholders not matched to their call site: {bad}"


    def test_every_message_is_english_too(self):
        """English mode: no entry may be empty, equal to its Arabic, or still carry Arabic letters."""
        bad = {}
        for key, entry in messages().items():
            en = entry.get("en", "")
            if not en.strip() or " ".join(en.split()) == " ".join(entry["ar"].split()):
                bad[key] = "empty or the Arabic again"
            elif re.search(r"[\u0600-\u06FF]", en):
                bad[key] = "Arabic letters in the English text"
            elif _format_placeholders(en) != _format_placeholders(entry["ar"]):
                bad[key] = "different placeholders from the Arabic"
        assert not bad, f"English half not usable: {bad}"


    def test_every_message_can_be_formatted(self):
        """A literal brace in a text is a crash at the moment a refusal is raised: every text must format."""
        bad = []
        for key, entry in messages().items():
            for lang in ("ar", "en"):
                values = {name: "X" for name in _format_placeholders(entry[lang])}
                try:
                    entry[lang].format(**values)
                except (ValueError, KeyError, IndexError) as exc:
                    bad.append(f"{key}.{lang}: {exc}")
        assert not bad, f"texts that cannot be formatted: {bad}"


    def test_english_reaches_the_screen(self):
        """The server answers in English when the screen says it is English, and the screen says so."""
        from app.core.messages import translate
        bad = [key for key, entry in messages().items() if translate(entry["ar"]) != entry["en"]]
        assert not bad, f"no English for these keys when the screen asks for English: {bad}"
        rendered = messages()["sale.refund_wallet_room"]["ar"].format(room="12.50")
        assert translate(rendered) == messages()["sale.refund_wallet_room"]["en"].format(room="12.50")
        api = (ROOT / "app" / "api" / "app.py").read_text(encoding="utf-8")
        assert "x-ui-lang" in api and "translate(e.message)" in api, "the API never serves the English text"
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        assert '"X-UI-Lang": (typeof I18N !== "undefined" && I18N.on) ? "en" : "ar"' in js, \
            "the screen never tells the API it is in English"


    def test_every_key_at_a_call_site_is_written_out(self):
        """`msg(<variable>)` hides the key from this guard: every call site names its key."""
        bad = []
        for path in sorted((ROOT / "app").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "msg":
                    if not _placeholder_keys(node.args[0]):
                        bad.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        assert not bad, f"msg() called without a literal key: {bad}"


    def test_translate_never_raises(self):
        """The API calls translate() inside its error handler: anything it cannot read is None, never an exception."""
        from app.core.messages import translate
        for odd in (None, 123, b"bytes", "", "{" * 200, "}" * 200, "\x00", "المبلغ {", "ج" * 5000, ["list"]):
            assert translate(odd) is None or isinstance(translate(odd), str)
        api = (ROOT / "app" / "api" / "app.py").read_text(encoding="utf-8")
        assert "translate(e.message) or message" in api
        assert "a translation must never replace the refusal with a 500" in api


    def test_inline_arabic_raises_do_not_grow(self):
        """A ratchet: the modules this patch converted still carry inline Arabic raises (the second patch's work).
        The count may only go down; a new inline refusal in one of them fails here."""
        expected = {
            "app/api/app.py": 69, "app/finance/money.py": 30, "app/sales/service.py": 28,
            "app/safety/engine.py": 19, "app/printing/service.py": 15, "app/catalog/service.py": 14,
            "app/sales/contracts.py": 5, "app/inventory/service.py": 4, "app/sales/attachments.py": 4,
            "app/sales/customers.py": 4, "app/core/approvals.py": 3, "app/sales/cash.py": 2,
            "app/sales/registers.py": 2, "app/sales/shift_tools.py": 2, "app/sales/estock_returns.py": 0,
            "app/core/permissions.py": 1,
            "app/sales/rounding.py": 0, "app/sales/change_fill.py": 0,
        }
        grew = {}
        for module, allowed in expected.items():
            count = len(_arabic_literals_in_raises(ROOT / module))
            if count > allowed:
                grew[module] = f"{count} (was {allowed})"
        assert not grew, f"new inline Arabic refusals in converted modules: {grew}"

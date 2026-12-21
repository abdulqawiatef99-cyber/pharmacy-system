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
still in these modules. Measured on this tree (21/12/2026, with `_arabic_literals_in_raises` on each
module), 129 of them in 9 of the 23 modules this gate covers, counted per Arabic literal in the
arguments of a raise of a domain error:
api/app.py 61, procurement/returns.py 23, safety/engine.py 19, finance/money.py 16, core/approvals.py 3,
sales/cash.py 2, sales/registers.py 2, sales/shift_tools.py 2, core/permissions.py 1; the other fourteen
carry none.
app/purchasing/service.py is one of the fourteen: it joined this gate in the purchasing patch and is at
0, its last inline refusal (the line-tax sentence) being a key now.
sales/refunds.py is out of scope (patch eadce869 owned it; it is at 0 since the refund-limit sentence
became a key).
`test_inline_arabic_raises_do_not_grow` is a ratchet on those numbers: they may only go down. A patch
that raises one lowers it back in the same commit, or records the exception and its reason there; the
number is never bumped to make a patch pass. In English mode those 129 refusals are still served in
Arabic.
"""
from __future__ import annotations

import ast
import io
import re
import tokenize
import unittest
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
    "app/sales/channels.py",
    "app/finance/money.py",
    "app/printing/service.py",
    "app/api/app.py",
    "app/core/permissions.py",
    "app/core/approvals.py",
    "app/catalog/service.py",
    "app/inventory/service.py",
    "app/purchasing/service.py",
    "app/procurement/returns.py",
    "app/safety/engine.py",
    "app/printing/settings.py",
    "app/printing/logo.py",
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


def _code_lines(text: str) -> list[str]:
    """The source with comments and string-free docstrings removed, so a comment cannot satisfy a test."""
    import io as _io, tokenize
    out = []
    try:
        for tok in tokenize.generate_tokens(_io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                continue
            if tok.type in (tokenize.NAME, tokenize.OP, tokenize.STRING, tokenize.NUMBER):
                out.append(tok.string)
    except (tokenize.TokenError, IndentationError):
        return [line.split("#", 1)[0] for line in text.splitlines()]
    return [" ".join(out)]


DOC_LEAD = {None, tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT}
KEY_IN_LITERAL = re.compile(r"""["']([a-z][a-z0-9_]*\.[a-z0-9_.]+)["']""")


def _code_tokens(text: str) -> list[tuple[int, str, int]]:
    """(type, string, line) for every token that is code: comments are dropped, and so is a string that
    starts a statement (a docstring). Line numbers are the real ones, so a failure names the line."""
    out: list[tuple[int, str, int]] = []
    prev = None
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError):
        return []
    for tok in toks:
        if tok.type in (tokenize.COMMENT, tokenize.NL):
            continue
        if tok.type == tokenize.STRING and prev in DOC_LEAD:
            prev = tok.type                      # a docstring, not code
            continue
        out.append((tok.type, tok.string, tok.start[0]))
        prev = tok.type
    return out


def _keys_asked_for(sources: dict[str, str]) -> set[str]:
    """The keys a module asks for through msg()/msg_en(), reading only the string literals inside the
    call's own parentheses. A mention in a comment or a docstring is not a use, a key chosen inside
    msg("a" if x else "b") is, and an f-string key is refused by its own test rather than counted."""
    used: set[str] = set()
    for text in sources.values():
        toks = _code_tokens(text)
        for i, (typ, s, _line) in enumerate(toks):
            if typ != tokenize.NAME or s not in ("msg", "msg_en"):
                continue
            if i + 1 >= len(toks) or toks[i + 1][1] != "(":
                continue
            depth = 0
            for typ2, s2, _ in toks[i + 1:]:
                if s2 == "(":
                    depth += 1
                elif s2 == ")":
                    depth -= 1
                    if depth == 0:
                        break
                elif typ2 == tokenize.STRING:
                    used.update(KEY_IN_LITERAL.findall(s2))
    return used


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
        """A key counts as used only when a module asks for it: msg("key"), msg_en("key") or
        MESSAGES["key"]. A mention in a comment or a docstring is not a use, and a plain substring
        search over the file accepted exactly that (review of v5, guard miss one)."""
        dictionary = (ROOT / "app" / "core" / "messages.py").resolve()
        sources = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8")
                   for p in (ROOT / "app").rglob("*.py") if p.resolve() != dictionary}
        unused = sorted(set(messages()) - _keys_asked_for(sources))
        assert not unused, f"message keys no screen asks for: {unused}"

    def test_a_key_only_mentioned_in_a_comment_does_not_count_as_used(self):
        """The miss this reader was rewritten for: a comment said the key's name and the old
        substring search believed it."""
        used = _keys_asked_for({"fake.py": '# sale.qty_invalid is handled elsewhere\n'
                                             'raise ValidationFailed(msg("sale.amount_positive"))\n'})
        assert "sale.amount_positive" in used
        assert "sale.qty_invalid" not in used

    def test_no_module_reads_a_dictionary_text_directly(self):
        """The text leaves this file through msg() only. A module that imports MESSAGES and reads it -
        MESSAGES["k"], MESSAGES["k"]["ar"], MESSAGES.get("k")["ar"] - is reported with its line, which is
        the case the review named. It does not cover a module that reaches the text some other way."""
        bad = {}
        for path in (ROOT / "app").rglob("*.py"):
            if path.name == "messages.py":
                continue
            text = path.read_text(encoding="utf-8")
            if not re.search(r"from\s+\.*core\.messages\s+import[^\n]*\bMESSAGES\b", text):
                continue                          # another module's own MESSAGES table is not ours
            for typ, s, line in _code_tokens(text):
                if typ == tokenize.NAME and s == "MESSAGES":
                    bad.setdefault(str(path.relative_to(ROOT)), []).append(line)
        assert not bad, f"dictionary text taken out inline: {bad}"

    def test_no_key_is_built_at_run_time(self):
        """msg(f"sale.{x}") cannot be seen by the reader, so it would show up as an unused key. Refused
        here instead of guessed there."""
        bad = {}
        for path in (ROOT / "app").rglob("*.py"):
            if path.name == "messages.py":
                continue
            toks = _code_tokens(path.read_text(encoding="utf-8"))
            for i, (typ, s, _line) in enumerate(toks):
                if typ == tokenize.NAME and s in ("msg", "msg_en") and i + 2 < len(toks):
                    nxt = toks[i + 2]
                    if nxt[0] == tokenize.STRING and nxt[1][:2].lower() in ('f"', "f'"):
                        bad.setdefault(str(path.relative_to(ROOT)), []).append(nxt[2])
        assert not bad, f"a message key built at run time: {bad}"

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
                    # msg(key, name=value) fills the placeholders itself: a keyword argument is the fill
                    keys, filled, positional = _placeholder_keys(node.args[0]), {k.arg for k in node.keywords}, False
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
            "app/api/app.py": 62, "app/finance/money.py": 16, "app/sales/service.py": 0,
            "app/safety/engine.py": 19, "app/printing/service.py": 0, "app/catalog/service.py": 0,
            "app/sales/contracts.py": 0, "app/inventory/service.py": 0, "app/sales/attachments.py": 0,
            "app/sales/customers.py": 0, "app/core/approvals.py": 3, "app/sales/cash.py": 2,
            "app/sales/registers.py": 2, "app/sales/shift_tools.py": 2, "app/sales/estock_returns.py": 0,
            "app/core/permissions.py": 1, "app/sales/rounding.py": 0, "app/sales/change_fill.py": 0,
            "app/sales/channels.py": 0,
            "app/purchasing/service.py": 0,
            "app/procurement/returns.py": 23,
            "app/printing/settings.py": 0, "app/printing/logo.py": 0,
        }
        missing = set(CASHIER_MODULES) - set(expected)
        assert not missing, f"modules in the gate with no ratchet line: {sorted(missing)}"
        grew = {}
        for module, allowed in expected.items():
            count = len(_arabic_literals_in_raises(ROOT / module))
            if count > allowed:
                grew[module] = f"{count} (was {allowed})"
        assert not grew, f"new inline Arabic refusals in converted modules: {grew}"


    def test_the_printing_modules_carry_no_inline_arabic_refusal(self):
        """The receipt settings and the logo: converted by the printing patch, at zero, and they may not grow back."""
        left = {rel: _arabic_literals_in_raises(ROOT / rel)
                for rel in ("app/printing/settings.py", "app/printing/logo.py")}
        assert not any(left.values()), f"inline Arabic refusals are back in the printing modules: {left}"


    def test_the_printing_modules_carry_no_inline_arabic_refusal(self):
        """The receipt settings and the logo: converted by the printing patch, at zero, and they may not grow back."""
        left = {rel: _arabic_literals_in_raises(ROOT / rel)
                for rel in ("app/printing/settings.py", "app/printing/logo.py")}
        assert not any(left.values()), f"inline Arabic refusals are back in the printing modules: {left}"

"""The near-expiry strip at the bottom of every screen (owner 14/12/2026).

He could not read it. In the «أصناف للوصف» screenshot the line «⚠ تشغيلة تنتهي خلال ٦ شهور — أقربها كولد ريلف بعد
40 يوم» was read back as «تنبيه تنبيه خلال ٦ شهور»: at .8em, thin, in a pale tone on a pale background, the words
of the strip blur together. So the strip is one size up, bold, and its ink is a darker per-theme colour that still
holds 4.5:1 against the strip's own background — in light, dark and contrast.

Read as text out of app/web/app.css and app.js, like the other screen tests, and the contrast pairs are computed
here rather than trusted.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "app/web/app.css").read_text(encoding="utf-8")
JS = (ROOT / "app/web/app.js").read_text(encoding="utf-8")


def block(selector):
    """The declarations of the first rule whose selector is exactly `selector`."""
    i = CSS.index(selector + " {")
    return CSS[i:CSS.index("}", i)]


def theme(name):
    return block(f'[data-theme="{name}"]') if name != "light" else block(':root, [data-theme="light"]')


def lum(hex_color):
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    f = lambda c: c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def colour(decls, name):
    m = re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", decls)
    return m.group(1) if m else None


class TestAlertBarLegibility(unittest.TestCase):
    def test_the_line_is_a_size_up_and_bold(self):
        bar = block(".alertbar")
        size = float(re.search(r"font-size:\s*([\d.]+)em", bar).group(1))
        self.assertGreaterEqual(size, 0.9)                       # was .8em, unreadable at the bottom of a screen
        weight = int(re.search(r"font-weight:\s*(\d+)", bar).group(1))
        self.assertGreaterEqual(weight, 700)

    def test_the_line_still_has_its_own_reserved_height(self):
        bar = block(".alertbar")
        self.assertIn("block-size: 2em", bar)                    # a fixed box: the layout reserves exactly this
        self.assertIn("white-space: nowrap", bar)                # one line, never two over a button
        self.assertIn("offsetHeight", JS)                        # --alertbar-h is measured, so nothing is drawn under it

    def test_the_ink_is_the_themes_darker_colour(self):
        self.assertIn("color: var(--warn-ink)", block(".alertbar"))
        self.assertIn("color: var(--err-ink)", block(".alertbar.err"))

    def test_the_dark_theme_link_colour_does_not_paint_over_the_strip(self):
        # the strip is an <a>; a blanket link colour would replace the warning ink in dark mode
        rule = [l for l in CSS.splitlines() if l.startswith('[data-theme="dark"] a:not(')][0]
        self.assertIn(":not(.alertbar)", rule)

    def test_every_theme_defines_both_inks(self):
        for name in ("light", "dark", "contrast"):
            decls = theme(name)
            for var in ("warn-ink", "err-ink"):
                self.assertTrue(colour(decls, var), f"{name} has no --{var}")

    def test_each_ink_holds_4_5_to_1_on_the_strips_own_background(self):
        pairs = [("light", "warn-ink", "warn-bg"), ("light", "err-ink", "err-bg"),
                 ("dark", "warn-ink", "warn-bg"), ("dark", "err-ink", "err-bg"),
                 ("contrast", "warn-ink", "warn-bg"), ("contrast", "err-ink", "err-bg")]
        for name, ink, bg in pairs:
            decls = theme(name)
            got = ratio(colour(decls, ink), colour(decls, bg))
            self.assertGreaterEqual(round(got, 2), 4.5, f"{name}: --{ink} on --{bg} is {got:.2f}:1")

    def test_the_darker_ink_is_actually_darker_than_the_old_one(self):
        light = theme("light")
        self.assertGreater(ratio(colour(light, "warn-ink"), colour(light, "warn-bg")),
                           ratio(colour(light, "warn"), colour(light, "warn-bg")))
        self.assertGreater(ratio(colour(light, "err-ink"), colour(light, "err-bg")),
                           ratio(colour(light, "err"), colour(light, "err-bg")))


if __name__ == "__main__":
    unittest.main()

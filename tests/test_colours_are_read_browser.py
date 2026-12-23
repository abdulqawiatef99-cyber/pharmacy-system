"""What the program says in a colour is read, in the light look and in the dark one: a red, yellow or green sentence has its
colour outside a box of totals too, and nothing is written on a button, a red strip or a badge in a colour too near its own
(4.5 to 1 at least). In the dark look a link drawn as a button was 1.4 to 1, and white on its light red 2.0. Real browser."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/home'); await p.waitForSelector('#app a.btn');
  const out = {};
  for (const theme of ['light', 'dark']) out[theme] = await p.evaluate((theme) => {
    document.documentElement.dataset.theme = theme;
    document.querySelector('#probe')?.remove();
    document.querySelector('#app').insertAdjacentHTML('beforeend', `<div id="probe" class="panel"><p class="t-ok">x</p><p class="t-warn">x</p><p class="t-err">x</p><p class="plain">x</p>
      <a class="btn" href="#/home">x</a><a class="btn small secondary" href="#/home">x</a><button class="btn danger">x</button><a class="stock-alert" href="#/home">x</a><span class="bell"><span class="badge b-err">9</span></span></div>`);
    const toast = document.querySelector('#toast'); toast.className = 'error'; toast.hidden = false; toast.textContent = 'x';
    const rgb = (c) => c.match(/[\d.]+/g).map(Number);
    const light = (c) => { const [r, g, b] = rgb(c).map((x) => { x /= 255; return x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
    const under = (el) => { for (let e = el; e; e = e.parentElement) { const c = getComputedStyle(e).backgroundColor, a = rgb(c)[3]; if (a === undefined || a === 1) return c; } return 'rgb(255, 255, 255)'; };
    const read = {}, colours = {};
    for (const el of [...document.querySelectorAll('#probe > :not(.bell), #probe .badge'), toast, document.querySelector('#app a.btn')]) {
      const name = el.id || el.className, a = light(getComputedStyle(el).color), b = light(under(el));
      read[name] = Math.min(read[name] ?? 99, (Math.max(a, b) + .05) / (Math.min(a, b) + .05)); colours[name] = getComputedStyle(el).color;
    }
    toast.hidden = true;
    return { read, colours };
  }, theme);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestColoursAreRead(APICase):
    def test_a_sentence_has_its_colour_and_no_text_is_lost_in_its_background(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        for theme, got in out.items():
            with self.subTest(theme):
                self.assertEqual({k: round(v, 2) for k, v in got["read"].items() if v < 4.5}, {})
                self.assertEqual(len({got["colours"][k] for k in ("t-ok", "t-warn", "t-err", "plain")}), 4, got["colours"])


if __name__ == "__main__":
    import unittest
    unittest.main()

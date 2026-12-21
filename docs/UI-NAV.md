# Reaching a screen without clicking (tests, screenshots, scripts)

The main navigation lives in `app/web/index.html` as a list of `<a data-nav="…">` links. Everything after the
first few sits inside the «المزيد» menu, which is a `<details id="navMore">` element that starts **closed**.

A closed `<details>` keeps its children in the page but does not render them, so:

- a browser test or a screenshot script cannot click those links — Playwright waits for a visible element and
  eventually fails with `element is not visible`;
- `document.querySelector('a[data-nav="system"]')` still *finds* the element, so it looks like the click should
  work and the failure reads as if the page were broken.

**Open the screen by its own address instead:** `/#/system`. The app reads `location.hash` when it loads, so a
full navigation to that hash renders the screen directly, menu or no menu.

| What you want | Address |
| --- | --- |
| printing / receipt / label settings (`#rcBox`), backups, update | `/#/system` |
| users, roles | `/#/users` |
| the day's activity log | `/#/audit` |

The current list of links, and which menu each one is in, is in `app/web/index.html` — read it rather than trusting
this table.

Verified 21/12/2026 on `develop` @ `28611ec4` by opening `/#/system` in Chrome through playwright-core and reading
the receipt settings panel from it.

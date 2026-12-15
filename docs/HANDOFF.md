# HANDOFF — technical state and queue for coding agents

No rules here: every rule is in `docs/OWNER_RULES.md`. This file is overwritten, never appended as a log (old
logs live only in git history). Every line below names where it comes from, so it can be re-checked.
Written 10/12/2026 from `develop` @ `cd8f373` (#780). Anything marked "live" changes by the hour: read it again
from GitHub before relying on it.

## State at cd8f373
- `develop` @ `cd8f373` = merge of #780. `main` @ `ba3bef0` = merge of #783, "Release 33" (10/12 12:31 +0200), which
  carries everything up to `cd8f373`. Source: `git log --first-parent origin/main`, `git log -1 origin/develop`.
- Update channels (live): pre-release `update-main` @ `ba3bef0` (signed bundle published 10/12 12:31 +0200 by
  `update-bundle.yml`), `update-develop` follows `develop`. Source: `gh api repos/{repo}/releases/tags/update-main`.
- Last migration: `app/migrations/0062_login_attempts.sql`. The next free number is 0063, already taken by the
  open #775 (`0063_purchase_vat_per_pack.sql`): a new migration elsewhere takes 0064.
- `app/version.py` says `0.4.0` (code version; releases are counted by the merge titles on `main`).
- ADR numbers in `docs/DECISIONS.md`: 026 is the last on `develop` before 030 (#780). 027 and 028 are claimed by the
  open #775, 027 again by the open #776: whichever merges second renumbers. 029 is free.

## Merged on 10/12/2026 (Release 33)
#764, #763, #765, #766, #768, #772, #767, #769, #771, #773, #774, #770, #777, and from the 04/12 full review
(projects-hub `reviews/full-2026-12-04`): #778 (M-063 updates repository), #781 (#292 label key), #782 (emoji v6b,
fixes the tour shift of #777), #779 (M-040 hidden items), #780 (M-061 audit chain checkpoint). Source:
`gh api repos/{repo}/compare/4316757...ba3bef0`.

## Queue (live: read GitHub and projects-hub patches/all)
1. Open PRs: #775 (purchase VAT per pack, migration 0063; two Codex P1s, v4 being built), #776 (regulated dispensing).
   PRs waiting for the owner's word: #696 (shelf cost on return / void; a newer patch replaces it), #525.
2. Built by Instinct, next: hidden-item names inside notifications (after #779), a devices-and-printers permission
   (Codex audit 4 P1-6), the M-001 series (needs a rebase on `cd8f373`), "one clock: remaining tests", Codex audit 4 P2s.
3. Findings of the 04/12 full review with no work at all yet (each checked against `develop` before starting):
   M-034 (purchase plan re-reads the branch's sales history on every open), M-043 (sold-out lots keep a stock_balances
   row forever), M-055 (invoices report computes the whole period for every page), M-056 (money summary loads every
   movement), M-059 (refund confirmation fields optional; touches `app/sales/service.py`, as #776 does), M-090
   (version optional on write paths).
4. Many old GitHub issues (#136, #139, #143, #144, #281, #291, #153, #206 …) are fixed in the code and still open, and
   the phase-2 repro tests in projects-hub `reviews/full-2026-12-04/phase2/tests` are stale. A fix is only proven missing
   by a new test that fails on `develop`.

## Test state
- CI `linux` and `windows` green on `cd8f373` (the Release 33 PR #783). Source: the PR's checks.
- In the Claude cloud workspace `httpx` is not installed (6 tests error there), `test_search_build_speed`'s timing ratio
  fails there on `develop` too, and a shallow clone must fetch two old commits for `test_signed_update_transition`.

## Where things are
- Gates and percentage: `docs/STATUS.md`. One block per project: `docs/STATE.md`.
- Updates: `docs/UPDATE.md` (a separate updates repository: section M-063), `docs/SMART_UPDATE.md`. Security:
  `docs/SECURITY.md` (audit anchor, and how often the whole audit chain is read). E-Stock move: `docs/ESTOCK_IMPORT.md`.

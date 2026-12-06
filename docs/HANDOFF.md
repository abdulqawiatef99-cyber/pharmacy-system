# HANDOFF — technical state and queue for coding agents

No rules here: every rule is in `docs/OWNER_RULES.md`. This file is overwritten, never appended as a log (old
logs live only in git history). Every line below names where it comes from, so it can be re-checked.
Written 05/12/2026 from `develop` @ `acdeb3dc` (#634). Anything marked "live" changes by the hour: read it again
from GitHub before relying on it.

## State at acdeb3dc
- `develop` @ `acdeb3dc` = merge of #634 (draft save with a version check). Source: `git log -1 acdeb3dc`.
- `main` @ `acf46c79` = merge of #635, "Release 18" (05/12 15:04 +0200); before it `b879ca11` #631 "Release 17.1" and
  `09156ce1` #627 "release 17". Source: `git log --first-parent origin/main`. `develop` @ `acdeb3dc` is an ancestor of
  `main`; `main` is not an ancestor of `develop` (`git merge-base --is-ancestor main develop` fails): each release is a
  `develop` → `main` PR and `main` keeps its own merge commits. Issue #104 ("main has 12 commits not on develop") is still open (live).
- Update channels are the pre-releases `update-main` and `update-develop`; `update-bundle.yml` deletes and
  recreates the tag on every merge (`gh release delete ... --cleanup-tag`, lines 121-123). `installer-latest`
  still points at `b433c319` (22/11) and is never rebuilt; `installer-review` is the manual review build
  (`windows-installer.yml`, `workflow_dispatch` only). Source: `git tag -l`, the two workflow files.
- Patch base: `patches/payment-change-v2` is built for tree `4a6e57d7` = `0af8664b` + the message-dictionary patch
  (`dictionary-87-combined-b6f9500a`, sha256 `fe908c0ea39d0ac9a7edaf63305ce508b5656a47cb9ec87bb33efc9d0fc5525b`), and it
  applies after it, not on a bare `0af8664b`. Without the dictionary in, its refusals call `msg()` keys that do not
  exist: `app/core/messages.py` answers an unknown key with the key itself, so the cashier reads
  `sale.change_payment_reason` on screen instead of the sentence. Apply the dictionary first, then this patch.
- Last migration on this base: `app/migrations/0059_sale_payment_change.sql` (payment-method change, owner 05/12).
  `0058` is claimed by the search-43 patch (`0058_supplier_return_lines_item_index.sql`, not on `develop` yet), so
  this one took `0059`. The next free number is `0060`.
- `app/version.py` says `0.4.0`. That string is the code version, not the release number: releases are counted by
  the merge titles on `main` ("Release 18").
- Merged on `develop` after #629 (`git log --first-parent ff415cba..acdeb3dc`): #632, #633, #628, #630, #626, #634.
  Tags (`git ls-remote --tags origin`, live): `update-develop` @ `acdeb3dc`, `update-main` @ `acf46c79`.
- 104 PRs merged into `develop` between `12629e3` (the old HANDOFF base, 28/11) and `acdeb3dc`
  (`git log --first-parent 12629e3..acdeb3dc`; all 104 are "Merge pull request" commits). The big ones: the 44-patch night stack #625 (security, speed,
  purchasing, Arabic messages), returns part 2 #601, Hikma hospital store #620 (migration 0055), the release
  blockers #590-#593, the signed-release end-to-end test #598, #605 (own window only on the pharmacy PCs), #622 (launcher says when
  the program cannot start), and the rules reset (`OWNER_RULES.md`).
- The program has been the pharmacy's live cashier since 21/11 (`docs/STATUS.md`). The Heikal PC becomes the
  main PC on move day; the steps are in the manager's project file `claude/heikal-move-coordination.md` (not in
  this repo).

## Queue (live: read GitHub and the night plan)
1. Tonight's build plan: `plans/master-2026-12-05.md` (not on origin when this was written; sections 2 and 2b),
   one branch and one patch per item, builder and reviewer never the same agent (section 6).
2. PRs that wait for the owner's word, all open on 05/12: #524 (supplier payment discount capped at what is
   owed), #525 (credit sale as a per-user permission), #526 (shift opening balance against the float left,
   draft), #567 (cap a no-invoice supplier return at the item cost). Nothing in the repo decides them.
3. Owner decision still open in an issue: #299 (odd piastres at shift close). Issue #487 (mixed-tender refund)
   is still open although `0052_mixed_refunds.sql` and #503 are merged.
3b. Free-goods (bonus-only) purchase invoice: refused at approval, not at draft save. `app/purchasing/validation.py`
   `impossible_line()` yields `positive_cost` for a line whose paid amount is zero, and `validate()` yields `qty_invalid`
   for a line with qty <= 0. Neither code is in `ACKNOWLEDGEABLE`, so no override with a written reason exists.
   `Purchases.approve()` (`app/purchasing/service.py`) raises `Conflict(code="has_blocking_issues")` before anything is
   written. A bonus-only DRAFT can still be saved. Where the rule came from: the owner's own answer, passed on by the
   manager; nothing in the repo (docs, issues) records the decision itself, only the code enforces it.
4. Release `develop` → `main` is a PR; the last one is #635. Who merges it is in `OWNER_RULES.md`, not here.

## Test state
- Not measured by this pass. The full-suite run on a base is plan item G (`H-38a`, report under `reviews/`).
  Do not copy a test count from an older file (`PROGRESS.md` and the old STATUS lines are history).
- `tests/test_invoices_report.py::test_filters` was listed here as intermittent on 28/11. This pass did not
  re-run it, so the line is dropped; the flaky-test fixes on record are #212 and #607 (slow-request log test).

## Where things are
- Gates and percentage: `docs/STATUS.md`. One block per project: `docs/STATE.md` (added by the same pass, once merged).
- E-Stock move: `docs/ESTOCK_IMPORT.md`. Install and update: `docs/INSTALL.md`, `docs/UPDATE.md`,
  `docs/SMART_UPDATE.md`.

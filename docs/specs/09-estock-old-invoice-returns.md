# 09 — Return against an old E-Stock invoice (ج1, P0)

Backend only (`app/sales/estock_returns.py`): no API route, no screen yet (they follow when `app/api/app.py`
and `app/web/*` are free). Money and stock path: Codex reviews it; tests first.

## Why
After the move, a customer brings back an item bought in E-Stock. The invoice is not a program sale (it lives
in the read-only archive, `estock-archive.sqlite`), so `Sales.return_items` cannot take it, and the program
must not refund more than was paid, put stock back twice, or lose track of what E-Stock already returned.

## Inputs
`return_items(db, ctx, estock_sales_id, lines, *, reason, key)`
- `lines`: `{line_key: base_units}`. `line_key` is the E-Stock line id (`details_id`) of the local sales lines
  (`Sales_details` when it was read, else `Branches_sales_details` of `co_inf.branch_id`), as `invoice_lines()` lists it.
- `reason`: at least 3 letters (as program returns).
- `key`: the caller's idempotency key (required). The same key for the same invoice returns the first result and
  writes nothing.

## Rules
1. **Find the line** in the archive, through `estock_archive.open_for(path, ctx.org_id)` (another pharmacy reads
   nothing). The item is the program item mapped from `product_id` (`map_items`); an unmapped item is refused.
2. **Quantity sold** in base units = `amount / (how many of the sold unit make one box) x pack_size` of the program
   item (whole units only; a fraction that is not whole units is refused, never rounded). `amount` counts the unit that
   was SOLD, at that unit's price: 3 sachets of a 24-sachet box are 3 base units, not 72 (`dataimport/estock_units.py`,
   checked on the pharmacy's history 22/12/2026). A unit that neither the column nor the price tells plainly is refused
   the same way. The cost of a base unit is the line's `buy_price` taken to the same unit.
3. **Already returned** = E-Stock's own returns of that line: its `back_amount`, plus its share of what the
   invoice's `Back_Sales_details` hold for that product beyond the product's lines' own `back_amount` (the
   documents name the product, not the line: the rest is spread over the product's lines in order, once, never
   on each line), in boxes, x pack; plus the program's returns of that line (the units in the audit records of its
   returns, so a service line, which has no stock movement, counts too). A return above what is left is refused.
   A return has a unit of its own (24 sachets sold, the box back as 1): its `back_unit_change`, else the unit that does
   not give back more than was sold, at the price it was sold at (a document's `back_price` is the money of all that
   came back, checked on the pharmacy's history). If neither says it, the line is refused.
   A program return recorded before 22/12/2026 counted a sachet as a box's units (its record has no `in_sold_units`):
   it is divided by the sold units in a box.
4. **Value** of the returned units: the line's net (`total_sell`, else `amount x sell_price - disc_money`) x
   units / units sold, half up to the piaster; the return that empties the line refunds exactly what is left of
   the line's net, so all returns of a line add up to its net, never a piaster more.
5. **Money back the same way it came in**, never more than was received:
   - the invoice's parts: card/wallet = `network_money`; cash = `bill_cash - money_change`, capped at net - card;
     on account = net - cash - card (never negative);
   - each part is reduced by what was already refunded from it: E-Stock returns of the invoice (`Back_sales_header`
     net, taken from the account part first, then cash, then card) and the program's earlier returns (their audit
     records);
   - the refund goes to the account part first (a debt is reduced, never turned into cash), then cash (a drawer
     movement `refund`, an open shift is required), then card (recorded; the money goes back to the card outside);
   - if the refund is larger than what is left of all parts, the return is refused.
   - The account part needs the invoice's customer mapped to a program customer (`map_customers`).
6. **Stock back** into the item's batch for that E-Stock batch: batch number `store-counter` (as the import),
   expiry = the line's `exp_date` (its first of a month is the month's end, as the move stores it), cost per base unit = `buy_price / pack` (6 decimals, as the import). Service
   items take no stock.
7. **Permissions**: `sales.return`; the E-Stock cashier is never the current user, so `sales.return_others`;
   older than the return window (`return_window_days`): `sales.return_late`; an item of a no-return category
   (`categories.no_return`, e.g. fridge, personal use): `sales.return_restricted`, as program returns.
8. **One audit record** `estock.sale_return` (entity `estock_sale`, id = the invoice) with the return id, key,
   lines, line refunds, the parts refunded and the total, inside the same transaction as every write.

9. **Rows set apart at the move** (values no pharmacy can have, `q_<table>`): an invoice with such a row of its own, a
   line or a return, is refused until the owner reviews it. A row whose invoice number cannot be read holds nobody else
   when it is a sale's head or line (this invoice has its own, and an unknown line would only add to what may come back).
   When it is a return, it holds the invoices it can belong to: the one its other half names (the return's head for a
   line, its lines for a head), as long as that invoice holds its product; else those that hold its product and were not
   sold after it came back; all of them when it says nothing readable. Where the old program marks the sold line at every
   return (every readable return document, twenty or more, has a mark on its line), an invoice with no mark on its lines
   is free, and one with a mark stays held: how much of it is this row's, and its money, are not known. Before 22/12/2026
   one such row refused every old invoice (40 of 40 tried on the pharmacy's PC).
10. **The hospital's claim** (`hikma_claim.claim`): the old invoices of its branches were claimed by hand before the move, so
   what came off the account for one of them is taken off the claim of the period the return was made in, on the line of
   the earlier claims' returns: cost and half the margin for the pharmacy's goods, half the margin for the hospital's own.
   What was paid at the counter was never claimed and takes nothing off.
   The goods were the hospital's own only when all of it is known: the invoice is of a branch of the hospital this pharmacy
   bills; its store had stock in the table the move read (`import_runs.report.source`, kept in the archive); and the move took
   none of it (every row it took says its store, `import_rows.raw`; a lot's number may be missing and proves nothing). Anything
   less, a store that was empty included, and the goods are the pharmacy's. That it bills the hospital is known before its
   first claim is recorded: the hospital's store is open, or a branch's customer was chosen by hand, or a claim is on record;
   the old program's codes alone (50, 10) do not say it. The hospital's goods go back into a lot of the hospital's, never onto
   the pharmacy's shelf or its average cost, and the return's record says whose they were (`owner`).
11. **The reports of the day** (`day_returns`): the return counts on the day it was made, as any return of an earlier invoice, by
   the way its money went back and with the cost its goods had: the day's review, the sale screen, the sales report, the
   profit, the returns report, the staff's report, the check before the close and the owner's summary of the shift. The
   reports that go by invoice do not carry it, for its invoice is not among theirs.

## Not here
Supplier returns against an old E-Stock purchase (same pattern over `Purchase_details`), screens, receipts.

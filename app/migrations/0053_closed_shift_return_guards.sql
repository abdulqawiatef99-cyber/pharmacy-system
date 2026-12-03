-- A closed shift and a recorded return are history: the database refuses to rewrite them (like cash_movements).
-- Allowed on purpose: closing an open shift sets its fields once; float_left is set once after close (NULL -> value);
-- an exchange sets a return row's exchange_offset once (0 -> value). A migration that rebuilds either table
-- must create these triggers again.

CREATE TRIGGER cash_shift_closed_no_reopen BEFORE UPDATE OF status ON cash_shifts
WHEN OLD.status = 'closed' AND NEW.status IS NOT 'closed'
BEGIN
    SELECT RAISE(ABORT, 'a closed shift cannot be reopened');
END;

CREATE TRIGGER cash_shift_closed_money_fixed
BEFORE UPDATE OF opening_cash, expected_cash, counted_cash, difference, counted_detail, float_left ON cash_shifts
WHEN OLD.status = 'closed' AND (
       NEW.opening_cash IS NOT OLD.opening_cash
    OR NEW.expected_cash IS NOT OLD.expected_cash
    OR NEW.counted_cash IS NOT OLD.counted_cash
    OR NEW.difference IS NOT OLD.difference
    OR NEW.counted_detail IS NOT OLD.counted_detail
    OR (OLD.float_left IS NOT NULL AND NEW.float_left IS NOT OLD.float_left))
BEGIN
    SELECT RAISE(ABORT, 'a closed shift''s money is final');
END;

CREATE TRIGGER cash_shift_closed_no_delete BEFORE DELETE ON cash_shifts
WHEN OLD.status = 'closed'
BEGIN
    SELECT RAISE(ABORT, 'a closed shift cannot be deleted');
END;

CREATE TRIGGER sale_returns_no_delete BEFORE DELETE ON sale_returns
BEGIN
    SELECT RAISE(ABORT, 'sale_returns rows cannot be deleted');
END;

CREATE TRIGGER sale_returns_money_fixed
BEFORE UPDATE OF id, org_id, sale_id, total, rounding, refund_method, part_of, exchange_offset ON sale_returns
WHEN NEW.id IS NOT OLD.id
  OR NEW.org_id IS NOT OLD.org_id
  OR NEW.sale_id IS NOT OLD.sale_id
  OR NEW.total IS NOT OLD.total
  OR NEW.rounding IS NOT OLD.rounding
  OR NEW.refund_method IS NOT OLD.refund_method
  OR NEW.part_of IS NOT OLD.part_of
  OR (OLD.exchange_offset <> 0 AND NEW.exchange_offset IS NOT OLD.exchange_offset)
BEGIN
    SELECT RAISE(ABORT, 'a return''s money is final');
END;

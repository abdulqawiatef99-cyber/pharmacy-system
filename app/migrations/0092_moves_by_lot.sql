-- What a lot of the hospital's store came in at, and whether anything ever moved on a lot, is asked by the lot alone: at every line of that store
-- that is sold, returned or loaded (app/inventory/hospital_store.py). No index named the lot, so each question read the pharmacy's whole ledger and
-- sorted it, with the write lock held (tests/test_moves_by_lot.py).
-- Only the moves that have a lot stand in it: a question about the whole ledger cannot be answered from it, and keeps the plan it had.
-- An index only: no table and no row changes.
CREATE INDEX IF NOT EXISTS ix_moves_lot ON stock_movements(org_id, batch_id) WHERE batch_id IS NOT NULL;

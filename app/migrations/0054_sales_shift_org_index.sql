-- M-013: without planner statistics (ADR-017) SQLite picked ix_sales_customer (org_id) for the per-shift sales
-- count in the shift closings report and scanned every sale of the org once per shift. An index that holds both
-- equalities (shift_id, org_id) is the better key by shape, so the default plan uses it. Index only: no data change.
CREATE INDEX IF NOT EXISTS ix_sales_shift_org ON sales(shift_id, org_id);

-- The owner's first screen asks at every opening what one day was: its voids, what customers paid and what was allowed to them, what suppliers
-- allowed. «مراجعة اليوم» and «الربح» asked the same rarely, and read the whole history of the pharmacy for it (tests/test_perf_queries.py).
-- Indexes only: no table and no row changes.
CREATE INDEX IF NOT EXISTS ix_sales_voided ON sales(org_id, branch_id, voided_at) WHERE sale_no IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_customer_ledger_day ON customer_ledger(org_id, kind, created_at);
CREATE INDEX IF NOT EXISTS ix_supplier_ledger_day ON supplier_ledger(org_id, kind, created_at);

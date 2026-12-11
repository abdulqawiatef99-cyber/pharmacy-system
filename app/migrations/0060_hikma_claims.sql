-- M-109: the Hikma claim the pharmacy issued for a branch and a period. Until now the claim was only computed and
-- the screen warned that an old period's returns could be deducted twice; nothing recorded which period was issued.
-- One branch never has two issued claims over the same days (an overlap is refused unless the owner regenerates the
-- issued one on purpose, with a reason), so a return a claim deducted can never be deducted by a second claim.
-- A correction replaces the row and the audit log keeps the figures before and after.
CREATE TABLE IF NOT EXISTS hikma_claims (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    branch TEXT NOT NULL,
    date_from TEXT NOT NULL,                 -- YYYY-MM-DD, the local day
    date_to TEXT NOT NULL,
    customer_id TEXT,
    total INTEGER NOT NULL,                  -- what the hospital owes, piastres, the claim's one rounding
    due INTEGER NOT NULL,                    -- the period's dues before the advance
    previous_returns INTEGER NOT NULL DEFAULT 0,
    advance INTEGER NOT NULL DEFAULT 0,
    net INTEGER NOT NULL DEFAULT 0,
    invoices INTEGER NOT NULL DEFAULT 0,
    note TEXT,                               -- the reason, when the owner regenerated an issued claim
    snapshot TEXT,                           -- the two stores' value/cost/margin/due, JSON, as issued
    created_by TEXT,
    created_at TEXT NOT NULL,
    updated_by TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_hikma_claims_period ON hikma_claims (org_id, branch, date_from, date_to);

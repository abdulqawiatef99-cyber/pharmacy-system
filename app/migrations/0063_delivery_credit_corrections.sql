-- 0063 a delivery invoice saved as cash by mistake, corrected to credit on the customer's account
-- (owner 14/12/2026). One row per corrected invoice: what was cash, what went on the account, which state
-- the delivery was in, and what happened to the drawer. Append-only, like the ledgers it sits next to.

CREATE TABLE delivery_credit_corrections (
    sale_id       TEXT PRIMARY KEY REFERENCES sales(id),          -- an invoice is corrected once
    org_id        TEXT NOT NULL REFERENCES organizations(id),
    customer_id   TEXT NOT NULL REFERENCES customers(id),
    cash_amount   INTEGER NOT NULL CHECK (cash_amount > 0),       -- piasters the invoice carried as cash
    credit_amount INTEGER NOT NULL CHECK (credit_amount > 0),     -- piasters put on the account (cash less its rounding)
    rounding      INTEGER NOT NULL DEFAULT 0,                     -- the cash rounding the invoice had; credit is exact
    state_before  TEXT NOT NULL CHECK (state_before IN ('out','delivered','settled')),
    -- none: no cash was ever recorded; reversed: the wrong cash was taken back out of the open shift that held it;
    -- closed_shift: the shift that held it is closed, its figures are final, nothing is written to any drawer
    drawer        TEXT NOT NULL CHECK (drawer IN ('none','reversed','closed_shift')),
    shift_id      TEXT REFERENCES cash_shifts(id),                -- the shift that held the wrong cash
    over_limit    INTEGER NOT NULL DEFAULT 0 CHECK (over_limit IN (0,1)),
    reason        TEXT NOT NULL,
    created_by    TEXT NOT NULL,
    approved_by   TEXT,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX ix_delivery_credit_corrections_shift ON delivery_credit_corrections(org_id, shift_id);

CREATE TRIGGER delivery_credit_corrections_no_update BEFORE UPDATE ON delivery_credit_corrections
BEGIN
    SELECT RAISE(ABORT, 'delivery_credit_corrections is append-only');
END;

CREATE TRIGGER delivery_credit_corrections_no_delete BEFORE DELETE ON delivery_credit_corrections
BEGIN
    SELECT RAISE(ABORT, 'delivery_credit_corrections is append-only');
END;

-- the new permission is the owner's and the manager's only; everyone else stays without it
UPDATE roles SET permissions = json_insert(permissions, '$[#]', 'sales.delivery_to_credit')
 WHERE is_system = 1 AND code IN ('owner','manager')
   AND NOT EXISTS (SELECT 1 FROM json_each(roles.permissions) WHERE value = 'sales.delivery_to_credit');

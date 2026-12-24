-- 0089: expired medicines go back to the supplier (request 112; decision 715 of 2026 of the Egyptian Drug Authority). Two new
-- empty tables and one column; nothing is moved. Nothing writes here until the owner opens the switch.
--
-- A request: what one supplier was asked, on one day, to take. Its days are counted from `requested_on`.
CREATE TABLE expired_requests (
    id           TEXT PRIMARY KEY,
    org_id       TEXT NOT NULL REFERENCES organizations(id),
    branch_id    TEXT NOT NULL REFERENCES branches(id),
    request_no   INTEGER NOT NULL,
    supplier_id  TEXT NOT NULL REFERENCES suppliers(id),
    requested_on TEXT NOT NULL,
    created_by   TEXT NOT NULL REFERENCES users(id),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    received_on  TEXT,                                       -- the day on the supplier's receipt, and its number
    receipt_no   TEXT,
    return_id    TEXT REFERENCES supplier_returns(id),       -- the return in the books; none when he took nothing
    closed_by    TEXT REFERENCES users(id),
    closed_at    TEXT,
    cancelled_by TEXT REFERENCES users(id),
    cancelled_at TEXT,
    UNIQUE (org_id, branch_id, request_no)
);
CREATE INDEX ix_expired_requests_open ON expired_requests(org_id, branch_id, closed_at, cancelled_at);

-- The register the decision asks for (article 3): one row for what was put apart of one lot, from one receipt. The units stay in
-- the stock balance until the supplier takes them.
CREATE TABLE expired_register (
    id               TEXT PRIMARY KEY,
    org_id           TEXT NOT NULL REFERENCES organizations(id),
    branch_id        TEXT NOT NULL REFERENCES branches(id),
    item_id          TEXT NOT NULL REFERENCES items(id),
    batch_id         TEXT NOT NULL REFERENCES batches(id),
    qty_base         INTEGER NOT NULL CHECK (qty_base > 0),
    expiry_date      TEXT NOT NULL,
    box_batch        TEXT NOT NULL,                          -- the maker's number, as printed on the box
    supplier_id      TEXT REFERENCES suppliers(id),          -- NULL: nobody knows yet; such a row cannot be asked for
    purchase_line_id TEXT REFERENCES purchase_invoice_lines(id),
    invoice_no       TEXT,
    invoice_date     TEXT,
    source           TEXT NOT NULL CHECK (source IN ('program','archive','typed')),
    set_aside_by     TEXT NOT NULL REFERENCES users(id),
    set_aside_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    request_id       TEXT REFERENCES expired_requests(id),
    taken_base       INTEGER CHECK (taken_base IS NULL OR taken_base BETWEEN 0 AND qty_base),
    undone_by        TEXT REFERENCES users(id),
    undone_at        TEXT
);
-- A line of a return whose units no invoice of this program brought (the move, a count), though the lot also holds some that one
-- did: the supplier's invoices keep theirs.
ALTER TABLE supplier_return_lines ADD COLUMN no_invoice INTEGER NOT NULL DEFAULT 0 CHECK (no_invoice IN (0, 1));
CREATE INDEX ix_expired_register_lot ON expired_register(org_id, branch_id, item_id, batch_id);
CREATE INDEX ix_expired_register_request ON expired_register(request_id);

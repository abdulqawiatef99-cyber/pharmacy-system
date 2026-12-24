-- Two cards of one item made one card (owner's list of 23/12/2026; built switched off: app/catalog/merge_items.py).
-- One row for each merge: the card that went (`gone_id`) answers with the one that stayed (`kept_id`) until it is taken back
-- (`undone_at`). `moved` remembers what was pointed at the other card and which lots moved, so taking it back is exact.
-- The stock itself moves in the ledger (transfer_out / transfer_in with ref_type 'item_merge'); nothing old is rewritten.
CREATE TABLE IF NOT EXISTS item_merges (
    id         TEXT PRIMARY KEY,
    org_id     TEXT NOT NULL REFERENCES organizations(id),
    gone_id    TEXT NOT NULL REFERENCES items(id),
    kept_id    TEXT NOT NULL REFERENCES items(id),
    moved      TEXT NOT NULL,                    -- JSON
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    undone_by  TEXT,
    undone_at  TEXT,
    CHECK (gone_id <> kept_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_item_merges_live ON item_merges(org_id, gone_id) WHERE undone_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_item_merges_kept ON item_merges(org_id, kept_id);

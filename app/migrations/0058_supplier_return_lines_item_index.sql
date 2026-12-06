-- Idea 43 (Codex P1): the top-bar search matches a supplier return by the items that went back on it, and
-- supplier_return_lines had no index on item_id, so every keystroke scanned the whole lines table.
CREATE INDEX IF NOT EXISTS ix_supplier_return_lines_item ON supplier_return_lines(item_id);

-- Request (أ) (owner 08/12/2026): an increase counted without a lot on an item that has an expired or recalled lot
-- used to block the whole count, and the screen's message («أعد العدّ بالتشغيلة») named a path the count screen did
-- not have. The counter now picks one of the item's own lots on the count screen, and the increase is posted on that
-- lot at approval. The choice belongs to the count session and the item's item-level line, so a recount of the same
-- item keeps it; a second choice replaces the first.
CREATE TABLE IF NOT EXISTS count_line_batches (
    id         TEXT PRIMARY KEY,
    org_id     TEXT NOT NULL REFERENCES organizations(id),
    session_id TEXT NOT NULL REFERENCES count_sessions(id) ON DELETE CASCADE,
    item_id    TEXT NOT NULL REFERENCES items(id),
    batch_key  TEXT NOT NULL REFERENCES batches(id),   -- the lot the increase of this line is booked on
    chosen_by  TEXT NOT NULL,
    chosen_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_count_line_batch ON count_line_batches(session_id, item_id);

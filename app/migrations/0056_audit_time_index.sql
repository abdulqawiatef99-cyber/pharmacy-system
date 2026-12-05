-- M-053 / M-023: the day health's "newest audit row", its voids count and the unit-changes report read audit_log by time or
-- by (action, time); with only ix_audit_org_entity they walked every audit row of the pharmacy (573,820 rows: 450-540 ms
-- warm, 2 s cold). ix_audit_org_action_at serves the per-action periods (action before at, so the other per-action
-- lookups, e.g. the drawer opening, keep their own index: tests/test_perf_queries.py). ix_audit_at serves the newest row
-- (ORDER BY at DESC LIMIT 1, same answer as max(at)); it starts with at so no org-wide lookup chooses it.
-- The idempotency prune deletes by created_at; without an index that was a whole-table scan under the write lock.
-- Indexes only: no data change. Once a database has this migration an older program refuses to open it, so keep them.
CREATE INDEX IF NOT EXISTS ix_audit_org_action_at ON audit_log(org_id, action, at);
CREATE INDEX IF NOT EXISTS ix_audit_at ON audit_log(at);
CREATE INDEX IF NOT EXISTS ix_idempotency_created ON idempotency_keys(created_at);

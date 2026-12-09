-- SD-04b: a real counter for sign-in attempts, including the ones the ceiling refuses.
-- A refused attempt never reaches the password check, so it writes no audit row: a screen built on the log
-- counted 10 where 12 were tried. Additive only: one new table, no existing table is touched, no data moved.
-- The count belongs to one pharmacy: an attempt on an account that belongs to one pharmacy is that pharmacy's
-- business, and an attempt on a name that belongs to none - or to more than one - carries no org and is never
-- shown on any pharmacy's screen. '' is that "no pharmacy" value: never a real org id, never displayed.
CREATE TABLE IF NOT EXISTS login_attempts (
    org_id     TEXT NOT NULL DEFAULT '',    -- '' = the account belongs to no pharmacy, or to more than one
    ip         TEXT NOT NULL,
    account    TEXT NOT NULL,               -- the username as typed, lowercased - not the display name
    minute     TEXT NOT NULL,               -- UTC minute, 'YYYY-MM-DDTHH:MM' - the slice the audit screen groups by
    failed     INTEGER NOT NULL DEFAULT 0,  -- the password was checked and was wrong
    refused    INTEGER NOT NULL DEFAULT 0,  -- the ceiling refused it before the check, so no audit row exists
    PRIMARY KEY (org_id, ip, account, minute)
);

-- the cap query walks the newest minutes first (ORDER BY minute DESC ... OFFSET 50 000); without this index that
-- sort cost about 10.8 ms per new row at the cap, with it 0.4 ms (measured 09/12 on 50 000 rows).
CREATE INDEX IF NOT EXISTS ix_login_attempts_minute ON login_attempts(minute);

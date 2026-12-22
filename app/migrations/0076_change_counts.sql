-- عدّ الفكة الدوري (المالك 22/12/2026: «نظام دوري لعد الفكه و التصرف فيها»). إضافة فقط: جدول واحد جديد، ولا جدول
-- قديم يتغيّر. سجل معلومة: لا يغيّر رصيد الخزينة ولا المتوقع ولا أي حركة نقدية، فتبديل فئة بفئة لا يغيّر المجموع.
--
-- counted_json: كم ورقة أو عملة من كل فئة (100 جنيه فأقل). target_json: المطلوب من كل فئة وقت العدّ كما ضبطه
-- المالك، محفوظًا مع العدّ حتى لا يتغيّر معنى سطر قديم إذا غيّر المطلوب بعده.
CREATE TABLE IF NOT EXISTS change_counts (
    id           TEXT PRIMARY KEY,
    org_id       TEXT NOT NULL REFERENCES organizations(id),
    branch_id    TEXT NOT NULL REFERENCES branches(id),
    register_id  INTEGER NOT NULL,
    counted_json TEXT NOT NULL,
    target_json  TEXT NOT NULL,
    total        INTEGER NOT NULL CHECK (total >= 0),
    short        INTEGER NOT NULL CHECK (short >= 0),
    extra        INTEGER NOT NULL CHECK (extra >= 0),
    note         TEXT,
    created_by   TEXT NOT NULL REFERENCES users(id),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS ix_change_counts_register ON change_counts (org_id, branch_id, register_id, created_at);

CREATE TRIGGER change_counts_no_update BEFORE UPDATE ON change_counts
BEGIN
    SELECT RAISE(ABORT, 'change_counts is append-only');
END;

CREATE TRIGGER change_counts_no_delete BEFORE DELETE ON change_counts
BEGIN
    SELECT RAISE(ABORT, 'change_counts is append-only');
END;

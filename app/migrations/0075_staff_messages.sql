-- رسائل ومهام بين الموظفين داخل البرنامج (المالك 22/12/2026: «شات من شخص للتاني داخل البرنامج، أكلم المساعد
-- أديله مهمات في الشغل وأعرف هو شاف الرسالة ولا لا»). إضافة فقط: جدول واحد جديد، ولا جدول قديم يتغيّر ولا
-- بيانات تنتقل، ولا صلة له بمخزون ولا بفلوس.
--
-- الرسالة لشخص واحد، ونصها لا يتغيّر بعد كتابته. ما يُكتب بعدها أوقات فقط: seen_at أول مرة فتحها من وصلته،
-- وللمهمة done_at (علّمها من وصلته) أو cancelled_at (ألغاها من كتبها). والمفتوحة هي التي ليس لها أي منهما.
CREATE TABLE IF NOT EXISTS staff_messages (
    id           TEXT PRIMARY KEY,
    org_id       TEXT NOT NULL REFERENCES organizations(id),
    from_user    TEXT NOT NULL REFERENCES users(id),
    to_user      TEXT NOT NULL REFERENCES users(id),
    kind         TEXT NOT NULL DEFAULT 'message' CHECK (kind IN ('message', 'task')),
    body         TEXT NOT NULL,
    due_date     TEXT,                    -- يوم المهمة المطلوب، أو فارغ
    reply_to_id  TEXT REFERENCES staff_messages(id),
    seen_at      TEXT,
    done_at      TEXT,
    cancelled_at TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK (from_user <> to_user),
    CHECK (kind = 'task' OR (due_date IS NULL AND done_at IS NULL AND cancelled_at IS NULL)),
    CHECK (done_at IS NULL OR cancelled_at IS NULL)
);
CREATE INDEX IF NOT EXISTS ix_staff_messages_to ON staff_messages (org_id, to_user, from_user);
CREATE INDEX IF NOT EXISTS ix_staff_messages_from ON staff_messages (org_id, from_user, to_user);

-- كشكول النواقص: المكان الذي يكتب فيه الموظفون من حساباتهم ما ينقص على الرف، بالكلام والصورة، بدل مجموعة
-- الواتساب (المالك 14/12/2026: «هنضيف عليه شيء زي مجموعة الواتساب، اسمه كشكول النواقص»). رسالة لكل سطر
-- باسم صاحبها ووقتها، وصورها معها، وزر يحوّل الرسالة إلى صنف في قائمة النواقص الموجودة. لا صلة له بأي خدمة
-- خارجية: النص في قاعدة البرنامج والصور ملفات على قرص جهاز الصيدلية، ولا يُرسل شيء إلى أي مكان.
-- إضافة فقط: جدولان جديدان، ولا جدول قديم يتغيّر ولا بيانات تنتقل.
CREATE TABLE IF NOT EXISTS shortage_book_messages (
    id                TEXT PRIMARY KEY,
    org_id            TEXT NOT NULL REFERENCES organizations(id),
    user_id           TEXT NOT NULL REFERENCES users(id),
    body              TEXT NOT NULL DEFAULT '',      -- نص الرسالة كما كتبه صاحبها (فارغ = رسالة صور فقط)
    converted_item_id TEXT REFERENCES items(id),     -- الصنف الذي صارت إليه الرسالة؛ فارغ = لم تُحوَّل بعد
    converted_at      TEXT,
    converted_by      TEXT,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS ix_shortage_book_messages_time ON shortage_book_messages (org_id, created_at);

-- صور الرسالة: الملف نفسه في source_files (بصمته ومساره)، وهذا الجدول يربطه بالرسالة وبترتيبه داخلها.
CREATE TABLE IF NOT EXISTS shortage_book_images (
    id         TEXT PRIMARY KEY,
    org_id     TEXT NOT NULL REFERENCES organizations(id),
    message_id TEXT NOT NULL REFERENCES shortage_book_messages(id),
    file_id    TEXT NOT NULL REFERENCES source_files(id),
    position   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS ix_shortage_book_images_message ON shortage_book_images (org_id, message_id, position);

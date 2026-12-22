-- كشكول النواقص كشاشة محادثة (طلب المالك 21/12/2026 بصياغتنا: شكل محادثة زي الواتساب، ومعاه مساعد
-- يقترح الصنف والكمية ويقترح بس). إضافة فقط: عمود جديد على جدول الرسائل القائم، وثلاثة جداول جديدة، وسطر
-- ترحيل واحد للرسائل التي حُوِّلت قبل هذا التحديث. لا جدول قديم يتغيّر ولا بيانات تنتقل، والشاشة القديمة
-- تقرأ نفس الجداول كما هي.
--
-- reply_to_id: الرسالة التي يردّ عليها صاحبها (من نفس الصيدلية، ويتحقّق منه في الخدمة لا هنا).
ALTER TABLE shortage_book_messages ADD COLUMN reply_to_id TEXT;

-- التحويل صنفًا صنفًا: رسالة واحدة قد تذكر صنفين («أموكسيسيلين وبنادول»)، ولكل صنف سطره وحده: من حوّله،
-- ومتى، والكمية المطلوبة، وحالته في دورة الطلب. الرسالة تبقى سطرًا واحدًا في shortage_book_messages،
-- وهذا الجدول هو الذي يقول ماذا صار منها. الصنف الواحد مرة واحدة من الرسالة الواحدة (الفهرس الفريد أسفل).
CREATE TABLE IF NOT EXISTS shortage_book_conversions (
    id         TEXT PRIMARY KEY,
    org_id     TEXT NOT NULL REFERENCES organizations(id),
    message_id TEXT NOT NULL REFERENCES shortage_book_messages(id),
    item_id    TEXT NOT NULL REFERENCES items(id),
    qty        INTEGER,                -- الكمية المطلوبة بالعلب، أو فارغة إن لم تُكتب
    -- دورة الطلب: فارغة = حُوِّلت ولم تُعلَّم بعد. والعلامة بيد صاحب الصلاحية، ليست من فاتورة الشراء:
    -- الفاتورة المعتمدة قد تنزل ناقصة أو تُرجَع أو تُلغى، فوجود الصنف فيها اقتراح لا علامة (المسودة 21/12).
    -- «وصل جزئي» و«ملغي» محفوظان من الآن لدورة الطلب الكاملة، ولا تستعملهما شاشة M1.
    status     TEXT CHECK (status IS NULL OR status IN ('requested', 'partly_arrived', 'arrived', 'cancelled')),
    created_by TEXT NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    status_by  TEXT REFERENCES users(id),
    status_at  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_shortage_book_conversions_item
    ON shortage_book_conversions (org_id, message_id, item_id);
CREATE INDEX IF NOT EXISTS ix_shortage_book_conversions_message
    ON shortage_book_conversions (org_id, message_id, created_at);
CREATE INDEX IF NOT EXISTS ix_shortage_book_conversions_item_status
    ON shortage_book_conversions (org_id, item_id, status);

-- آخر مرة قرأ فيها شخص الكشكول: بها يُحسب عدّاد «ما لم يُقرأ» لكل شخص وحده.
CREATE TABLE IF NOT EXISTS shortage_book_reads (
    org_id       TEXT NOT NULL REFERENCES organizations(id),
    user_id      TEXT NOT NULL REFERENCES users(id),
    last_seen_id TEXT,
    last_seen_at TEXT,
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY (org_id, user_id)
);

-- اقتراح المساعد المحلي: صنف وكمية قرأهما من نص الرسالة. سجل فقط — لا يغيّر صنفًا ولا مخزونًا ولا ملاحظة،
-- والكتابة الحقيقية تبقى في convert() بيد صاحب الصلاحية. الرسالة الواحدة قد تُنتج أكثر من اقتراح (صنف لكل
-- اقتراح)، وكل اقتراح يُقبل أو يُرفض وحده. candidates_json مسقوف: أعلى ٥ أصناف رآها المطابق فقط، والصفوف
-- التي لم تُقبل تُمسح بعد ٩٠ يومًا (shortage_book.prune_suggestions).
CREATE TABLE IF NOT EXISTS shortage_assist_suggestions (
    id              TEXT PRIMARY KEY,
    org_id          TEXT NOT NULL REFERENCES organizations(id),
    message_id      TEXT NOT NULL REFERENCES shortage_book_messages(id),
    source          TEXT NOT NULL DEFAULT 'local',
    item_id         TEXT NOT NULL REFERENCES items(id),
    qty             INTEGER,
    score           INTEGER NOT NULL DEFAULT 0,
    candidates_json TEXT,
    outcome         TEXT NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending', 'accepted', 'rejected')),
    decided_by      TEXT,
    decided_at      TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS ix_shortage_assist_message
    ON shortage_assist_suggestions (org_id, message_id, outcome);
CREATE INDEX IF NOT EXISTS ix_shortage_assist_created
    ON shortage_assist_suggestions (org_id, outcome, created_at);

-- الرسائل التي حُوِّلت قبل هذا التحديث: كان لها عمود واحد (converted_item_id)، فيصير لكل واحدة سطر تحويل
-- بلا علامة (لم يعلّمها أحد بعد). المعرّف مشتق من معرّف الرسالة، فتطبيق الميجريشن مرتين لا يكرر شيئًا.
INSERT OR IGNORE INTO shortage_book_conversions (id, org_id, message_id, item_id, qty, status, created_by, created_at)
SELECT 'legacy-' || m.id, m.org_id, m.id, m.converted_item_id, NULL, NULL,
       coalesce(m.converted_by, m.user_id), coalesce(nullif(m.converted_at, ''), m.created_at)
FROM shortage_book_messages m
WHERE m.converted_item_id IS NOT NULL;

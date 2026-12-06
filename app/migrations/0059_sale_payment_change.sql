-- requires: foreign_keys_off
-- 0059 تغيير طريقة دفع فاتورة قبل قفل الشيفت (قرار المالك 05/12، المواصفة: صلاحية مستقلة، لحد قفل الشيفت،
-- نفس الإجمالي، سبب مكتوب، قيد عكسي + قيد جديد، وسجل تدقيق). الصفوف القديمة ما بتتلمسش: الحركة القديمة
-- بتتعكس بحركة عكسية، والدفعة القديمة بتتعلم بـsuperseded_by، والجديد بيتضاف جنبها.
--
-- 1) cash_movements: نوع حركة جديد 'payment_change' للدرج. SQLite ما بتعدّلش CHECK، فإعادة بناء الجدول
--    بنفس طريقة 0045: انسخ، امسح، غيّر الاسم، وأعد إنشاء الـindex والـtriggers (0053: أي إعادة بناء لازم
--    ترجّع الـtriggers). البيانات القديمة بتتنسخ كما هي.
CREATE TABLE cash_movements_next (
    id         TEXT PRIMARY KEY,
    org_id     TEXT NOT NULL REFERENCES organizations(id),
    shift_id   TEXT NOT NULL REFERENCES cash_shifts(id),
    amount     INTEGER NOT NULL CHECK (amount <> 0),    -- + into drawer, - out of drawer
    kind       TEXT NOT NULL CHECK (kind IN ('sale','refund','void','customer_payment','payout','deposit',
                                             'payment_change')),
    ref_id     TEXT,
    note       TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
INSERT INTO cash_movements_next (id, org_id, shift_id, amount, kind, ref_id, note, created_by, created_at)
SELECT id, org_id, shift_id, amount, kind, ref_id, note, created_by, created_at FROM cash_movements;
DROP TABLE cash_movements;
ALTER TABLE cash_movements_next RENAME TO cash_movements;
CREATE INDEX ix_cash_movements_shift ON cash_movements(shift_id);

CREATE TRIGGER cash_movements_no_update BEFORE UPDATE ON cash_movements
BEGIN
    SELECT RAISE(ABORT, 'cash_movements is append-only');
END;

CREATE TRIGGER cash_movements_no_delete BEFORE DELETE ON cash_movements
BEGIN
    SELECT RAISE(ABORT, 'cash_movements is append-only');
END;

-- 2) سجل تعديلات الدفع: كل تغيير صف واحد، فيه اللي كان واللي بقى والسبب ومين عمله ومين اعتمده.
--    Append-only: التعديل أو الحذف مرفوض من قاعدة البيانات نفسها.
CREATE TABLE sale_payment_changes (
    id            TEXT PRIMARY KEY,
    org_id        TEXT NOT NULL REFERENCES organizations(id),
    sale_id       TEXT NOT NULL REFERENCES sales(id),
    shift_id      TEXT REFERENCES cash_shifts(id),     -- شيفت الفاتورة وقت التغيير (بيان فقط؛ القيود نفسها في حركات الدرج)
    old_payments  TEXT NOT NULL,                        -- JSON: [{method, channel_id, amount}]
    new_payments  TEXT NOT NULL,                        -- JSON: نفس الشكل
    old_rounding  INTEGER NOT NULL DEFAULT 0,
    new_rounding  INTEGER NOT NULL DEFAULT 0,
    reason        TEXT NOT NULL,
    changed_by    TEXT NOT NULL,
    approver_id   TEXT,                                 -- موافقة معتمد بالPIN، لو حصلت
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX ix_sale_payment_changes_sale ON sale_payment_changes(sale_id);
CREATE INDEX ix_sale_payment_changes_org ON sale_payment_changes(org_id, created_at);

CREATE TRIGGER sale_payment_changes_no_update BEFORE UPDATE ON sale_payment_changes
BEGIN
    SELECT RAISE(ABORT, 'sale_payment_changes is append-only');
END;

CREATE TRIGGER sale_payment_changes_no_delete BEFORE DELETE ON sale_payment_changes
BEGIN
    SELECT RAISE(ABORT, 'sale_payment_changes is append-only');
END;

-- 3) صفوف sale_payments: القديمة تفضل بمبلغها وطريقتها وتتعلم بـsuperseded_by (رقم التغيير)، والجديدة
--    تتضاف بـchange_id. كل قارئ للمدفوعات بيقرأ superseded_by IS NULL، فالفاتورة تتحسب مرة واحدة بس.
ALTER TABLE sale_payments ADD COLUMN superseded_by TEXT;
ALTER TABLE sale_payments ADD COLUMN change_id TEXT;
CREATE INDEX ix_sale_payments_sale_live ON sale_payments(sale_id, superseded_by);

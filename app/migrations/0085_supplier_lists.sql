-- الليستة والمقارنة: ليستة أسعار كل مورد (الاسم والسعر والخصم كما كتبها هو) مربوطة بأصناف الصيدلية، حتى تظهر
-- خصومات الموردين للصنف الواحد جنب بعضها قبل الطلب (المالك 22/12/2026: «عاوزين نظبط الطلبيات بنظام الليسته و
-- المقارنة»). للقراءة والاقتراح فقط: لا سعر يتغيّر، ولا مخزون يتحرك، ولا شيء يُرسل إلى أي مورد.
-- إضافة فقط: جدولان جديدان، ولا جدول قديم يتغيّر ولا بيانات تنتقل.
CREATE TABLE IF NOT EXISTS supplier_lists (
    id          TEXT PRIMARY KEY,
    org_id      TEXT NOT NULL REFERENCES organizations(id),
    supplier_id TEXT NOT NULL REFERENCES suppliers(id),
    list_date   TEXT NOT NULL,                        -- يوم الليستة عند المورد
    file_name   TEXT NOT NULL DEFAULT '',
    file_sha256 TEXT NOT NULL,                        -- الملف نفسه لنفس المورد ونفس اليوم لا يُحفظ مرتين
    columns     TEXT NOT NULL DEFAULT '{}',           -- الأعمدة كما اعتُمدت، لتُقرأ ليستته التالية بها
    status      TEXT NOT NULL DEFAULT 'current' CHECK (status IN ('current','replaced','removed')),
    line_count  INTEGER NOT NULL DEFAULT 0,
    created_by  TEXT REFERENCES users(id),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
-- ليستة سارية واحدة لكل مورد: الأحدث تحل محل التي قبلها
CREATE UNIQUE INDEX IF NOT EXISTS ux_supplier_lists_current ON supplier_lists (org_id, supplier_id)
    WHERE status = 'current';

CREATE TABLE IF NOT EXISTS supplier_list_lines (
    id           TEXT PRIMARY KEY,
    org_id       TEXT NOT NULL REFERENCES organizations(id),
    list_id      TEXT NOT NULL REFERENCES supplier_lists(id),
    line_no      INTEGER NOT NULL,
    raw_name     TEXT NOT NULL,
    name_norm    TEXT NOT NULL,
    raw_code     TEXT,
    raw_barcode  TEXT,
    public_price INTEGER,                             -- بالقروش كما في الليستة؛ فارغ = غير مكتوب
    net_price    INTEGER,                             -- صافي العلبة قبل البونص، بالقروش
    shown_bp     INTEGER,                             -- الخصم المكتوب، بجزء من عشرة آلاف
    real_bp      INTEGER,                             -- الخصم الحقيقي بعد البونص؛ فارغ = لا يُحسب
    offer_qty    INTEGER NOT NULL DEFAULT 0,          -- «10+2»: عشرة مدفوعة…
    offer_bonus  INTEGER NOT NULL DEFAULT 0,          -- …واثنان مجانًا؛ صفر = لا بونص
    offer_note   TEXT,                                -- بونص مكتوب بطريقة لا تُحسب، يُعرض كما هو
    expiry_date  TEXT,
    problem      TEXT,                                -- سبب استبعاد السعر من الترشيح؛ فارغ = سليم
    match_status TEXT NOT NULL DEFAULT 'new'
                 CHECK (match_status IN ('new','auto','confirmed','suggested','unmatched','none')),
    match_method TEXT,
    match_score  REAL,
    item_id      TEXT REFERENCES items(id)
);
CREATE INDEX IF NOT EXISTS ix_supplier_list_lines_state ON supplier_list_lines (org_id, list_id, match_status, line_no);
CREATE INDEX IF NOT EXISTS ix_supplier_list_lines_item ON supplier_list_lines (org_id, item_id, list_id);

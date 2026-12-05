-- 0057 قياس وتسجيل تكلفة قراءة فواتير المورد بالذكاء الاصطناعي (بند 10 للمالك 05/12 02:09:
-- «تكلفة كل فاتورة تتقاس وتتكتب»). كل قراءة ناجحة لصورة أو PDF ممسوح تُكتب هنا بنموذجها
-- وتوكنزها وتكلفتها التقديرية بالدولار (من جدول الأسعار في purchasing/extractors.py).
-- الملفات المنظمة (Excel / CSV / PDF نصي) مجانية أصلًا ولا تُسجَّل، والقراءة الفاشلة لا تُسجَّل
-- ولا تُحتسب من الحد الشهري. cost_micros يبقى NULL لو النموذج غير موجود في جدول الأسعار.
-- التكلفة عدد صحيح بالميكرو-دولار (1e-6 دولار) لا REAL: جمعها دقيق مهما كتر القراءات
-- (مراجع PR 626: الكسر العشري المدوَّر لـ5 أرقام كان بيضيع قيمة ويتحرّك في الجمع).
CREATE TABLE ai_usage_log (
    id            TEXT PRIMARY KEY,
    org_id        TEXT NOT NULL REFERENCES organizations(id),
    invoice_id    TEXT,                          -- مسودة فاتورة الشراء الناتجة عن القراءة
    feature       TEXT NOT NULL,                 -- 'ai_extraction'
    provider      TEXT NOT NULL,                 -- 'anthropic'
    model         TEXT,
    kind          TEXT,                          -- image | pdf
    input_tokens  INTEGER,
    output_tokens INTEGER,
    cost_micros   INTEGER,                       -- تقدير من جدول الأسعار بميكرو-دولار؛ NULL لنموذج غير مسعّر
    duration_ms   INTEGER,
    created_at    TEXT NOT NULL,
    created_by    TEXT
);
CREATE INDEX idx_ai_usage_log_org_time ON ai_usage_log(org_id, created_at);

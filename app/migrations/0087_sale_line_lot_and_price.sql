-- سطر البيع: الصلاحية التي اختارها البائع، والسعر الذي تغيّر لهذا السطر وحده (المالك 23/12/2026). إضافة فقط: أعمدة جديدة
-- فارغة، ولا سطر قديم يتغيّر معناه: الفارغ = الأقرب صلاحية بنفسه، والسعر المسجل كما هو.
--
-- lot_key: رقم التشغيلة التي رُبط بها السطر (batches.id)، أو '' لرصيد بلا تشغيلة. lot_by: من اختارها.
-- price_set: سعر العلبة لهذا السطر بالقروش. price_was: سعرها المسجل وقت التغيير. price_by: من غيّره. price_note: ما كتبه.
-- sale_allocations.list_price: السعر المسجل للعلبة وقت البيع، إذا بيعت بسعر غيره.
ALTER TABLE sale_lines ADD COLUMN lot_key TEXT;
ALTER TABLE sale_lines ADD COLUMN lot_by TEXT REFERENCES users(id);
ALTER TABLE sale_lines ADD COLUMN price_set INTEGER CHECK (price_set IS NULL OR price_set > 0);
ALTER TABLE sale_lines ADD COLUMN price_was INTEGER;
ALTER TABLE sale_lines ADD COLUMN price_by TEXT REFERENCES users(id);
ALTER TABLE sale_lines ADD COLUMN price_note TEXT;
ALTER TABLE sale_allocations ADD COLUMN list_price INTEGER;

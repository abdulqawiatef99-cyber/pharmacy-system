-- 0086: علبة مكتوب عليها 1/2027 تتباع لحد آخر يناير.
-- إي ستوك كان بيحفظ الشهر المكتوب على العلبة كأول يوم فيه (01/01/2027)، والنقل حفظه يوم مش شهر، فالبرنامج كان بيوقف
-- بيع العلبة من يوم 2 في الشهر. التشغيلات اللي دخلت رصيد افتتاحي من ملف وتاريخها أول يوم في شهر بقت آخر يوم فيه، بدقة شهر.
-- لا كمية بتتحرك ولا سعر ولا تكلفة، ولا تاريخ كتبه شخص من على العلبة بيتغيّر.
--
-- A lot is left as it is when the same item already has the same number at the new date (and price variant): two lots
-- would become one, and which units are which could not be told apart (correct_expiry refuses the same case).
-- An audit row written by SQL carries no link of the hash chain (seq is NULL), as the rows older than 0010 do.
-- The way back, by hand, from the date each audit row keeps:
--   UPDATE batches SET expiry_precision='day', expiry_date=(SELECT json_extract(before_json,'$.expiry_date') FROM audit_log
--   WHERE entity_id=batches.id AND json_extract(after_json,'$.migration')='0086') WHERE id IN (SELECT entity_id FROM audit_log
--   WHERE action='batch.expiry_correct' AND json_extract(after_json,'$.migration')='0086');
INSERT INTO audit_log (id, org_id, action, entity_type, entity_id, before_json, after_json)
SELECT lower(hex(randomblob(16))), b.org_id, 'batch.expiry_correct', 'batch', b.id,
       json_object('batch_no', b.batch_no, 'expiry_date', b.expiry_date, 'expiry_precision', 'day', 'item_id', b.item_id),
       json_object('expiry_date', date(b.expiry_date, '+1 month', '-1 day'), 'expiry_precision', 'month', 'migration', '0086',
                   'reason', 'المكتوب على العلبة شهر: تتباع لحد آخره')
FROM batches b
WHERE b.expiry_precision = 'day' AND b.expiry_date = date(b.expiry_date, 'start of month')
  AND b.id IN (SELECT batch_id FROM stock_movements WHERE ref_type = 'import_run' AND movement_type = 'opening')
  AND b.id NOT IN (SELECT entity_id FROM audit_log WHERE action = 'batch.expiry_correct')          -- a person read the box and wrote its day
  AND NOT EXISTS (SELECT 1 FROM batches o WHERE o.org_id = b.org_id AND o.item_id = b.item_id AND o.batch_no = b.batch_no
                  AND o.price_variant = b.price_variant AND o.expiry_date = date(b.expiry_date, '+1 month', '-1 day'));
UPDATE batches SET expiry_precision = 'month', expiry_date = date(expiry_date, '+1 month', '-1 day')
WHERE id IN (SELECT entity_id FROM audit_log WHERE action = 'batch.expiry_correct' AND json_extract(after_json, '$.migration') = '0086');

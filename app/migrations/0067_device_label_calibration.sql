-- 0067 (0066 is claimed by the pending purchase-VAT patch on patches/all):
-- M-024: the label calibration belongs to the device that prints it. The gap, the vertical shift, the labels
-- per Windows page, the printer's DPI, the flip and the job variant sat in the pharmacy's one receipt record,
-- so a second till printed with the first till's numbers (and the pain shows when the pharmacy's device is
-- swapped). Each till now keeps its own.
ALTER TABLE registers ADD COLUMN label_gap INTEGER CHECK (label_gap IS NULL OR (label_gap BETWEEN 0 AND 10));
ALTER TABLE registers ADD COLUMN label_shift REAL CHECK (label_shift IS NULL OR (label_shift BETWEEN -10 AND 10));
ALTER TABLE registers ADD COLUMN label_rows INTEGER CHECK (label_rows IS NULL OR (label_rows BETWEEN 1 AND 4));
ALTER TABLE registers ADD COLUMN label_dpi INTEGER CHECK (label_dpi IS NULL OR (label_dpi IN (203, 300)));
ALTER TABLE registers ADD COLUMN label_flip INTEGER CHECK (label_flip IS NULL OR (label_flip IN (0, 1)));
ALTER TABLE registers ADD COLUMN label_variant TEXT;

-- Every device that exists today keeps exactly the numbers it prints with now (the pharmacy's record).
CREATE TEMP TABLE receipt_calibration AS
    SELECT org_id, CASE WHEN json_valid(value) THEN value END AS record
      FROM org_settings WHERE key = 'receipt';

UPDATE registers SET
    label_gap = coalesce(json_extract((SELECT record FROM receipt_calibration c WHERE c.org_id = registers.org_id), '$.label_gap'), 2),
    label_shift = coalesce(json_extract((SELECT record FROM receipt_calibration c WHERE c.org_id = registers.org_id), '$.label_shift'), 0),
    label_rows = coalesce(json_extract((SELECT record FROM receipt_calibration c WHERE c.org_id = registers.org_id), '$.label_rows'), 1),
    label_dpi = coalesce(json_extract((SELECT record FROM receipt_calibration c WHERE c.org_id = registers.org_id), '$.label_dpi'), 203),
    label_flip = coalesce(json_extract((SELECT record FROM receipt_calibration c WHERE c.org_id = registers.org_id), '$.label_flip'), 0),
    label_variant = coalesce(json_extract((SELECT record FROM receipt_calibration c WHERE c.org_id = registers.org_id), '$.label_variant'), 'current');

DROP TABLE receipt_calibration;

-- The pharmacy's record keeps the program defaults: a device added later starts here, never at another
-- device's numbers. (A device that never saved a calibration of its own reads these defaults.)
UPDATE org_settings SET value = json_set(value, '$.label_gap', 2, '$.label_shift', 0, '$.label_rows', 1,
                                         '$.label_dpi', 203, '$.label_flip', json('false'), '$.label_variant', 'current')
WHERE key = 'receipt' AND json_valid(value);

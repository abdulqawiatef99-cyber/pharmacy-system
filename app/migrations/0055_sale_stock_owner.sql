-- 0055 which store an invoice takes its stock from (owner 04/12/2026): the pharmacy's (default) or the Hikma
-- hospital's own store (batches owned by the hospital, 0039), sold on a Hikma branch customer's invoice only.
-- Chosen per invoice before its first line (app/sales/service.py). Ships through the smart update.
ALTER TABLE sales ADD COLUMN stock_owner TEXT NOT NULL DEFAULT 'pharmacy' CHECK (stock_owner IN ('pharmacy','hospital'));

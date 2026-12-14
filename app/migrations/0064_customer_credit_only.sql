-- 0064 a customer who always buys on his account («آجل فقط», owner 14/12/2026): his invoice is credit, and
-- any other payment is refused unless the owner or a manager accepts it with a written reason.
ALTER TABLE customers ADD COLUMN credit_only INTEGER NOT NULL DEFAULT 0 CHECK (credit_only IN (0,1));

-- the new permission is the owner's and the manager's only; everyone else stays without it
UPDATE roles SET permissions = json_insert(permissions, '$[#]', 'customers.credit_only')
 WHERE is_system = 1 AND code IN ('owner','manager')
   AND NOT EXISTS (SELECT 1 FROM json_each(roles.permissions) WHERE value = 'customers.credit_only');

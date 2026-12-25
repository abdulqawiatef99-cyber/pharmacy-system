-- 0088: the cost of the box that left (owner 23/12/2026; docs/DECISIONS.md ADR-032). Two new empty tables; no old table
-- changes and nothing is moved. Nothing writes here and nothing reads here until the owner opens the switch: then both
-- are filled from the stock ledger, which stays the truth, and they can be made again from it at any time.
--
-- A layer: units that arrived on one of the pharmacy's own lots, at the cost of their own invoice. Never changed after it
-- is written; only `qty_left` is counted down (and up, when what left comes back).
CREATE TABLE cost_layers (
    id          INTEGER PRIMARY KEY,         -- the order of arrival: the first layer of a lot is the first to leave
    org_id      TEXT NOT NULL REFERENCES organizations(id),
    branch_id   TEXT NOT NULL REFERENCES branches(id),
    item_id     TEXT NOT NULL REFERENCES items(id),
    batch_key   TEXT NOT NULL,               -- the lot, '' for stock with none (as in stock_balances)
    movement_id TEXT NOT NULL REFERENCES stock_movements(id),
    qty         INTEGER NOT NULL CHECK (qty > 0),
    unit_cost   TEXT,                        -- EGP per base unit, decimal text; NULL: nobody knows it
    basis       TEXT NOT NULL CHECK (basis IN ('invoice','old','estimate')),
    qty_left    INTEGER NOT NULL CHECK (qty_left BETWEEN 0 AND qty)
);
CREATE INDEX ix_cost_layers_lot ON cost_layers(org_id, branch_id, item_id, batch_key, id);
CREATE INDEX ix_cost_layers_open ON cost_layers(org_id, branch_id, item_id, batch_key, id) WHERE qty_left > 0;
CREATE INDEX ix_cost_layers_move ON cost_layers(movement_id);

CREATE TRIGGER cost_layers_fixed BEFORE UPDATE OF id, org_id, branch_id, item_id, batch_key, movement_id, qty, unit_cost, basis ON cost_layers
BEGIN
    SELECT RAISE(ABORT, 'a cost layer is never changed');
END;

-- What each stock movement took from each layer: one row for each layer, never one figure for two. Below zero: units that
-- came back to the layer they had left.
CREATE TABLE cost_takes (
    id          INTEGER PRIMARY KEY,
    org_id      TEXT NOT NULL REFERENCES organizations(id),
    layer_id    INTEGER NOT NULL REFERENCES cost_layers(id),
    movement_id TEXT NOT NULL REFERENCES stock_movements(id),
    qty         INTEGER NOT NULL CHECK (qty <> 0),
    unit_cost   TEXT,                        -- what they left at: the layer's cost, or the average of that moment when it has none
    estimated   INTEGER NOT NULL DEFAULT 0 CHECK (estimated IN (0,1))
);
CREATE INDEX ix_cost_takes_move ON cost_takes(movement_id);
CREATE INDEX ix_cost_takes_layer ON cost_takes(layer_id);

CREATE TRIGGER cost_takes_fixed BEFORE UPDATE ON cost_takes
BEGIN
    SELECT RAISE(ABORT, 'what a movement took is never changed');
END;

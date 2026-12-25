-- The account's own list of attribute keys that keyword search looks in, as a JSON array; NULL means the defaults.

ALTER TABLE accounts ADD COLUMN searchable_attributes TEXT;

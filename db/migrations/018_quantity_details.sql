-- Quantity provenance is stock-specific. Never replace original units with estimates.
ALTER TABLE inventory_items ADD COLUMN quantity_details_json TEXT NOT NULL DEFAULT '{}'
  CHECK (jsonb_typeof(quantity_details_json::jsonb) = 'object');

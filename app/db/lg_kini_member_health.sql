-- For LG_KINI installations that predate the member health codebook.
ALTER TABLE kini_private.members
    ADD COLUMN IF NOT EXISTS health_status text NOT NULL DEFAULT 'unknown'
        CHECK (health_status IN ('unknown', 'none', 'declared')),
    ADD COLUMN IF NOT EXISTS health_conditions jsonb NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(health_conditions) = 'array'
            AND (health_status = 'declared') = (jsonb_array_length(health_conditions) > 0));

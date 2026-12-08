-- Bound the receipt journal to fixed 16 MiB upload chunks; no existing data is rewritten.
ALTER TABLE tool_files ADD COLUMN chunk_hashes JSONB NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(chunk_hashes)='array' AND jsonb_array_length(chunk_hashes)<=128);

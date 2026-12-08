-- Actual input format is discovered by the worker, not trusted from the filename.
ALTER TABLE tool_files ADD COLUMN source_format TEXT;

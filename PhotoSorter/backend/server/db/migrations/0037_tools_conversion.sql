-- Tools are independent of batches; a single FIFO entry per attempt.
CREATE TABLE tool_jobs (
 id UUID PRIMARY KEY,
 owner_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
 profile JSONB NOT NULL,
 state TEXT NOT NULL DEFAULT 'uploading' CHECK (state IN ('uploading','queued','running','completed','completed_with_errors','deleting','delete_failed','expired','deleted')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 finished_at TIMESTAMPTZ,
 expires_at TIMESTAMPTZ,
 error TEXT,
 expire_only BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX tool_jobs_owner ON tool_jobs(owner_id,created_at DESC);
CREATE TABLE tool_files (
 id UUID PRIMARY KEY,
 job_id UUID NOT NULL REFERENCES tool_jobs(id) ON DELETE CASCADE,
 filename TEXT NOT NULL,
 output_name TEXT NOT NULL,
 kind TEXT NOT NULL CHECK (kind IN ('image','video')),
 size BIGINT NOT NULL CHECK (size>0),
 received BIGINT NOT NULL DEFAULT 0 CHECK (received>=0 AND received<=size),
 finalized BOOLEAN NOT NULL DEFAULT false,
 output_size BIGINT,
 action TEXT,
 error TEXT
);
CREATE INDEX tool_files_job ON tool_files(job_id);
CREATE TABLE tool_settings (
 id INTEGER PRIMARY KEY CHECK(id=1),
 retention_hours INTEGER NOT NULL DEFAULT 24 CHECK(retention_hours BETWEEN 1 AND 720)
);
INSERT INTO tool_settings(id) VALUES(1);
ALTER TABLE work_queue ADD COLUMN tool_job_id UUID REFERENCES tool_jobs(id) ON DELETE CASCADE;
ALTER TABLE work_queue DROP CONSTRAINT work_queue_payload_check;
ALTER TABLE work_queue ADD CONSTRAINT work_queue_payload_check CHECK (
 (kind='fo_processing' AND fo_run_id IS NOT NULL AND reference_job_id IS NULL AND media_batch_id IS NULL AND reference_deletion_id IS NULL AND tool_job_id IS NULL)
 OR (kind='reference_preparation' AND reference_job_id IS NOT NULL AND fo_run_id IS NULL AND media_batch_id IS NULL AND reference_deletion_id IS NULL AND tool_job_id IS NULL)
 OR (kind='media_preparation' AND media_batch_id IS NOT NULL AND media_total_count IS NOT NULL AND fo_run_id IS NULL AND reference_job_id IS NULL AND reference_deletion_id IS NULL AND tool_job_id IS NULL)
 OR (kind='reference_deletion' AND reference_deletion_id IS NOT NULL AND fo_run_id IS NULL AND reference_job_id IS NULL AND media_batch_id IS NULL AND tool_job_id IS NULL)
 OR (kind='tool_conversion' AND tool_job_id IS NOT NULL AND media_total_count IS NOT NULL AND fo_run_id IS NULL AND reference_job_id IS NULL AND media_batch_id IS NULL AND reference_deletion_id IS NULL)
);
CREATE UNIQUE INDEX tool_queue_active ON work_queue(tool_job_id) WHERE kind='tool_conversion' AND state IN ('queued','running');
CREATE INDEX tool_queue_history ON work_queue(tool_job_id,seq DESC);

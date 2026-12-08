-- Independent temporary conversion jobs; existing rows and FIFO kinds remain intact.
CREATE TABLE tool_jobs (
 id UUID PRIMARY KEY,
 owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
 name TEXT NOT NULL,
 photo_profile JSONB NOT NULL,
 video_profile JSONB NOT NULL,
 state TEXT NOT NULL DEFAULT 'uploading' CHECK(state IN ('uploading','queued','running','completed','completed_with_errors','deleting','delete_failed','expired')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 finished_at TIMESTAMPTZ,
 expires_at TIMESTAMPTZ,
 current_file TEXT,
 progress DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK(progress BETWEEN 0 AND 100),
 eta_seconds DOUBLE PRECISION,
 error TEXT,
 expire_only BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX tool_jobs_owner ON tool_jobs(owner_id,created_at DESC);
CREATE INDEX tool_jobs_cleanup ON tool_jobs(state,expires_at,updated_at);
CREATE TABLE tool_files (
 id UUID PRIMARY KEY,
 job_id UUID NOT NULL REFERENCES tool_jobs(id) ON DELETE CASCADE,
 ordinal INTEGER NOT NULL,
 name TEXT NOT NULL,
 source_ext TEXT NOT NULL,
 output_name TEXT NOT NULL,
 target_ext TEXT NOT NULL,
 media_kind TEXT NOT NULL CHECK(media_kind IN ('photo','video')),
 declared_size BIGINT NOT NULL CHECK(declared_size>0),
 received BIGINT NOT NULL DEFAULT 0 CHECK(received>=0 AND received<=declared_size),
 output_limit BIGINT NOT NULL CHECK(output_limit>0),
 output_bytes BIGINT CHECK(output_bytes>=0 AND output_bytes<=output_limit),
 state TEXT NOT NULL DEFAULT 'uploading' CHECK(state IN ('uploading','ready','publishing','completed','failed')),
 action TEXT CHECK(action IN ('keep','converted','remux')),
 error TEXT,
 UNIQUE(job_id,ordinal), UNIQUE(job_id,output_name)
);
CREATE INDEX tool_files_job_state ON tool_files(job_id,state);
CREATE TABLE tool_settings (
 singleton BOOLEAN PRIMARY KEY DEFAULT true CHECK(singleton),
 retention_hours INTEGER NOT NULL DEFAULT 24 CHECK(retention_hours BETWEEN 1 AND 168)
);
INSERT INTO tool_settings DEFAULT VALUES;
ALTER TABLE work_queue ADD COLUMN tool_job_id UUID REFERENCES tool_jobs(id) ON DELETE CASCADE;
CREATE UNIQUE INDEX work_queue_tool_active ON work_queue(tool_job_id) WHERE tool_job_id IS NOT NULL AND state IN ('queued','running');
ALTER TABLE work_queue DROP CONSTRAINT work_queue_payload_check;
ALTER TABLE work_queue ADD CONSTRAINT work_queue_payload_check CHECK (
 (kind='fo_processing' AND fo_run_id IS NOT NULL AND reference_job_id IS NULL AND media_batch_id IS NULL AND reference_deletion_id IS NULL AND tool_job_id IS NULL)
 OR (kind='reference_preparation' AND reference_job_id IS NOT NULL AND fo_run_id IS NULL AND media_batch_id IS NULL AND reference_deletion_id IS NULL AND tool_job_id IS NULL)
 OR (kind='media_preparation' AND media_batch_id IS NOT NULL AND media_total_count IS NOT NULL AND fo_run_id IS NULL AND reference_job_id IS NULL AND reference_deletion_id IS NULL AND tool_job_id IS NULL)
 OR (kind='reference_deletion' AND reference_deletion_id IS NOT NULL AND fo_run_id IS NULL AND reference_job_id IS NULL AND media_batch_id IS NULL AND tool_job_id IS NULL)
 OR (kind='tool_conversion' AND tool_job_id IS NOT NULL AND fo_run_id IS NULL AND reference_job_id IS NULL AND media_batch_id IS NULL AND reference_deletion_id IS NULL)
);

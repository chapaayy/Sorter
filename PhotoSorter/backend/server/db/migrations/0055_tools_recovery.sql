-- Prevent a delayed retried POST from resurrecting an explicitly cancelled job.
CREATE TABLE tool_cancelled_ids (
 owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 job_id UUID NOT NULL,
 cancelled_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(owner_id,job_id)
);
CREATE INDEX tool_cancelled_age ON tool_cancelled_ids(cancelled_at);
ALTER TABLE tool_jobs ADD COLUMN recovery_attempts INTEGER NOT NULL DEFAULT 0 CHECK(recovery_attempts>=0);

-- Add the sanctions screening columns to an existing database. Safe to re-run.
ALTER TABLE kyc_submissions
    ADD COLUMN IF NOT EXISTS sanctions_status       VARCHAR(16),
    ADD COLUMN IF NOT EXISTS sanctions_list_version VARCHAR(64),
    ADD COLUMN IF NOT EXISTS sanctions_screening    TEXT;

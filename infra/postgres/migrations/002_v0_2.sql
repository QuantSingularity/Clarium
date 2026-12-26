-- Upgrade a database created by the v0.1 init.sql. Safe to run more than once.
-- Audit events written by v0.1 used unkeyed hashes and will not verify.
-- Afterwards run `python -m src.tools.rotate_keys` to encrypt existing values.
BEGIN;

ALTER TABLE kyc_submissions
    ADD COLUMN IF NOT EXISTS jurisdiction VARCHAR(8) NOT NULL DEFAULT 'US';
ALTER TABLE kyc_submissions
    ALTER COLUMN full_name       TYPE TEXT,
    ALTER COLUMN date_of_birth   TYPE TEXT,
    ALTER COLUMN document_number TYPE TEXT,
    ALTER COLUMN ocr_raw         TYPE TEXT,
    ALTER COLUMN reviewer_notes  TYPE TEXT;

ALTER TABLE kyc_submissions
    ADD COLUMN IF NOT EXISTS document_fingerprint VARCHAR(64),
    ADD COLUMN IF NOT EXISTS file_digest          VARCHAR(64),
    ADD COLUMN IF NOT EXISTS fraud_signals        JSON;
CREATE INDEX IF NOT EXISTS ix_kyc_document_fingerprint
    ON kyc_submissions(document_fingerprint);
CREATE INDEX IF NOT EXISTS ix_kyc_file_digest ON kyc_submissions(file_digest);

ALTER TABLE aml_checks
    ADD COLUMN IF NOT EXISTS sender_name       TEXT,
    ADD COLUMN IF NOT EXISTS counterparty_name TEXT,
    ADD COLUMN IF NOT EXISTS jurisdiction      VARCHAR(64) NOT NULL DEFAULT 'US',
    ADD COLUMN IF NOT EXISTS amount_usd        NUMERIC(18,4),
    ADD COLUMN IF NOT EXISTS pep_screened      BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE aml_checks ALTER COLUMN pep_match_details TYPE TEXT;

DROP INDEX IF EXISTS idx_aml_transaction;
CREATE UNIQUE INDEX IF NOT EXISTS uq_aml_transaction ON aml_checks(transaction_id);

ALTER TABLE webhook_registrations ALTER COLUMN secret TYPE TEXT;

ALTER TABLE audit_events
    ADD COLUMN IF NOT EXISTS chain_id SMALLINT NOT NULL DEFAULT 0,
    ALTER COLUMN ip_address TYPE VARCHAR(45);

CREATE TABLE IF NOT EXISTS audit_chain_head (
    id          INT PRIMARY KEY,
    event_count BIGINT      NOT NULL DEFAULT 0,
    last_hash   VARCHAR(64),
    head_mac    VARCHAR(64) NOT NULL
);

COMMIT;

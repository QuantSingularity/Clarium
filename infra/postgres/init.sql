-- Clarium RegTech Compliance Module - Database Schema

-- -- KYC ----------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS kyc_submissions (
    id              SERIAL PRIMARY KEY,
    user_id         VARCHAR(256)  NOT NULL UNIQUE,
    status          VARCHAR(32)   NOT NULL DEFAULT 'pending',
    -- status: pending | processing | verified | rejected | review
    full_name       TEXT,
    date_of_birth   TEXT,
    nationality     VARCHAR(8),     -- ISO 3166-1 alpha-2
    document_type   VARCHAR(64),    -- passport | national_id | driving_license
    document_number TEXT,
    document_uri    TEXT,           -- path to uploaded file
    jurisdiction    VARCHAR(8)    NOT NULL DEFAULT 'US',
    ocr_raw         TEXT,          -- raw OCR output
    document_fingerprint VARCHAR(64),
    file_digest     VARCHAR(64),
    fraud_signals   JSON,
    ocr_confidence  FLOAT,
    identity_score  FLOAT,          -- computed composite score 0-1
    reviewer_notes  TEXT,
    sanctions_status       VARCHAR(16),  -- NULL: screening was not required
    sanctions_list_version VARCHAR(64),  -- SHA-256 of the list files used
    sanctions_screening    TEXT,         -- encrypted result and matches
    submitted_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    verified_at     TIMESTAMPTZ,
    rejected_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_kyc_document_fingerprint
    ON kyc_submissions(document_fingerprint);
CREATE INDEX IF NOT EXISTS ix_kyc_file_digest ON kyc_submissions(file_digest);

CREATE INDEX IF NOT EXISTS idx_kyc_status  ON kyc_submissions(status);
CREATE INDEX IF NOT EXISTS idx_kyc_user    ON kyc_submissions(user_id);

-- -- AML ----------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS aml_checks (
    id                  BIGSERIAL PRIMARY KEY,
    transaction_id      VARCHAR(256) NOT NULL,
    user_id             VARCHAR(256),
    amount              NUMERIC(18,4) NOT NULL,
    currency            VARCHAR(8)   NOT NULL DEFAULT 'USD',
    source_country      VARCHAR(8),
    destination_country VARCHAR(8),
    sender_name         TEXT,
    counterparty_name   TEXT,
    jurisdiction        VARCHAR(64)   NOT NULL DEFAULT 'US',
    amount_usd          NUMERIC(18,4),
    pep_screened        BOOLEAN      NOT NULL DEFAULT FALSE,
    risk_score          FLOAT        NOT NULL DEFAULT 0,
    flagged             BOOLEAN      NOT NULL DEFAULT FALSE,
    flag_reasons        JSONB        DEFAULT '[]',
    pep_match           BOOLEAN      NOT NULL DEFAULT FALSE,
    pep_match_details   TEXT,
    status              VARCHAR(32)  NOT NULL DEFAULT 'clear',
    -- status: clear | flagged | blocked | under_review | escalated | cleared
    checked_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    reviewed_at         TIMESTAMPTZ,
    reviewer_id         VARCHAR(256)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_aml_transaction ON aml_checks(transaction_id);
CREATE INDEX IF NOT EXISTS idx_aml_user        ON aml_checks(user_id);
CREATE INDEX IF NOT EXISTS idx_aml_flagged     ON aml_checks(flagged, checked_at DESC);

-- -- Audit Trail (tamper evident) -------------------------------------

CREATE TABLE IF NOT EXISTS audit_events (
    chain_id        SMALLINT    NOT NULL,
    id              BIGSERIAL PRIMARY KEY,
    entity_type     VARCHAR(64)  NOT NULL,   -- kyc | aml | webhook | admin
    entity_id       VARCHAR(256) NOT NULL,
    event_type      VARCHAR(128) NOT NULL,   -- e.g. kyc.submitted, aml.flagged
    actor_id        VARCHAR(256),            -- user or service that caused event
    payload         JSONB        NOT NULL DEFAULT '{}',
    ip_address      VARCHAR(45),
    prev_hash       VARCHAR(64),             -- hash of the previous event
    this_hash       VARCHAR(64) NOT NULL,    -- HMAC-SHA256 of this event
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_entity   ON audit_events(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_created  ON audit_events(created_at DESC);

-- One row per audit chain. The API creates them at startup because their HMAC
-- needs SECRET_KEY.
CREATE TABLE IF NOT EXISTS audit_chain_head (
    id              INT PRIMARY KEY,
    event_count     BIGINT      NOT NULL DEFAULT 0,
    last_hash       VARCHAR(64),
    head_mac        VARCHAR(64) NOT NULL
);

-- -- Webhook Registrations -----------------------------------------------------

CREATE TABLE IF NOT EXISTS webhook_registrations (
    id              SERIAL PRIMARY KEY,
    url             TEXT         NOT NULL,
    secret          TEXT,            -- HMAC secret for signature
    events          JSONB        NOT NULL DEFAULT '["*"]',
    -- e.g. ["kyc.verified","kyc.rejected"] or ["*"] for all
    is_active       BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id              BIGSERIAL PRIMARY KEY,
    webhook_id      INT          NOT NULL REFERENCES webhook_registrations(id) ON DELETE CASCADE,
    event_type      VARCHAR(128) NOT NULL,
    payload         JSONB        NOT NULL,
    status          VARCHAR(32)  NOT NULL DEFAULT 'pending',
    -- pending | delivered | failed | retrying
    attempts        INT          NOT NULL DEFAULT 0,
    response_code   INT,
    response_body   TEXT,
    next_retry_at   TIMESTAMPTZ,
    delivered_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_delivery_status ON webhook_deliveries(status, next_retry_at);

-- -- PEP List (Politically Exposed Persons) ------------------------------------

CREATE TABLE IF NOT EXISTS pep_list (
    id              SERIAL PRIMARY KEY,
    full_name       VARCHAR(512) NOT NULL,
    aliases         JSONB        DEFAULT '[]',
    country         VARCHAR(8),
    position        TEXT,
    risk_level      VARCHAR(16)  NOT NULL DEFAULT 'high',
    source          VARCHAR(128),
    added_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pep_name ON pep_list USING gin(to_tsvector('english', full_name));

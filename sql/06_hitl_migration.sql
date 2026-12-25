-- =============================================================================
-- 06_hitl_migration.sql - columns and review log for the HITL workflow
-- Run AFTER 05. Safe to re-run (IF NOT EXISTS everywhere).
-- Adds columns to reconciliation_exceptions and creates hitl_review_log.
-- =============================================================================

ALTER TABLE reconciliation_exceptions
    ADD COLUMN IF NOT EXISTS evidence_summary          TEXT    NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS supporting_tables_checked TEXT[]  NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS hitl_override_flag        BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS original_error_type       VARCHAR(60),
    ADD COLUMN IF NOT EXISTS investigation_source      VARCHAR(20) NOT NULL DEFAULT 'LLM',
    ADD COLUMN IF NOT EXISTS needs_attention           BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS review_round              INTEGER NOT NULL DEFAULT 1;

CREATE TABLE IF NOT EXISTS hitl_review_log (
    run_id        VARCHAR(64)  NOT NULL REFERENCES reconciliation_runs (run_id) ON DELETE CASCADE,
    review_round  INTEGER      NOT NULL,
    action        VARCHAR(20)  NOT NULL CHECK (action IN ('APPROVE', 'REJECT')),
    reviewed_by   VARCHAR(100) NOT NULL,
    feedback      TEXT         NOT NULL DEFAULT '',
    claim_numbers TEXT[]       NOT NULL DEFAULT '{}',
    reviewed_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (run_id, review_round)
);

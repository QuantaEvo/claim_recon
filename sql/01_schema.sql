-- =============================================================================
-- 01_schema.sql - Insurance Claim Reconciliation: core tables and indexes
-- Run in pgAdmin Query Tool, connected to your target database.
-- Safe to re-run (IF NOT EXISTS). Requires PostgreSQL 13+ (gen_random_uuid built in).
-- Run order: 01 -> 02 -> 03 -> 04 -> 05
-- =============================================================================

-- 1. ITD claim summaries (~1,000 rows)
CREATE TABLE IF NOT EXISTS claim_itd_summary (
    tpa_code            VARCHAR(20)   NOT NULL,
    claim_number        VARCHAR(50)   NOT NULL,
    claimant_number     VARCHAR(30)   NOT NULL,
    client_code         VARCHAR(20)   NOT NULL,
    claimant_name       VARCHAR(150)  NOT NULL,
    accident_date       DATE          NOT NULL,
    policy_number       VARCHAR(50)   NOT NULL,
    net_incurred        NUMERIC(14,2) NOT NULL,
    paid_amount         NUMERIC(14,2) NOT NULL DEFAULT 0.00,
    reserve_amount      NUMERIC(14,2) NOT NULL DEFAULT 0.00,
    expense_amount      NUMERIC(14,2) NOT NULL DEFAULT 0.00,
    recovery_amount     NUMERIC(14,2) NOT NULL DEFAULT 0.00,
    claim_status        VARCHAR(20)   NOT NULL CHECK (claim_status IN ('OPEN', 'CLOSED', 'REOPENED')),
    line_of_business    VARCHAR(40)   NOT NULL,
    currency            VARCHAR(3)    NOT NULL DEFAULT 'USD',
    data_load_timestamp TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tpa_code, claim_number)
);
CREATE INDEX IF NOT EXISTS idx_itd_tpa_client ON claim_itd_summary (tpa_code, client_code);
CREATE INDEX IF NOT EXISTS idx_itd_policy     ON claim_itd_summary (policy_number);

-- 2. Granular claim transactions (~20,000 rows)
CREATE TABLE IF NOT EXISTS claim_transactions (
    transaction_id      VARCHAR(64)   PRIMARY KEY,
    tpa_code            VARCHAR(20)   NOT NULL,
    claim_number        VARCHAR(50)   NOT NULL,
    claimant_number     VARCHAR(30)   NOT NULL,
    client_code         VARCHAR(20)   NOT NULL,
    claimant_name       VARCHAR(150)  NOT NULL,
    policy_number       VARCHAR(50)   NOT NULL,
    accident_date       DATE          NOT NULL,
    transaction_date    DATE          NOT NULL,
    transaction_type    VARCHAR(25)   NOT NULL CHECK (
        transaction_type IN ('PAYMENT', 'RESERVE', 'EXPENSE', 'RECOVERY', 'VOID_REVERSAL')
    ),
    net_incurred        NUMERIC(14,2) NOT NULL,
    transaction_status  VARCHAR(20)   NOT NULL CHECK (
        transaction_status IN ('POSTED', 'PENDING', 'VOIDED', 'FAILED_BATCH')
    ),
    batch_id            VARCHAR(50)   NOT NULL,
    data_load_timestamp TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_txn_tpa_claim  ON claim_transactions (tpa_code, claim_number);
CREATE INDEX IF NOT EXISTS idx_txn_tpa_client ON claim_transactions (tpa_code, client_code);
CREATE INDEX IF NOT EXISTS idx_txn_batch_id   ON claim_transactions (batch_id);
CREATE INDEX IF NOT EXISTS idx_txn_load_ts    ON claim_transactions (data_load_timestamp);

-- 3. ETL batch ingestion log
CREATE TABLE IF NOT EXISTS etl_batch_log (
    batch_id            VARCHAR(50)   PRIMARY KEY,
    tpa_code            VARCHAR(20)   NOT NULL,
    source_table        VARCHAR(50)   NOT NULL,
    load_status         VARCHAR(20)   NOT NULL CHECK (
        load_status IN ('SUCCESS', 'PARTIAL', 'FAILED', 'DELAYED')
    ),
    record_count        INTEGER       NOT NULL DEFAULT 0,
    expected_count      INTEGER       NOT NULL DEFAULT 0,
    load_timestamp      TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    error_message       TEXT
);
CREATE INDEX IF NOT EXISTS idx_etl_tpa_status ON etl_batch_log (tpa_code, load_status);

-- 4. Manual claim adjustments audit
CREATE TABLE IF NOT EXISTS claim_adjustments_audit (
    adjustment_id       VARCHAR(50)   PRIMARY KEY,
    tpa_code            VARCHAR(20)   NOT NULL,
    claim_number        VARCHAR(50)   NOT NULL,
    adjustment_type     VARCHAR(40)   NOT NULL,
    adjustment_amount   NUMERIC(14,2) NOT NULL,
    reason_code         VARCHAR(40)   NOT NULL,
    applied_in_itd      BOOLEAN       NOT NULL DEFAULT FALSE,
    applied_in_txn      BOOLEAN       NOT NULL DEFAULT FALSE,
    adjusted_by         VARCHAR(100)  NOT NULL,
    adjusted_at         TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_adj_tpa_claim ON claim_adjustments_audit (tpa_code, claim_number);

-- 5. TPA configuration and mapping rules
CREATE TABLE IF NOT EXISTS tpa_data_mapping (
    tpa_code                 VARCHAR(20) NOT NULL,
    client_code              VARCHAR(20) NOT NULL,
    rounding_precision       INTEGER     NOT NULL DEFAULT 2,
    currency_code            VARCHAR(3)  NOT NULL DEFAULT 'USD',
    reversal_sign_convention VARCHAR(20) NOT NULL CHECK (
        reversal_sign_convention IN ('NEGATIVE_OFFSET', 'POSITIVE_CREDIT')
    ),
    cutoff_hour_utc          INTEGER     NOT NULL CHECK (cutoff_hour_utc BETWEEN 0 AND 23),
    PRIMARY KEY (tpa_code, client_code)
);

-- 6. Reconciliation run audit
CREATE TABLE IF NOT EXISTS reconciliation_runs (
    run_id              VARCHAR(64)   PRIMARY KEY,
    tpa_code            VARCHAR(20)   NOT NULL,
    client_code         VARCHAR(20)   NOT NULL,
    tolerance_limit     NUMERIC(10,2) NOT NULL DEFAULT 5.00,
    total_claims        INTEGER       NOT NULL DEFAULT 0,
    reconciled_count    INTEGER       NOT NULL DEFAULT 0,
    exception_count     INTEGER       NOT NULL DEFAULT 0,
    investigation_model VARCHAR(100),
    reporting_model     VARCHAR(100),
    status              VARCHAR(30)   NOT NULL CHECK (
        status IN ('RUNNING', 'AWAITING_HITL', 'RE_INVESTIGATING', 'COMPLETED', 'FAILED')
    ),
    output_folder       TEXT          NOT NULL,
    started_at          TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMPTZ
);

-- 7. Persisted exceptions and HITL decisions
CREATE TABLE IF NOT EXISTS reconciliation_exceptions (
    exception_id         UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id               VARCHAR(64)    NOT NULL REFERENCES reconciliation_runs (run_id) ON DELETE CASCADE,
    tpa_code             VARCHAR(20)    NOT NULL,
    claim_number         VARCHAR(50)    NOT NULL,
    itd_net_incurred     NUMERIC(14,2)  NOT NULL,
    txn_sum_net_incurred NUMERIC(14,2)  NOT NULL,
    variance_amount      NUMERIC(14,2)  NOT NULL,
    rule_id              VARCHAR(30),
    evidence_json        JSONB          NOT NULL DEFAULT '{}'::jsonb,
    error_type           VARCHAR(60)    NOT NULL,
    remark               TEXT           NOT NULL,
    hitl_reviewed_by     VARCHAR(100),
    hitl_status          VARCHAR(20)    NOT NULL DEFAULT 'PENDING' CHECK (
        hitl_status IN ('PENDING', 'APPROVED', 'OVERRIDDEN', 'REJECTED')
    ),
    hitl_updated_at      TIMESTAMPTZ,
    UNIQUE (run_id, tpa_code, claim_number)
);
CREATE INDEX IF NOT EXISTS idx_recon_exc_run_id ON reconciliation_exceptions (run_id);

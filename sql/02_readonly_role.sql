-- =============================================================================
-- 02_readonly_role.sql - read-only role for the Investigation Agent's SQL tools
-- Run AFTER 01_schema.sql.
--
-- BEFORE RUNNING: replace REPLACE_WITH_READONLY_PASSWORD (2 places) with the
-- value of RECON_READONLY_PASSWORD from your .env file.
-- pgAdmin: Ctrl+H (Find & Replace in the Query Tool) or Ctrl+F.
--
-- If the role already exists, its password is NOT changed by this script. Use:
--   ALTER ROLE recon_readonly WITH PASSWORD 'your-new-password';
-- =============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'recon_readonly') THEN
        CREATE ROLE recon_readonly LOGIN PASSWORD 'REPLACE_WITH_READONLY_PASSWORD';
    END IF;
END
$$;

-- Connect to the database you are currently using (no name hard-coded)
DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO recon_readonly', current_database());
END
$$;

GRANT USAGE ON SCHEMA public TO recon_readonly;

-- Domain tables only (what the investigation rules need)
GRANT SELECT ON claim_itd_summary, claim_transactions, etl_batch_log,
                claim_adjustments_audit, tpa_data_mapping
    TO recon_readonly;

-- No access to run/exception/HITL/checkpoint tables
REVOKE ALL ON reconciliation_runs, reconciliation_exceptions FROM recon_readonly;

-- Defense in depth: even a mistaken write fails in this role's sessions
ALTER ROLE recon_readonly SET default_transaction_read_only = on;

-- =============================================================================
-- 04_verify_seed.sql - check that the seed data matches the planted design
-- Run after 03. Every row should show OK. "CHECK" means reload 03 or regenerate.
-- =============================================================================
WITH checks AS (
    SELECT 'itd_claims' AS check_name,
           (SELECT COUNT(*) FROM claim_itd_summary)::int AS actual,
           1000 AS expected
    UNION ALL
    SELECT 'mapping_rows',
           (SELECT COUNT(*) FROM tpa_data_mapping)::int, 6
    UNION ALL
    SELECT 'orphan_claims_in_txns (no ITD row)',
           (SELECT COUNT(DISTINCT t.claim_number)
              FROM claim_transactions t
             WHERE t.transaction_status = 'POSTED'
               AND NOT EXISTS (SELECT 1 FROM claim_itd_summary s
                                WHERE s.tpa_code = t.tpa_code
                                  AND s.claim_number = t.claim_number))::int, 15
    UNION ALL
    SELECT 'etl_failed_batches (ERR_MISSING_BATCH)',
           (SELECT COUNT(*) FROM etl_batch_log WHERE load_status = 'FAILED')::int, 20
    UNION ALL
    SELECT 'failed_batch_txn_rows',
           (SELECT COUNT(*) FROM claim_transactions WHERE transaction_status = 'FAILED_BATCH')::int, 20
    UNION ALL
    SELECT 'duplicate_txn_groups (ERR_DUP_TXN)',
           (SELECT COUNT(*) FROM (
                SELECT 1 FROM claim_transactions
                 WHERE transaction_status = 'POSTED'
                 GROUP BY tpa_code, claim_number, transaction_date,
                          transaction_type, net_incurred, batch_id
                HAVING COUNT(*) > 1) g)::int, 20
    UNION ALL
    SELECT 'late_txns_after_snapshot (ERR_TIMING_CUTOFF)',
           (SELECT COUNT(*)
              FROM claim_transactions t
              JOIN claim_itd_summary s USING (tpa_code, claim_number)
             WHERE t.data_load_timestamp > s.data_load_timestamp)::int, 20
    UNION ALL
    SELECT 'void_reversals_with_positive_sign (ERR_VOID_MISMATCH)',
           (SELECT COUNT(*) FROM claim_transactions
             WHERE transaction_type = 'VOID_REVERSAL' AND net_incurred > 0)::int, 15
    UNION ALL
    SELECT 'manual_adj_applied_in_itd_only (ERR_MANUAL_ADJ)',
           (SELECT COUNT(*) FROM claim_adjustments_audit
             WHERE applied_in_itd AND NOT applied_in_txn)::int, 15
    UNION ALL
    SELECT 'non_usd_claims (ERR_ROUNDING_FX)',
           (SELECT COUNT(*) FROM claim_itd_summary WHERE currency <> 'USD')::int, 15
)
SELECT check_name,
       actual,
       expected,
       CASE WHEN actual = expected THEN 'OK' ELSE 'CHECK' END AS result
  FROM checks
 ORDER BY check_name;

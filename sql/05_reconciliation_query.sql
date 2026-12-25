-- =============================================================================
-- 05_reconciliation_query.sql - the Reconciliation Agent's core check, for ONE scope
-- Change the scope in the params CTE (tpa / client), then run in pgAdmin.
-- Tolerance here must match TOLERANCE_LIMIT in .env (default 5.00).
-- Same logic the Python reconciliation agent will use.
-- =============================================================================
WITH params AS (
    SELECT 'TPA01'::varchar AS tpa_code,
           'CL100'::varchar AS client_code,
           5.00::numeric    AS tolerance_limit
),
itd AS (
    SELECT s.tpa_code, s.claim_number, s.claimant_number, s.client_code,
           s.claimant_name, s.policy_number, s.accident_date,
           s.net_incurred AS itd_net_incurred
      FROM claim_itd_summary s
      JOIN params p ON s.tpa_code = p.tpa_code AND s.client_code = p.client_code
),
txn AS (
    -- POSTED rows only. Orphan transactions are kept: they have no ITD row.
    SELECT t.tpa_code, t.claim_number,
           SUM(t.net_incurred)    AS txn_sum_net_incurred,
           MIN(t.claimant_number) AS txn_claimant_number,
           MIN(t.client_code)     AS txn_client_code,
           MIN(t.claimant_name)   AS txn_claimant_name,
           MIN(t.policy_number)   AS txn_policy_number,
           MIN(t.accident_date)   AS txn_accident_date
      FROM claim_transactions t
      JOIN params p ON t.tpa_code = p.tpa_code AND t.client_code = p.client_code
     WHERE t.transaction_status = 'POSTED'
     GROUP BY t.tpa_code, t.claim_number
),
joined AS (
    SELECT COALESCE(i.tpa_code, t.tpa_code)                    AS tpa_code,
           COALESCE(i.claim_number, t.claim_number)            AS claim_number,
           COALESCE(i.claimant_number, t.txn_claimant_number)  AS claimant_number,
           COALESCE(i.client_code, t.txn_client_code)          AS client_code,
           COALESCE(i.claimant_name, t.txn_claimant_name)      AS claimant_name,
           COALESCE(i.policy_number, t.txn_policy_number)      AS policy_number,
           COALESCE(i.accident_date, t.txn_accident_date)      AS accident_date,
           ROUND(COALESCE(i.itd_net_incurred, 0), 2)           AS itd_net_incurred,
           ROUND(COALESCE(t.txn_sum_net_incurred, 0), 2)       AS txn_sum_net_incurred,
           (i.claim_number IS NULL)                            AS is_orphan_txn
      FROM itd i
      FULL OUTER JOIN txn t
        ON i.tpa_code = t.tpa_code AND i.claim_number = t.claim_number
),
scored AS (
    SELECT j.*,
           ROUND(j.itd_net_incurred - j.txn_sum_net_incurred, 2) AS variance_amount
      FROM joined j
)
SELECT sc.tpa_code,
       sc.claim_number,
       sc.claimant_number,
       sc.client_code,
       sc.claimant_name,
       sc.policy_number,
       sc.accident_date,
       sc.itd_net_incurred,
       sc.txn_sum_net_incurred,
       sc.variance_amount,
       ABS(sc.variance_amount) <= p.tolerance_limit AS within_tolerance,
       CASE WHEN ABS(sc.variance_amount) <= p.tolerance_limit
            THEN 'Reconciled' ELSE 'Not Reconciled' END AS status,
       sc.is_orphan_txn
  FROM scored sc
  CROSS JOIN params p
 ORDER BY status ASC,                       -- 'Not Reconciled' sorts first
          ABS(sc.variance_amount) DESC;

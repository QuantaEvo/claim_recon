> **Superseded by `recon_spec_v2.md`.** Kept for reference; use only the sections v2 points to.

# **Insurance Claim Reconciliation Multi-Agent System (Prototype)**

Technical Specification & Implementation Blueprint

# **1\. Executive Summary & Project Objectives**

The **Insurance Claim Reconciliation Multi-Agent System (Prototype)** is an automated, auditable financial reconciliation platform engineered in Python, LangChain, LangGraph, PostgreSQL, and Streamlit. The system automates the end-to-end verification of Third-Party Administrator (TPA) financial feeds by comparing Inception-to-Date (ITD) claim summary snapshots against granular, transaction-level financial ledgers.

## **Core Functional Parameters**

* **Data Volume & Scope:** Reconciles approximately `1,000` ITD claim summary records against approximately `20,000` linked financial transaction records per synthetic dataset, filtered dynamically by `tpa_code` and `client_code`.  
* **Reconciliation Grain:** Composite business key `(tpa_code, claim_number)`.  
* **Financial Tolerance Threshold:** Configurable numeric threshold defaulting to `±$5.00` (`5.00` absolute currency units). Claims where `ABS(itd_net_incurred - txn_sum_net_incurred) <= tolerance_limit` are marked `Reconciled`; variances exceeding the threshold are marked `Not Reconciled` and routed for root-cause investigation.  
* **Model-Agnostic AI Architecture:** Zero hardcoded model names in application code. Users can dynamically select and benchmark distinct LLM providers and models (OpenAI, Anthropic, Google Gemini, Ollama) independently for the **Investigation Agent** and the **Reporting Agent**.  
* **Human-in-the-Loop (HITL) Governance:** Pauses execution prior to final reporting via LangGraph native `interrupt()` backed by PostgreSQL persistence, enabling Business Systems Analysts (BSAs) to review AI-generated root-cause classifications, override remarks, or trigger targeted re-investigation.  
* **Artifact Output Convention:** Every execution generates a self-contained audit folder at `outputs/<tpa_code>_<client_code>_<YYYYMMDD_HHMMSS>/`.

# **2\. System Architecture (4-Agent LangGraph Workflow \+ HITL)**

The orchestration layer uses a deterministic-first, agentic-second architecture implemented as a compiled `StateGraph` in LangGraph. Deterministic SQL aggregation handles bulk numeric matching, isolating LLM token usage strictly to exception diagnosis and executive narrative generation.

## **End-to-End Execution Flow Diagram**

```
+-----------------------------------------------------------------------------------+

|                        STREAMLIT FRONTEND UI (Port 8501)                          |
|---|
+-----------------------------------------+-----------------------------------------+
                                          |
                                          v  Invoke / Resume Graph (thread_id=run_id)
+-----------------------------------------------------------------------------------+
|                      LANGGRAPH STATE MACHINE (PostgresSaver)                      |
|                                                                                   |
|   +---------------------------------------------------------------------------+   |
|   | 1. SUPERVISOR AGENT (Deterministic / Non-LLM)                             |   |
|   |    - Validates run inputs, creates output_dir, initializes run_id         |   |
|   |    - Evaluates state transitions & conditional routing edges              |   |
|   +-------------------------------------+-------------------------------------+   |
|                                         |                                         |
|                                         v                                         |
|   +---------------------------------------------------------------------------+   |
|   | 2. RECONCILIATION AGENT (Deterministic SQL + Python)                      |   |
|   |    - Queries claim_itd_summary & aggregates SUM(net_incurred) from txns   |   |
|   |    - Applies +/- tolerance_limit ($5.00), flags Reconciled / Not Reconciled |   |
|   |    - Writes initial reconciliation_result.csv                             |   |
|   +-------------------------------------+-------------------------------------+   |
|                                         |                                         |
|                                         v                                         |
|                             < Exceptions Found > ───[ No (0 Exceptions) ]────+   |
|                                         |                                     |   |
|                                    [ Yes (>0) ]                               |   |
|                                         |                                     |   |
|                                         v                                     |   |
|   +---------------------------------------------------------------------------+   |
|   | 3. INVESTIGATION AGENT (LLM-Powered, Model-Agnostic)                      |   |
|   |    - Iterates ONLY over Not Reconciled claims                             |   |
|   |    - Executes read-only SQL tools on etl_batch_log, claim_adjustments_    |   |
|   |      audit, tpa_data_mapping, and claim_transactions                      |   |
|   |    - Maps findings to error_types.yaml & investigation_rules.yaml         |   |
|   |    - Updates error_type & remark in CSV ONLY for exception rows           |   |
|   +-------------------------------------+-------------------------------------+   |
|                                         |                                         |
|                                         v                                         |   |
|   +---------------------------------------------------------------------------+   |
|   | 4. HUMAN-IN-THE-LOOP (HITL) GATE (LangGraph interrupt() + PostgresSaver)  |   |
|   |    - Persists checkpoint state & pauses execution for BSA review          |   |
|   |    - BSA inspects evidence, overrides error_type/remark, or rejects       |   |
|   +--------------------+------------------------------------+-----------------+   |
|                        |                                    |                     |
|         [ Rejected: Re-investigate ]                [ Approved ]                  |
|                        |                                    |                     |
|                        +---> (Routes back to Agent 3)       |                     |
|                                                             v                     |
|   +---------------------------------------------------------------------------+   |
|   | 5. REPORTING AGENT (LLM-Powered, Model-Agnostic) <------------------------+   |
|   |    - Consumes finalized post-HITL reconciliation & exception data         |   |
|   |    - Generates reconciliation_report.md, reconciliation_report.html, &      |   |
|   |      run_metadata.json inside outputs/<tpa_code>_<client_code>_<ts>/      |   |
|   +-------------------------------------+-------------------------------------+   |
+-----------------------------------------|-----------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                        PERSISTED OUTPUT ARTIFACTS & DB AUDIT                      |
|  reconciliation_result.csv | investigation_findings.csv | report.md/html | DB     |
+-----------------------------------------------------------------------------------+
```

## **Shared LangGraph State Schema (`ReconciliationState`)**

All nodes read from and write updates to a strongly typed state schema defined in `app/state.py`.

```py
from typing import TypedDict, List, Dict, Any, Optional, Literal

class ModelSelection(TypedDict):
    provider: str
    model_name: str
    temperature: float

class ExceptionRecord(TypedDict):
    tpa_code: str
    claim_number: str
    claimant_number: Optional[str]
    client_code: str
    claimant_name: Optional[str]
    policy_number: Optional[str]
    accident_date: Optional[str]
    itd_net_incurred: float
    txn_sum_net_incurred: float
    variance_amount: float
    status: str
    error_type: str
    remark: str
    rule_id: Optional[str]
    evidence_summary: Optional[str]
    supporting_tables_checked: List[str]
    hitl_override_flag: bool

class ReconciliationState(TypedDict):
    run_id: str
    tpa_code: str
    client_code: str
    tolerance_limit: float
    output_dir: str
    reconciliation_summary: Dict[str, Any]
    recon_csv_path: str
    exceptions_list: List[ExceptionRecord]
    investigation_results: List[ExceptionRecord]
    hitl_status: Literal["PENDING", "APPROVED", "REJECTED", "SKIPPED"]
    hitl_feedback: Optional[str]
    selected_models: Dict[str, ModelSelection]  # Keys: "investigation", "reporting"
    report_paths: Dict[str, str]               # Keys: "markdown", "html", "metadata", "findings_csv"
    current_step: str
    errors: List[str]
```

## **Agent Responsibilities & Specifications**

| Component | LLM Usage | Primary Responsibilities | Inputs | Outputs |
| :---- | :---- | :---- | :---- | :---- |
| **1\. Supervisor Agent** | **None (Deterministic Python Router)** | Validates `tpa_code`, `client_code`, and `tolerance_limit >= 0`; creates `outputs/<tpa_code>_<client_code>_<YYYYMMDD_HHMMSS>/`; inserts initial row into `reconciliation_runs`; evaluates conditional graph edges (skips Investigation/HITL if `exception_count == 0`; loops back to Investigation if `hitl_status == "REJECTED"`). | User configuration parameters (`tpa_code`, `client_code`, `tolerance_limit`, `selected_models`) | Initialized `ReconciliationState`, created output folder, routing decisions (`reconcile`, `investigate`, `hitl_gate`, `report`, `end`). |
| **2\. Reconciliation Agent** | **None (Deterministic SQL \+ Pandas)** | Executes parameterized SQL joining `claim_itd_summary` and aggregated `claim_transactions` (`SUM(net_incurred)` grouped by `tpa_code, claim_number`), including FULL OUTER JOIN logic to catch orphan transactions missing from ITD. Computes `variance_amount = itd_net_incurred - txn_sum_net_incurred`. Sets `status = "Reconciled"` when `ABS(variance_amount) <= tolerance_limit`, else `"Not Reconciled"`. Writes initial `reconciliation_result.csv` with blank `error_type` and `remark` fields. | `tpa_code`, `client_code`, `tolerance_limit`, `output_dir` | `reconciliation_summary` metrics, initial `reconciliation_result.csv`, populated `exceptions_list` containing only `Not Reconciled` rows. |
| **3\. Investigation Agent** | **Yes (Model-Agnostic via LLMFactory)** | Iterates exclusively through `exceptions_list` (incorporating `hitl_feedback` if re-running after rejection). Uses bound LangChain read-only SQL tools to inspect `claim_transactions`, `etl_batch_log`, `claim_adjustments_audit`, and `tpa_data_mapping`. Matches findings against `config/investigation_rules.yaml` and classifies using `config/error_types.yaml`. Updates `reconciliation_result.csv` so **only** `Not Reconciled` rows receive `error_type` and `remark` (`Reconciled` rows remain strictly blank). Writes `investigation_findings.csv` and persists rows to `reconciliation_exceptions`. | `exceptions_list`, `hitl_feedback`, `config/error_types.yaml`, `config/investigation_rules.yaml`, `selected_models["investigation"]` | Populated `investigation_results`, updated `reconciliation_result.csv`, `investigation_findings.csv`, DB rows in `reconciliation_exceptions`. |
| **4\. Human-in-the-Loop (HITL)** | **None (LangGraph interrupt() \+ PostgresSaver)** | Invokes `langgraph.types.interrupt()` passing exception payloads and evidence to the Streamlit UI. Halts graph execution cleanly and commits state to PostgreSQL (`langgraph-checkpoint-postgres` v3.3.0). Resumes via `Command(resume=...)` once BSA submits overrides/approvals. Updates `reconciliation_result.csv`, `investigation_findings.csv`, and `reconciliation_exceptions` with any manual edits. | `investigation_results`, `recon_csv_path` | Updated `hitl_status` (`APPROVED` or `REJECTED`), `hitl_feedback`, human-verified `investigation_results`, updated CSV artifacts. |
| **5\. Reporting Agent** | **Yes (Model-Agnostic via LLMFactory)** | Consumes finalized post-HITL summary metrics and verified exception records. Synthesizes executive commentary, KPI summary tables, root-cause distribution by `error_type`, total net/absolute dollar variance exposure, HITL override summary, and prioritized remediation steps. Outputs `reconciliation_report.md`, styled `reconciliation_report.html`, and `run_metadata.json`, and marks `reconciliation_runs.status = 'COMPLETED'`. | `reconciliation_summary`, finalized `investigation_results`, `hitl_status`, `selected_models["reporting"]` | `reconciliation_report.md`, `reconciliation_report.html`, `run_metadata.json`, updated `reconciliation_runs` DB record. |

## **LangGraph Checkpointer Security & Connection Requirements**

The HITL workflow requires `langgraph-checkpoint-postgres` (`v3.3.0+`) configured with strict serialization and `psycopg` (v3) connection settings:

* **Environment Security Flag:** Set `LANGGRAPH_STRICT_MSGPACK=true` in `.env` and validate at application startup to prevent arbitrary pickle/deserialization vulnerabilities in checkpoint payloads.  
* **PostgreSQL Connection Pool:** Configure `psycopg_pool.ConnectionPool` with `kwargs={"autocommit": True, "row_factory": dict_row}` (from `psycopg.rows import dict_row`) so `PostgresSaver.setup()` and checkpoint writes execute without transaction block conflicts.

# **3\. Model-Agnostic LLM Factory**

Agent modules (`agents/investigation_agent.py` and `agents/reporting_agent.py`) must **never** import provider-specific SDKs directly or hardcode model strings. All LLM instantiations must resolve through app/llm\_factory.py backed by `config/models.yaml`.

## **Model Registry Configuration (`config/models.yaml`)**

```
defaults:
  investigation:
    provider: "openai"
    model_name: "gpt-4o"
    temperature: 0.0
    max_tokens: 4096
  reporting:
    provider: "anthropic"
    model_name: "claude-3-7-sonnet-latest"
    temperature: 0.2
    max_tokens: 4096

providers:
  openai:
    env_key: "OPENAI_API_KEY"
    models:
      - id: "gpt-4o"
        label: "OpenAI GPT-4o (Recommended for SQL Tool Calling)"
      - id: "gpt-4o-mini"
        label: "OpenAI GPT-4o Mini (Fast / Low Cost)"
      - id: "o3-mini"
        label: "OpenAI o3-mini (Reasoning)"
  anthropic:
    env_key: "ANTHROPIC_API_KEY"
    models:
      - id: "claude-3-7-sonnet-latest"
        label: "Anthropic Claude 3.7 Sonnet"
      - id: "claude-3-5-haiku-latest"
        label: "Anthropic Claude 3.5 Haiku"
  google:
    env_key: "GOOGLE_API_KEY"
    models:
      - id: "gemini-2.5-pro"
        label: "Google Gemini 2.5 Pro"
      - id: "gemini-2.5-flash"
        label: "Google Gemini 2.5 Flash"
  ollama:
    env_key: "OLLAMA_BASE_URL"
    default_base_url: "http://localhost:11434"
    models:
      - id: "llama3.1:8b"
        label: "Ollama Llama 3.1 8B (Local)"
      - id: "qwen2.5-coder:14b"
        label: "Ollama Qwen 2.5 Coder 14B (Local)"
```

## **Python Factory Implementation (`app/llm_factory.py`)**

```py
import os
import yaml
from pathlib import Path
from typing import Optional
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI
from langchain_anthropic import ChatAnthropic
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_ollama import ChatOllama

class LLMConfigurationError(Exception):
    """Raised when an unsupported provider or missing API key is encountered."""

class LLMFactory:
    _config_cache: Optional[dict] = None

    @classmethod
    def load_config(cls, config_path: str = "config/models.yaml") -> dict:
        if cls._config_cache is None:
            with open(Path(config_path), "r", encoding="utf-8") as f:
                cls._config_cache = yaml.safe_load(f)
        return cls._config_cache

    @classmethod
    def get_default_selection(cls, role: str) -> dict:
        cfg = cls.load_config()
        role_defaults = cfg["defaults"].get(role)
        if not role_defaults:
            raise LLMConfigurationError(f"Unknown agent role: {role}")
        env_provider = os.getenv(f"{role.upper()}_LLM_PROVIDER")
        env_model = os.getenv(f"{role.upper()}_LLM_MODEL")
        return {
            "provider": env_provider or role_defaults["provider"],
            "model_name": env_model or role_defaults["model_name"],
            "temperature": float(role_defaults.get("temperature", 0.0)),
        }

    @classmethod
    def get_llm(
        cls,
        role: str,
        provider: Optional[str] = None,
        model_name: Optional[str] = None,
        temperature: Optional[float] = None,
    ) -> BaseChatModel:
        cfg = cls.load_config()
        defaults = cls.get_default_selection(role)
        resolved_provider = (provider or defaults["provider"]).lower().strip()
        resolved_model = (model_name or defaults["model_name"]).strip()
        resolved_temp = defaults["temperature"] if temperature is None else temperature
        max_tokens = cfg["defaults"][role].get("max_tokens", 4096)

        if resolved_provider not in cfg["providers"]:
            raise LLMConfigurationError(f"Unsupported LLM provider: {resolved_provider}")

        provider_cfg = cfg["providers"][resolved_provider]
        env_key = provider_cfg["env_key"]

        if resolved_provider != "ollama" and not os.getenv(env_key):
            raise LLMConfigurationError(
                f"Missing required environment variable '{env_key}' for provider '{resolved_provider}'."
            )

        if resolved_provider == "openai":
            return ChatOpenAI(
                model=resolved_model,
                temperature=resolved_temp,
                max_tokens=max_tokens,
            )
        if resolved_provider == "anthropic":
            return ChatAnthropic(
                model=resolved_model,
                temperature=resolved_temp,
                max_tokens=max_tokens,
            )
        if resolved_provider == "google":
            return ChatGoogleGenerativeAI(
                model=resolved_model,
                temperature=resolved_temp,
                max_output_tokens=max_tokens,
            )
        if resolved_provider == "ollama":
            base_url = os.getenv("OLLAMA_BASE_URL", provider_cfg.get("default_base_url", "http://localhost:11434"))
            return ChatOllama(
                model=resolved_model,
                temperature=resolved_temp,
                base_url=base_url,
            )

        raise LLMConfigurationError(f"Provider handler not implemented: {resolved_provider}")
```

# **4\. PostgreSQL Database Schema & Supporting Investigation Tables**

All relational data resides in PostgreSQL (`PostgreSQL 15+`). The DDL script (`db/schema.sql`) establishes two core financial tables, three operational/audit investigation tables, and two run-tracking tables.l  
\-- \============================================================================  
\-- Insurance Claim Reconciliation Multi-Agent System \- PostgreSQL DDL  
\-- \============================================================================

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

\-- 1\. Core Table: Inception-to-Date (ITD) Claim Summary (\~1,000 rows)  
CREATE TABLE IF NOT EXISTS claim\_itd\_summary (  
tpa\_code            VARCHAR(20)     NOT NULL,  
claim\_number        VARCHAR(50)     NOT NULL,  
claimant\_number     VARCHAR(30)     NOT NULL,  
client\_code         VARCHAR(20)     NOT NULL,  
claimant\_name       VARCHAR(150)    NOT NULL,  
accident\_date       DATE            NOT NULL,  
policy\_number       VARCHAR(50)     NOT NULL,  
net\_incurred        NUMERIC(14, 2\)  NOT NULL,  
paid\_amount         NUMERIC(14, 2\)  NOT NULL DEFAULT 0.00,  
reserve\_amount      NUMERIC(14, 2\)  NOT NULL DEFAULT 0.00,  
expense\_amount      NUMERIC(14, 2\)  NOT NULL DEFAULT 0.00,  
recovery\_amount     NUMERIC(14, 2\)  NOT NULL DEFAULT 0.00,  
claim\_status        VARCHAR(20)     NOT NULL CHECK (claim\_status IN ('OPEN', 'CLOSED', 'REOPENED')),  
line\_of\_business    VARCHAR(40)     NOT NULL,  
currency            VARCHAR(3)      NOT NULL DEFAULT 'USD',  
data\_load\_timestamp TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),  
PRIMARY KEY (tpa\_code, claim\_number)  
);

CREATE INDEX idx\_itd\_tpa\_client ON claim\_itd\_summary (tpa\_code, client\_code);  
CREATE INDEX idx\_itd\_policy ON claim\_itd\_summary (policy\_number);

\-- 2\. Core Table: Granular Claim Financial Transactions (\~20,000 rows)  
CREATE TABLE IF NOT EXISTS claim\_transactions (  
transaction\_id      VARCHAR(64)     PRIMARY KEY,  
tpa\_code            VARCHAR(20)     NOT NULL,  
claim\_number        VARCHAR(50)     NOT NULL,  
claimant\_number     VARCHAR(30)     NOT NULL,  
client\_code         VARCHAR(20)     NOT NULL,  
claimant\_name       VARCHAR(150)    NOT NULL,  
policy\_number       VARCHAR(50)     NOT NULL,  
accident\_date       DATE            NOT NULL,  
transaction\_date    DATE            NOT NULL,  
transaction\_type    VARCHAR(25)     NOT NULL CHECK (  
transaction\_type IN ('PAYMENT', 'RESERVE', 'EXPENSE', 'RECOVERY', 'VOID\_REVERSAL')  
),  
net\_incurred        NUMERIC(14, 2\)  NOT NULL,  
transaction\_status  VARCHAR(20)     NOT NULL CHECK (  
transaction\_status IN ('POSTED', 'PENDING', 'VOIDED', 'FAILED\_BATCH')  
),  
batch\_id            VARCHAR(50)     NOT NULL,  
data\_load\_timestamp TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()  
);

CREATE INDEX idx\_txn\_tpa\_claim ON claim\_transactions (tpa\_code, claim\_number);  
CREATE INDEX idx\_txn\_tpa\_client ON claim\_transactions (tpa\_code, client\_code);  
CREATE INDEX idx\_txn\_batch\_id ON claim\_transactions (batch\_id);  
CREATE INDEX idx\_txn\_load\_ts ON claim\_transactions (data\_load\_timestamp);

\-- 3\. Supporting Investigation Table: ETL Batch Ingestion Log  
CREATE TABLE IF NOT EXISTS etl\_batch\_log (  
batch\_id            VARCHAR(50)     PRIMARY KEY,  
tpa\_code            VARCHAR(20)     NOT NULL,  
source\_table        VARCHAR(50)     NOT NULL,  
load\_status         VARCHAR(20)     NOT NULL CHECK (  
load\_status IN ('SUCCESS', 'PARTIAL', 'FAILED', 'DELAYED')  
),  
record\_count        INTEGER         NOT NULL DEFAULT 0,  
expected\_count      INTEGER         NOT NULL DEFAULT 0,  
load\_timestamp      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),  
error\_message       TEXT  
);

CREATE INDEX idx\_etl\_tpa\_status ON etl\_batch\_log (tpa\_code, load\_status);

\-- 4\. Supporting Investigation Table: Manual Claim Adjustments Audit  
CREATE TABLE IF NOT EXISTS claim\_adjustments\_audit (  
adjustment\_id       VARCHAR(50)     PRIMARY KEY,  
tpa\_code            VARCHAR(20)     NOT NULL,  
claim\_number        VARCHAR(50)     NOT NULL,  
adjustment\_type     VARCHAR(40)     NOT NULL,  
adjustment\_amount   NUMERIC(14, 2\)  NOT NULL,  
reason\_code         VARCHAR(40)     NOT NULL,  
applied\_in\_itd      BOOLEAN         NOT NULL DEFAULT FALSE,  
applied\_in\_txn      BOOLEAN         NOT NULL DEFAULT FALSE,  
adjusted\_by         VARCHAR(100)    NOT NULL,  
adjusted\_at         TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()  
);

CREATE INDEX idx\_adj\_tpa\_claim ON claim\_adjustments\_audit (tpa\_code, claim\_number);

\-- 5\. Supporting Investigation Table: TPA Configuration & Mapping Rules  
CREATE TABLE IF NOT EXISTS tpa\_data\_mapping (  
tpa\_code                  VARCHAR(20)  NOT NULL,  
client\_code               VARCHAR(20)  NOT NULL,  
rounding\_precision        INTEGER      NOT NULL DEFAULT 2,  
currency\_code             VARCHAR(3)   NOT NULL DEFAULT 'USD',  
reversal\_sign\_convention  VARCHAR(20)  NOT NULL CHECK (  
reversal\_sign\_convention IN ('NEGATIVE\_OFFSET', 'POSITIVE\_CREDIT')  
),  
cutoff\_hour\_utc           INTEGER      NOT NULL CHECK (cutoff\_hour\_utc BETWEEN 0 AND 23),  
PRIMARY KEY (tpa\_code, client\_code)  
);

\-- 6\. Audit Table: Reconciliation Execution Runs  
CREATE TABLE IF NOT EXISTS reconciliation\_runs (  
run\_id               VARCHAR(64)    PRIMARY KEY,  
tpa\_code             VARCHAR(20)    NOT NULL,  
client\_code          VARCHAR(20)    NOT NULL,  
tolerance\_limit      NUMERIC(10, 2\) NOT NULL DEFAULT 5.00,  
total\_claims         INTEGER        NOT NULL DEFAULT 0,  
reconciled\_count     INTEGER        NOT NULL DEFAULT 0,  
exception\_count      INTEGER        NOT NULL DEFAULT 0,  
investigation\_model  VARCHAR(100),  
reporting\_model      VARCHAR(100),  
status               VARCHAR(30)    NOT NULL CHECK (  
status IN ('RUNNING', 'AWAITING\_HITL', 'RE\_INVESTIGATING', 'COMPLETED', 'FAILED')  
),  
output\_folder        TEXT           NOT NULL,  
started\_at           TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),  
completed\_at         TIMESTAMP WITH TIME ZONE  
);

\-- 7\. Audit Table: Persisted Exceptions & HITL Review Decisions  
CREATE TABLE IF NOT EXISTS reconciliation\_exceptions (  
exception\_id         UUID           PRIMARY KEY DEFAULT uuid\_generate\_v4(),  
run\_id               VARCHAR(64)    NOT NULL REFERENCES reconciliation\_runs(run\_id) ON DELETE CASCADE,  
tpa\_code             VARCHAR(20)    NOT NULL,  
claim\_number         VARCHAR(50)    NOT NULL,  
itd\_net\_incurred     NUMERIC(14, 2\) NOT NULL,  
txn\_sum\_net\_incurred NUMERIC(14, 2\) NOT NULL,  
variance\_amount      NUMERIC(14, 2\) NOT NULL,  
rule\_id              VARCHAR(30),  
evidence\_json        JSONB          NOT NULL DEFAULT '{}'::jsonb,  
error\_type           VARCHAR(60)    NOT NULL,  
remark               TEXT           NOT NULL,  
hitl\_reviewed\_by     VARCHAR(100),  
hitl\_status          VARCHAR(20)    NOT NULL DEFAULT 'PENDING' CHECK (  
hitl\_status IN ('PENDING', 'APPROVED', 'OVERRIDDEN', 'REJECTED')  
),  
hitl\_updated\_at      TIMESTAMP WITH TIME ZONE,  
UNIQUE (run\_id, tpa\_code, claim\_number)  
);

CREATE INDEX idx\_recon\_exc\_run\_id ON reconciliation\_exceptions (run\_id);

\-- 8\. Read-Only Role for Investigation Agent SQL Tool  
DO \$\$  
BEGIN  
IF NOT EXISTS (SELECT FROM pg\_catalog.pg\_roles WHERE rolname \= 'recon\_readonly') THEN  
CREATE ROLE recon\_readonly WITH LOGIN PASSWORD 'recon\_readonly\_pass';  
END IF;  
END  
\$\$;

GRANT CONNECT ON DATABASE current\_database TO recon\_readonly;  
GRANT USAGE ON SCHEMA public TO recon\_readonly;  
GRANT SELECT ON claim\_itd\_summary, claim\_transactions, etl\_batch\_log,  
claim\_adjustments\_audit, tpa\_data\_mapping TO recon\_readonly;

````

*(Note: Replace `current_database` in the `GRANT CONNECT` statement or execute dynamically via Python initialization script using the configured `POSTGRES_DB` name.)*

## 5. Synthetic Data Generation Strategy

The script `scripts/generate_synthetic_data.py` must be deterministic (seeded via `random.seed(42)` and `Faker.seed(42)`) and idempotent (truncates and reloads target tables cleanly when invoked with `--reset`).

### Data Distribution & Scope

* **Entities:** Generates `1,000` ITD claims distributed across `TPA01`, `TPA02`, `TPA03` and client codes `CL100`, `CL200` (e.g., `TPA01` + `CL100` contains ~350 claims and ~7,000 transactions to provide a rich primary test slice).
* **Baseline Reconciled Population (~85% of claims):** Each clean claim has between `12` and `28` transactions whose `SUM(net_incurred)` matches `claim_itd_summary.net_incurred` to the exact cent.
* **Sub-Tolerance Noise (~3% of claims, ~30 claims):** Introduces minor sub-dollar rounding differences between `±$0.01` and `±$4.95` (`ERR_WITHIN_TOLERANCE` test group). The Reconciliation Agent must classify these as `Reconciled` and leave `error_type` and `remark` blank.
* **Planted Exception Scenarios (~12% of claims, ~120 claims across all TPAs):** Every error category in `config/error_types.yaml` is represented with matching forensic trails across `claim_transactions`, `etl_batch_log`, `claim_adjustments_audit`, and `tpa_data_mapping`.

### Planted Exception Matrix

| Error Code | Target Share | Synthetic Data Injection Logic | Forensic Trail Created |
| :--- | :--- | :--- | :--- |
| `ERR_DUP_TXN` | ~2.0% (~20 claims) | Duplicates an existing `PAYMENT` or `EXPENSE` transaction on a claim with a new `transaction_id` (`TXN-DUP-...`) but identical `claim_number`, `transaction_date`, `transaction_type`, `net_incurred`, and `batch_id`. | Two rows in `claim_transactions` sharing identical financial attributes and timestamps. |
| `ERR_MISSING_BATCH` | ~2.0% (~20 claims) | ITD `net_incurred` includes a payment batch that failed ingestion into `claim_transactions` (or rows exist with `transaction_status = 'FAILED_BATCH'`). | Corresponding `batch_id` in `etl_batch_log` has `load_status = 'FAILED'` or `'PARTIAL'` with `record_count < expected_count` and an `error_message`. |
| `ERR_TIMING_CUTOFF` | ~2.0% (~20 claims) | Inserts a late transaction into `claim_transactions` whose `data_load_timestamp` is 1–4 hours **after** `claim_itd_summary.data_load_timestamp` (and past `tpa_data_mapping.cutoff_hour_utc`). | `claim_transactions.data_load_timestamp > claim_itd_summary.data_load_timestamp`. |
| `ERR_VOID_MISMATCH` | ~1.5% (~15 claims) | Posts a `VOID_REVERSAL` transaction with the **same positive sign** as the original payment instead of a negative offset (violating `tpa_data_mapping.reversal_sign_convention = 'NEGATIVE_OFFSET'`), doubling the payment in transactions. | `transaction_type = 'VOID_REVERSAL'` with `net_incurred > 0` matching a prior `PAYMENT`. |
| `ERR_MANUAL_ADJ` | ~1.5% (~15 claims) | Modifies `claim_itd_summary.reserve_amount` and `net_incurred` by a manual reserve override without posting a corresponding `RESERVE` transaction. | Row in `claim_adjustments_audit` for `(tpa_code, claim_number)` where `applied_in_itd = TRUE` and `applied_in_txn = FALSE`. |
| `ERR_ORPHAN_TXN` | ~1.5% (~15 claims) | Inserts 2–4 transactions into `claim_transactions` for a valid `claim_number` (`CLM-ORPH-...`) that has **no matching row** in `claim_itd_summary`. | `FULL OUTER JOIN` yields `itd_net_incurred = 0.00` (NULL in ITD) while `txn_sum_net_incurred > 5.00`. |
| `ERR_ROUNDING_FX` | ~1.5% (~15 claims) | Applies multi-currency conversion drift (`EUR`/`CAD` to `USD`) or truncated intermediate rounding across 20+ transactions causing cumulative drift between `$5.50` and `$45.00`. | `tpa_data_mapping.rounding_precision` mismatch or non-USD currency conversion variance exceeding `$5.00`. |

## 6. Predefined Rules & Error Taxonomy Files

### Standardized Error Taxonomy (`config/error_types.yaml`)

```yaml
error_types:
  - code: "ERR_DUP_TXN"
    name: "Duplicate Transaction Posting"
    category: "Data Integrity"
    severity: "HIGH"
    default_description: "One or more financial transactions were posted multiple times in the transaction ledger, inflating transaction totals relative to ITD summary."

  - code: "ERR_MISSING_BATCH"
    name: "Missing or Failed ETL Batch"
    category: "Pipeline Ingestion"
    severity: "CRITICAL"
    default_description: "Transactions included in the ITD snapshot belong to an ETL batch that failed, partially loaded, or was omitted from claim_transactions."

  - code: "ERR_TIMING_CUTOFF"
    name: "Timing Cut-Off Lag"
    category: "Cutoff & Synchronization"
    severity: "MEDIUM"
    default_description: "Transactions were loaded into claim_transactions after the ITD summary snapshot cutoff timestamp."

  - code: "ERR_VOID_MISMATCH"
    name: "Void / Reversal Sign or Counter-Entry Mismatch"
    category: "Accounting Logic"
    severity: "HIGH"
    default_description: "A void or reversal transaction was recorded with an inverted sign convention or lacks a matching original entry."

  - code: "ERR_MANUAL_ADJ"
    name: "Unposted Manual ITD Adjustment"
    category: "Manual Override"
    severity: "MEDIUM"
    default_description: "A manual reserve or payment adjustment was applied directly to the ITD summary without a corresponding transaction ledger entry."

  - code: "ERR_ORPHAN_TXN"
    name: "Orphan Transaction Record"
    category: "Referential Integrity"
    severity: "HIGH"
    default_description: "Financial transactions exist in claim_transactions for a claim number absent from claim_itd_summary."

  - code: "ERR_ROUNDING_FX"
    name: "Cumulative Rounding or FX Conversion Drift"
    category: "Calculation Precision"
    severity: "LOW"
    default_description: "Cumulative multi-transaction rounding precision differences or foreign exchange conversion rates caused variance exceeding tolerance."

  - code: "ERR_UNCLASSIFIED"
    name: "Unclassified Variance (Requires Manual Audit)"
    category: "Unresolved"
    severity: "HIGH"
    default_description: "Variance exceeds tolerance threshold, but automated rule checks did not isolate a single deterministic root cause."
````

## **Deterministic & Agentic Investigation Rules (`config/investigation_rules.yaml`)**

The Investigation Agent loads `config/investigation_rules.yaml` into its system prompt and executes the corresponding parameterized read-only SQL checks via its inspection tools before formulating its final classification.

```
rules:
  - rule_id: "RULE_001"
    target_error_type: "ERR_ORPHAN_TXN"
    priority: 1
    required_tables: ["claim_itd_summary", "claim_transactions"]
    detection_logic: >
      Verify whether (tpa_code, claim_number) exists in claim_itd_summary. If absent in ITD
      and SUM(net_incurred) in claim_transactions exceeds tolerance_limit, classify as ERR_ORPHAN_TXN.
    sql_hint: >
      SELECT COUNT(*) AS txn_count, SUM(net_incurred) AS txn_total, MIN(batch_id) AS sample_batch
      FROM claim_transactions WHERE tpa_code = :tpa_code AND claim_number = :claim_number;
    remark_template: >
      Orphan transactions detected: {txn_count} transaction(s) totaling ${txn_total} exist in claim_transactions (batch {sample_batch}), but claim {claim_number} is missing from claim_itd_summary.

  - rule_id: "RULE_002"
    target_error_type: "ERR_MANUAL_ADJ"
    priority: 2
    required_tables: ["claim_adjustments_audit"]
    detection_logic: >
      Check claim_adjustments_audit for (tpa_code, claim_number) where applied_in_itd = TRUE
      AND applied_in_txn = FALSE. Confirm whether adjustment_amount explains the variance_amount.
    sql_hint: >
      SELECT adjustment_id, adjustment_type, adjustment_amount, reason_code, adjusted_by, adjusted_at
      FROM claim_adjustments_audit
      WHERE tpa_code = :tpa_code AND claim_number = :claim_number AND applied_in_itd = TRUE AND applied_in_txn = FALSE;
    remark_template: >
      Manual adjustment {adjustment_id} ({adjustment_type}, reason: {reason_code}) of ${adjustment_amount} applied in ITD by {adjusted_by} on {adjusted_at} was not posted to claim_transactions.

  - rule_id: "RULE_003"
    target_error_type: "ERR_MISSING_BATCH"
    priority: 3
    required_tables: ["etl_batch_log", "claim_transactions"]
    detection_logic: >
      Query etl_batch_log for the tpa_code where load_status IN ('FAILED', 'PARTIAL', 'DELAYED')
      or check claim_transactions for rows with transaction_status = 'FAILED_BATCH'.
    sql_hint: >
      SELECT batch_id, source_table, load_status, record_count, expected_count, error_message
      FROM etl_batch_log WHERE tpa_code = :tpa_code AND load_status IN ('FAILED', 'PARTIAL', 'DELAYED');
    remark_template: >
      ETL batch {batch_id} for {source_table} reported status {load_status} ({record_count}/{expected_count} records loaded). Error: {error_message}. Missing batch postings account for ${variance_amount} variance.

  - rule_id: "RULE_004"
    target_error_type: "ERR_DUP_TXN"
    priority: 4
    required_tables: ["claim_transactions"]
    detection_logic: >
      Group claim_transactions for (tpa_code, claim_number) by (transaction_date, transaction_type, net_incurred, batch_id)
      and identify groups with COUNT(*) > 1 where summed duplicate amount matches ABS(variance_amount).
    sql_hint: >
      SELECT transaction_date, transaction_type, net_incurred, batch_id, COUNT(*) AS dup_count,
             ARRAY_AGG(transaction_id) AS txn_ids
      FROM claim_transactions
      WHERE tpa_code = :tpa_code AND claim_number = :claim_number AND transaction_status = 'POSTED'
      GROUP BY transaction_date, transaction_type, net_incurred, batch_id HAVING COUNT(*) > 1;
    remark_template: >
      Duplicate posting identified: {dup_count} identical {transaction_type} entries of ${net_incurred} on {transaction_date} (batch {batch_id}, IDs: {txn_ids}) inflated transaction total by ${variance_amount}.

  - rule_id: "RULE_005"
    target_error_type: "ERR_VOID_MISMATCH"
    priority: 5
    required_tables: ["claim_transactions", "tpa_data_mapping"]
    detection_logic: >
      Inspect VOID_REVERSAL transactions on the claim and compare net_incurred sign against
      tpa_data_mapping.reversal_sign_convention. Detect positive void entries that double the payment instead of offsetting it.
    sql_hint: >
      SELECT t.transaction_id, t.transaction_type, t.net_incurred, t.transaction_date, m.reversal_sign_convention
      FROM claim_transactions t
      JOIN tpa_data_mapping m ON t.tpa_code = m.tpa_code AND t.client_code = m.client_code
      WHERE t.tpa_code = :tpa_code AND t.claim_number = :claim_number AND t.transaction_type = 'VOID_REVERSAL';
    remark_template: >
      Void/reversal sign error on {transaction_id}: VOID_REVERSAL posted as ${net_incurred} violating TPA convention ({reversal_sign_convention}), causing a ${variance_amount} variance.

  - rule_id: "RULE_006"
    target_error_type: "ERR_TIMING_CUTOFF"
    priority: 6
    required_tables: ["claim_itd_summary", "claim_transactions", "tpa_data_mapping"]
    detection_logic: >
      Compare claim_transactions.data_load_timestamp against claim_itd_summary.data_load_timestamp
      and tpa_data_mapping.cutoff_hour_utc. Sum transactions loaded strictly after the ITD snapshot timestamp.
    sql_hint: >
      SELECT t.transaction_id, t.net_incurred, t.data_load_timestamp AS txn_load_ts,
             s.data_load_timestamp AS itd_load_ts, m.cutoff_hour_utc
      FROM claim_transactions t
      JOIN claim_itd_summary s ON t.tpa_code = s.tpa_code AND t.claim_number = s.claim_number
      LEFT JOIN tpa_data_mapping m ON t.tpa_code = m.tpa_code AND t.client_code = m.client_code
      WHERE t.tpa_code = :tpa_code AND t.claim_number = :claim_number
        AND t.data_load_timestamp > s.data_load_timestamp;
    remark_template: >
      Timing cutoff lag: Transaction {transaction_id} (${net_incurred}) loaded at {txn_load_ts}, missing the ITD snapshot taken at {itd_load_ts} (TPA cutoff {cutoff_hour_utc}:00 UTC).

  - rule_id: "RULE_007"
    target_error_type: "ERR_ROUNDING_FX"
    priority: 7
    required_tables: ["claim_itd_summary", "claim_transactions", "tpa_data_mapping"]
    detection_logic: >
      If no structural, batch, duplicate, void, or cutoff anomaly is present, verify tpa_data_mapping
      rounding_precision and currency_code against claim_itd_summary.currency across high-volume transactions.
    sql_hint: >
      SELECT s.currency AS itd_currency, m.currency_code AS map_currency, m.rounding_precision,
             COUNT(t.transaction_id) AS txn_count
      FROM claim_itd_summary s
      JOIN claim_transactions t ON s.tpa_code = t.tpa_code AND s.claim_number = t.claim_number
      LEFT JOIN tpa_data_mapping m ON s.tpa_code = m.tpa_code AND s.client_code = m.client_code
      WHERE s.tpa_code = :tpa_code AND s.claim_number = :claim_number
      GROUP BY s.currency, m.currency_code, m.rounding_precision;
    remark_template: >
      Cumulative rounding/FX drift across {txn_count} transactions (ITD currency: {itd_currency}, TPA precision: {rounding_precision} decimals) resulted in a ${variance_amount} variance exceeding tolerance.
```

# **7\. Output Folder & CSV Schema Specification**

Every run writes its complete artifact bundle to:  
outputs/\<tpa\_code\>\_\<client\_code\>\_\<YYYYMMDD\_HHMMSS\>/ (e.g., outputs/TPA01\_CL100\_20250512\_143022/).

## **1\. `reconciliation_result.csv` (All Claims in Scope)**

Contains one row per unique `(tpa_code, claim_number)` in scope for the selected `tpa_code` and `client_code`, sorted by `status` (`Not Reconciled` first) and descending `ABS(variance_amount)`.

| Column Name | Data Type | Nullable | Population & Formatting Rules |
| :---- | :---- | :---- | :---- |
| `tpa_code` | String | No | TPA identifier (e.g., `TPA01`). |
| `claim_number` | String | No | Claim identifier (e.g., `CLM-000142`). |
| `claimant_number` | String | Yes | Claimant identifier from ITD summary (or transaction if orphan). |
| `client_code` | String | No | Client identifier (e.g., `CL100`). |
| `claimant_name` | String | Yes | Full name of claimant. |
| `policy_number` | String | Yes | Associated insurance policy number. |
| `accident_date` | Date (YYYY-MM-DD) | Yes | Date of loss / accident. |
| `itd_net_incurred` | Float (0.00) | No | `net_incurred` from `claim_itd_summary` (`0.00` if orphan transaction). |
| `txn_sum_net_incurred` | Float (0.00) | No | Aggregated `SUM(net_incurred)` of `POSTED` rows in `claim_transactions`. |
| `variance_amount` | Float (0.00) | No | Signed difference: `ROUND(itd_net_incurred - txn_sum_net_incurred, 2)`. |
| `within_tolerance` | Boolean | No | `True` if `ABS(variance_amount) <= tolerance_limit`, else `False`. |
| `status` | String | No | Strictly `"Reconciled"` or `"Not Reconciled"`. |
| `error_type` | String | Yes | **STRICT RULE:** Empty string `""` when `status == "Reconciled"`. Valid code from `config/error_types.yaml` when `status == "Not Reconciled"`. |
| `remark` | String | Yes | **STRICT RULE:** Empty string `""` when `status == "Reconciled"`. Populated forensic explanation from `investigation_rules.yaml` (or HITL override) when `status == "Not Reconciled"`. |
| `data_load_timestamp` | ISO-8601 String | No | Snapshot load timestamp (`YYYY-MM-DDTHH:MM:SSZ`). |

## **2\. `investigation_findings.csv` (Exceptions Only)**

Contains only rows where `status == "Not Reconciled"`, providing audit traceability for the Investigation Agent and HITL reviewers.

* Columns: tpa\_code, claim\_number, itd\_net\_incurred, txn\_sum\_net\_incurred, variance\_amount, error\_type, rule\_id, evidence\_summary, supporting\_tables\_checked, remark, hitl\_override\_flag (True/False).

## **3\. reconciliation\_report.md and reconciliation\_report.html**

Executive summary documents generated by the Reporting Agent containing:

1. Run Scope & Executive Summary Narrative  
2. Key Performance Indicators (Total Claims, Reconciled Count & %, Exception Count & %, Gross Variance Exposure, Net Variance)  
3. Root-Cause Breakdown Table grouped by `error_type` (Claim Count, % of Exceptions, Total Variance \$, Severity)  
4. HITL Review & Override Summary  
5. Actionable Remediation Plan per Error Category

## **4\. `run_metadata.json`**

```
{
  "run_id": "run_20250512_143022_a1b2c3d4",
  "tpa_code": "TPA01",
  "client_code": "CL100",
  "tolerance_limit": 5.00,
  "output_dir": "outputs/TPA01_CL100_20250512_143022",
  "models": {
    "investigation": { "provider": "openai", "model_name": "gpt-4o" },
    "reporting": { "provider": "anthropic", "model_name": "claude-3-7-sonnet-latest" }
  },
  "metrics": {
    "total_claims": 350,
    "reconciled_count": 308,
    "exception_count": 42,
    "reconciliation_rate_pct": 88.0,
    "total_abs_variance": 18450.75
  },
  "hitl": {
    "status": "APPROVED",
    "overrides_applied": 3,
    "reviewed_by": "BSA_User"
  },
  "timestamps": {
    "started_at": "2025-05-12T14:30:22Z",
    "completed_at": "2025-05-12T14:31:05Z"
  }
}
```

# **8\. Streamlit Frontend Specification (Business-Friendly UI)**

The user interface (`ui/streamlit_app.py`) targets **Streamlit 1.68.0+** and provides a clean, executive-ready workspace designed for Business Systems Analysts and Finance Controllers.

## **UI Architecture & Feature Mapping**

1. **Sidebar — Run Setup & Model Configuration (`st.sidebar`):**  
   * **Scope Selectors:** Dynamic `st.selectbox` widgets populated from distinct `tpa_code` and `client_code` values in `claim_itd_summary`.  
   * **Tolerance Control:** `st.number_input("Variance Tolerance ($)", min_value=0.0, max_value=1000.0, value=5.00, step=0.50)`.  
   * **Independent LLM Selectors:** Two grouped sections ("Investigation Agent Model" and "Reporting Agent Model") reading from `config/models.yaml` with `provider` and `model_name` dropdowns.  
   * **Action Trigger:** Primary `st.button("Start Reconciliation Run", type="primary", use_container_width=True)`.  
2. **Tab 1 — Live Pipeline Monitor:**  
   * Displays a 5-stage horizontal progress stepper (`Supervisor` \-\> `Reconciliation` \-\> `Investigation` \-\> `HITL Review` \-\> `Reporting`) using `st.columns(..., border=True)` and `st.status` containers.  
   * Shows live execution logs, active model badges, and real-time claim counters (`Total Claims`, `Reconciled`, `Exceptions Flagged`).  
3. **Tab 2 — HITL Review & Approval Workspace:**  
   * Active whenever `hitl_status == "PENDING"` (graph paused at `interrupt()`).  
   * **Filter & Inspector:** Filter exceptions by `error_type` or `rule_id`. Clicking/selecting a claim loads a side-by-side detail panel comparing `claim_itd_summary` fields against individual `claim_transactions` rows and supporting audit evidence (`etl_batch_log`, `claim_adjustments_audit`).  
   * **Interactive Grid (`st.data_editor`):** Displays all `Not Reconciled` rows with `error_type` configured as `st.column_config.SelectboxColumn` (bound to `config/error_types.yaml` codes) and `remark` configured as an editable `st.column_config.TextColumn`. Read-only numeric columns are locked (`disabled=True`).  
   * **Decision Controls:**  
     * `st.text_area("Re-investigation Instructions / Audit Notes")`  
     * `st.button("Approve & Generate Report", type="primary")` \-\> Resumes LangGraph with `Command(resume={"action": "APPROVE", "edited_rows": ...})`.  
     * `st.button("Reject & Re-run Investigation")` \-\> Resumes LangGraph with `Command(resume={"action": "REJECT", "feedback": ...})`, routing back to the Investigation Agent.  
4. **Tab 3 — Executive Results & Artifacts:**  
   * **KPI Summary Row:** 4-column metric layout using `st.columns(4, border=True)` displaying `Total Claims`, `Reconciled Rate (%)`, `Open Exceptions`, and `Total Variance Exposure ($)`.  
   * **Visual Analytics:** Interactive bar and donut charts rendered via `st.echarts_chart` (or Altair fallback if custom ECharts option dict is toggled) illustrating exception counts and dollar exposure grouped by `error_type`.  
   * **Report Viewer & Downloads:** Renders `reconciliation_report.md` inline and provides dedicated `st.download_button` controls for `reconciliation_result.csv`, `investigation_findings.csv`, `reconciliation_report.md`, `reconciliation_report.html`, and `run_metadata.json`.

# **9\. Recommended Repository Structure & Phased Build Plan for Claude Code**

## **Project Directory Layout**

```
insurance-claim-recon-mas/
├── .env.example
├── pyproject.toml
├── requirements.txt
├── README.md
├── config/
│   ├── error_types.yaml
│   ├── investigation_rules.yaml
│   └── models.yaml
├── db/
│   ├── schema.sql
│   └── connection.py
├── scripts/
│   └── generate_synthetic_data.py
├── tools/
│   └── sql_investigation_tools.py
├── agents/
│   ├── supervisor_agent.py
│   ├── reconciliation_agent.py
│   ├── investigation_agent.py
│   └── reporting_agent.py
├── app/
│   ├── state.py
│   ├── llm_factory.py
│   ├── graph.py
│   └── run_manager.py
├── ui/
│   └── streamlit_app.py
├── outputs/
│   └── .gitkeep
└── tests/
    ├── test_reconciliation_agent.py
    ├── test_llm_factory.py
    ├── test_sql_guardrails.py
    └── test_graph_hitl.py
```

## **5-Phase Incremental Build Checklist for Claude Code**

* **Phase 1: Database Layer & Synthetic Data Engine**  
  * Create `db/schema.sql` and `db/connection.py` (managing both `SQLAlchemy` engine and `psycopg_pool` connection pool).  
  * Implement `scripts/generate_synthetic_data.py` to populate `1,000` ITD claims, `20,000` transactions, supporting audit tables, and all 7 planted exception categories plus sub-`$5.00` tolerance noise.  
  * *Verification:* Run DDL and generator script; execute SQL verification queries confirming row counts and planted variance counts per `tpa_code`.  
* **Phase 2: Configuration Registry & Model-Agnostic LLM Factory**  
  * Create `config/models.yaml`, `config/error_types.yaml`, and `config/investigation_rules.yaml`.  
  * Implement `app/llm_factory.py` with provider validation and environment variable checks.  
  * *Verification:* Run `pytest tests/test_llm_factory.py` testing mock/live instantiation across OpenAI, Anthropic, Google, and Ollama configurations without hardcoded model strings.  
* **Phase 3: Core Agents & Read-Only Investigation Tools**  
  * Implement `tools/sql_investigation_tools.py` with strict SQL AST/regex read-only guardrails bound to the `recon_readonly` database role.  
  * Implement `agents/reconciliation_agent.py` (verifying `Reconciled` rows have empty `error_type` and `remark` in `reconciliation_result.csv`).  
  * Implement `agents/investigation_agent.py` (structured output parsing via Pydantic to populate `error_type`, `remark`, `rule_id`, and `evidence_summary`) and `agents/reporting_agent.py`.  
  * *Verification:* Run `pytest tests/test_reconciliation_agent.py` and `tests/test_sql_guardrails.py`.  
* **Phase 4: LangGraph Orchestration & PostgreSQL HITL Checkpointer**  
  * Implement `app/state.py`, `agents/supervisor_agent.py`, and `app/graph.py` wiring conditional edges, `interrupt()` HITL node, and `PostgresSaver` (`LANGGRAPH_STRICT_MSGPACK=true`).  
  * Implement `app/run_manager.py` to manage `start_run()`, `get_run_state()`, and `resume_hitl_run()`.  
  * *Verification:* Run `pytest tests/test_graph_hitl.py` validating: (a) 0-exception shortcut to Reporting, (b) pause at HITL when exceptions \> 0, (c) rejection loop back to Investigation, and (d) approval flow to final report artifacts.  
* **Phase 5: Streamlit Frontend & End-to-End Integration**  
  * Build `ui/streamlit_app.py` with the Sidebar setup, Live Pipeline Monitor, `st.data_editor` HITL review workspace, and Executive Results/Download tab.  
  * *Verification:* Launch Streamlit (`streamlit run ui/streamlit_app.py`), execute an end-to-end run on `TPA01` / `CL100`, edit an exception in HITL, approve, and inspect all 5 generated files in `outputs/TPA01_CL100_<timestamp>/`.

# **10\. Non-Functional Requirements & Guardrails**

## **1\. Read-Only SQL Guardrails for Investigation Tools**

All LangChain `@tool` functions exposed to the Investigation Agent must enforce defense-in-depth read-only execution:

* **Database-Level Isolation:** Tools connect strictly using the `recon_readonly` PostgreSQL user, which holds `SELECT` privileges exclusively on domain tables and zero write access to `reconciliation_runs`, `reconciliation_exceptions`, or LangGraph checkpoint tables.  
* **Query Validation Interceptor:** Before executing any dynamic inspection query, `tools/sql_investigation_tools.py` validates that the normalized SQL string begins with `SELECT` or `WITH`, contains no semicolons (`;`) or SQL comments (`--`, `/*`), rejects forbidden keywords (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `GRANT`, `REVOKE`, `COPY`, `EXECUTE`), and automatically wraps queries in a `LIMIT 100` safety ceiling.

## **2\. Checkpoint Serialization & State Security**

* Enforce `os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"` prior to initializing `PostgresSaver` so state serialization rejects non-primitive arbitrary Python objects.  
* Store only JSON-serializable primitives (`str`, `int`, `float`, `bool`, `list`, `dict`) inside `ReconciliationState`.

## **3\. Resilience, Rate-Limit Handling & Deterministic Fallback**

* **Retry Policy:** Wrap LLM invocations in `tenacity` exponential backoff (`wait_exponential(min=2, max=30)`, `stop_after_attempt(3)`) for transient HTTP `429` rate limits or `503` provider timeouts.  
* **Graceful Degradation:** If an LLM provider fails after retries or an API key is missing during a demo run, the Investigation Agent logs the error to `ReconciliationState["errors"]`, falls back to deterministic rule matching (`ERR_UNCLASSIFIED` if ambiguous), and still allows the HITL reviewer and Reporting Agent to complete the audit workflow without losing progress.  
* **Audit Logging:** Use Python's `logging` module with structured JSON formatting outputting `run_id`, `agent_name`, `tpa_code`, `claim_number`, and execution latency (`ms`) for every step.

# **11\. Definition of Done (DoD)**

Before marking the **Insurance Claim Reconciliation Multi-Agent System (Prototype)** complete, Claude Code must verify all acceptance criteria across the six verification pillars below.

## **11.1 Database & Synthetic Data Acceptance Criteria**

- [ ] **Schema & Role Provisioning:** `db/schema.sql` executes cleanly on PostgreSQL 15+ creating all 7 tables (`claim_itd_summary`, `claim_transactions`, `etl_batch_log`, `claim_adjustments_audit`, `tpa_data_mapping`, `reconciliation_runs`, `reconciliation_exceptions`) and the `recon_readonly` role with `SELECT`\-only grants.  
- [ ] **Deterministic Data Generation:** `scripts/generate_synthetic_data.py --reset` runs deterministically and idempotently, populating \~`1,000` rows in `claim_itd_summary` and \~`20,000` rows in `claim_transactions` across `TPA01`/`TPA02`/`TPA03` and `CL100`/`CL200`.  
- [ ] **Exception & Tolerance Distribution:** Planted data includes \~3% sub-tolerance noise (`±$0.01` to `±$4.95`) and \~12% exceptions spanning all 7 error codes (`ERR_DUP_TXN`, `ERR_MISSING_BATCH`, `ERR_TIMING_CUTOFF`, `ERR_VOID_MISMATCH`, `ERR_MANUAL_ADJ`, `ERR_ORPHAN_TXN`, `ERR_ROUNDING_FX`).

## **11.2 Configuration & Model-Agnostic LLM Factory**

- [ ] **Zero Hardcoded Models:** Zero hardcoded model names exist anywhere in `agents/`, `app/`, or `ui/`; all models resolve via `config/models.yaml` and `app/llm_factory.py`.  
- [ ] **Multi-Provider Resolution:** `LLMFactory.get_llm()` supports independent provider/model switching for Investigation and Reporting agents across OpenAI, Anthropic, Google Gemini, and Ollama, and raises clear errors if required API keys are missing.  
- [ ] **Dynamic Rule Loading:** `config/error_types.yaml` and `config/investigation_rules.yaml` are valid YAML and loaded dynamically at runtime.

## **11.3 Agentic Pipeline & LangGraph HITL Checkpointer**

- [ ] **Supervisor Agent:** Routes deterministically without an LLM: validates inputs, creates `outputs/<tpa_code>_<client_code>_<YYYYMMDD_HHMMSS>/`, skips Investigation/HITL when exception count is `0`, and loops back to Investigation if HITL returns `REJECTED`.  
- [ ] **Reconciliation Agent:** Matches at `(tpa_code, claim_number)` grain using `FULL OUTER JOIN` (catching orphan transactions), applies configurable `±$5.00` tolerance, and marks sub-tolerance claims as `Reconciled`.  
- [ ] **Investigation Agent & SQL Guardrails:** Processes only `Not Reconciled` rows, uses read-only SQL tools bound to `recon_readonly` (blocking DML/DDL, semicolons, and comments with `LIMIT 100`), and applies deterministic rule fallback if an LLM API fails.  
- [ ] **LangGraph HITL Checkpointer:** LangGraph `PostgresSaver` is configured with `LANGGRAPH_STRICT_MSGPACK=true`, `autocommit=True`, and `row_factory=dict_row`; execution pauses cleanly at `interrupt()` for HITL review and resumes via `Command(resume=...)`.  
- [ ] **Reporting Agent:** Consumes post-HITL finalized data and marks `reconciliation_runs.status = 'COMPLETED'`.

## **11.4 Output Artifacts & CSV Data Contract**

- [ ] **Complete Artifact Bundle:** Every run creates all 5 artifacts in `outputs/<tpa_code>_<client_code>_<YYYYMMDD_HHMMSS>/`: `reconciliation_result.csv`, `investigation_findings.csv`, `reconciliation_report.md`, `reconciliation_report.html`, and `run_metadata.json`.  
- [ ] **Strict CSV Rule Verified:** In `reconciliation_result.csv`, every row with `status == "Reconciled"` has strictly blank `""` values for both `error_type` and `remark`; every row with `status == "Not Reconciled"` has a valid `error_type` from `config/error_types.yaml` and a populated forensic `remark` grounded in `config/investigation_rules.yaml` (or the HITL override).  
- [ ] **Database & CSV Audit Parity:** `reconciliation_exceptions` in PostgreSQL matches `investigation_findings.csv` and preserves HITL reviewer audit fields (`hitl_reviewed_by`, `hitl_status`, `hitl_updated_at`).

## **11.5 Streamlit Frontend & End-to-End Sign-Off**

- [ ] **Clean Application Launch:** `streamlit run ui/streamlit_app.py` launches cleanly with no console or runtime errors.  
- [ ] **Dynamic Sidebar Controls:** Sidebar dynamically loads `tpa_code`, `client_code`, tolerance input (`$5.00` default), and independent LLM dropdowns for Investigation and Reporting.  
- [ ] **End-to-End Workspace Verification:** All 3 tabs function end-to-end: Live Pipeline Monitor stepper, HITL Review Workspace (`st.data_editor` edits persist to CSV/DB, both Approve and Reject/Re-investigate work), and Executive Results (KPIs, charts, inline report preview, and working download buttons for all 5 artifacts).

## **11.6 Automated Test Suite Sign-Off**

- [ ] **Pytest Suite Execution:** All test suites pass with zero failures: `pytest tests/test_reconciliation_agent.py tests/test_llm_factory.py tests/test_sql_guardrails.py tests/test_graph_hitl.py`.  
- [ ] **Documentation Completeness:** `README.md` documents setup, environment variables (`.env.example`), database initialization, synthetic data seeding, and Streamlit launch commands.

## **Final Sign-Off Verification Matrix**

| Pillar | Verification Command / Action | Expected Outcome | Status |
| :---- | :---- | :---- | :---- |
| **11.1 DB & Data** | `psql -f db/schema.sql && python scripts/generate_synthetic_data.py --reset` | 7 tables \+ `recon_readonly` created; \~1,000 ITD claims & \~20,000 txns seeded with all 7 error codes \+ tolerance noise. | \[ \] Verified |
| **11.2 LLM Factory** | `pytest tests/test_llm_factory.py` | Zero hardcoded models; OpenAI, Anthropic, Gemini & Ollama resolve dynamically via `config/models.yaml`. | \[ \] Verified |
| **11.3 Graph & HITL** | `pytest tests/test_graph_hitl.py tests/test_sql_guardrails.py` | Deterministic routing, read-only SQL enforcement, `PostgresSaver` checkpointing, and HITL interrupt/resume pass. | \[ \] Verified |
| **11.4 CSV & Artifacts** | `pytest tests/test_reconciliation_agent.py` | All 5 files generated; `Reconciled` rows have blank `error_type`/`remark`; DB matches CSV findings. | \[ \] Verified |
| **11.5 Streamlit UI** | `streamlit run ui/streamlit_app.py` | Clean launch; all 3 tabs, `st.data_editor` HITL edits/re-runs, charts, and 5 artifact downloads succeed. | \[ \] Verified |
| **11.6 Full Suite & Docs** | `pytest` \+ review `README.md` | All unit/integration tests pass; setup, `.env.example`, seeding, and launch instructions documented. | \[ \] Verified |


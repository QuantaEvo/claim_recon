> **Superseded by `recon_plan_v2.md`.** Phase 1 is complete; do not build from this file.

# Implementation Plan: Insurance Claim Reconciliation Multi-Agent System

## Context
The spec describes a prototype that reconciles ITD claim summaries against transaction ledgers (PostgreSQL), investigates exceptions with an LLM, pauses for BSA review (LangGraph `interrupt()`), and writes audit reports, with a Streamlit UI. The project is greenfield: only `git init`, a remote (`QuantaEvo/claim_recon`), and an empty Python 3.12 venv exist.

**Spec location:** it is inside `venv/.claude/specs/`, so ignoring `venv/` would drop it from git.

**Step 0 (on approval):** copy this plan to `.claude/plans/recon_project_initialize.md` (the requested path; plan mode only allows writing here), move the spec to `.claude/specs/`, and add `.gitignore` (`venv/`, `.env`, `__pycache__/`, `.pytest_cache/`, `outputs/*` except `.gitkeep`, `.claude/settings.local.json`). No commit or push unless asked.

## Changes to the spec (found in review)

| # | Spec problem | Plan |
|---|---|---|
| 1 | Default models are retired or retiring: both Claude IDs and `o3-mini` are gone, `gpt-4o`/`-mini` shut down 2027-01-14, Gemini 2.5 requests are rerouted | `models.yaml`: investigation `openai/gpt-6.2-sol`, reporting `anthropic/claude-sonnet-5-6`; also `gpt-6-luna`, `claude-haiku-5-5`, `gemini-3.8-flash`, `gemini-3.5-flash-lite` |
| 2 | Current Claude models reject non-default `temperature`; forced tool calls also fail, which breaks default `with_structured_output` | Per-model `supports_temperature` flag (false for the new Claude and OpenAI reasoning models); structured output via `ProviderStrategy` / `method="json_schema"`; flat schema, no dict fields |
| 3 | Listed Ollama models are not installed | Use installed `qwen3.5:9b` (default local) and `qwen2.5-coder:7b` |
| 4 | RULE_003 matches any failed batch for the TPA, so unrelated claims get `ERR_MISSING_BATCH`; `etl_batch_log` has no claim link | Require claim-level evidence: the claim has `FAILED_BATCH` rows whose batch is `FAILED`/`PARTIAL`. The generator always inserts those rows |
| 5 | RULE_007 has no FX data to check | Classify by elimination: no other rule matches, claim currency is not USD, and variance is at most 45 (configurable) |
| 6 | Orphans have no ITD row, so filtering after the FULL OUTER JOIN loses them | Filter `tpa_code`/`client_code` inside each CTE; take claimant fields and load timestamp from transactions; only `POSTED` rows are summed |
| 7 | DDL has markdown escapes, invalid `GRANT CONNECT ON DATABASE current_database`, non-idempotent indexes, hard-coded role password | Clean SQL, `IF NOT EXISTS`; role and grants created in Python with password from `.env` |
| 8 | No module for the deterministic fallback in section 10.3 | Add `agents/rule_engine.py` |
| 9 | `st.echarts_chart` needs Streamlit 1.64+; `use_container_width` is deprecated | Pin `streamlit>=1.69`, use `width="stretch"` |

## Layout
Project root is this folder (no nested `insurance-claim-recon-mas/`). Follow spec section 9, plus `agents/rule_engine.py`, `app/logging_setup.py`, `app/settings.py`, `docker-compose.yml` (postgres:16), `scripts/init_db.py`, `__init__.py` files, and `tests/conftest.py`.

## Phases
Each phase ends with its tests passing before the next starts.

### 1. Database and synthetic data
- `requirements.txt`, `pyproject.toml`, `.env.example` (DB URLs, read-only password, API keys, `LANGGRAPH_STRICT_MSGPACK=true`), `docker-compose.yml`.
- `db/schema.sql` (7 tables from spec section 4), `db/connection.py` (SQLAlchemy engine; psycopg pool with `autocommit`, `dict_row`; separate read-only pool), `scripts/init_db.py`.
- `scripts/generate_synthetic_data.py --reset`: seed 42, fixed base timestamp (no `now()`), 1,000 ITD claims, about 20,000 transactions, TPA01/CL100 about 350 claims. About 85% clean, 3% sub-tolerance, 12% planted across the 7 codes. One anomaly per claim; clean rows load before the ITD snapshot so they never trigger the cutoff rule.
- Also writes a ground-truth file (claim to expected code) used only by tests.

### 2. Config and LLM factory
- `config/error_types.yaml`, `investigation_rules.yaml`, `models.yaml` (spec sections 3 and 6, with the changes above).
- `app/llm_factory.py`: spec's `LLMFactory`, plus the temperature flag, Ollama `max_tokens`, env overrides. An env provider override without a model is an error, not a mismatched pair.

### 3. Agents and tools
- `agents/reconciliation_agent.py`: parameterized FULL OUTER JOIN, `Decimal` arithmetic, `reconciliation_result.csv` with the section 7 columns and sort order.
- `tools/sql_investigation_tools.py`: parameterized `@tool`s on the read-only role; validator (SELECT/WITH only, no `;` or comments, word-boundary keyword block, `LIMIT 100` wrap) and a read-only transaction.
- `agents/rule_engine.py`: rules in priority order returning code, `rule_id`, evidence, remark from template. It must work with no LLM.
- `agents/investigation_agent.py`: LangChain agent with the tools and a Pydantic response. Validate `error_type` against the taxonomy; numbers always come from the database. `tenacity` retries, then fall back to the rule engine and record the error.
- `agents/reporting_agent.py`: KPIs and tables computed in Python; the LLM writes only the narrative and remediation text (template fallback). Writes `.md`, escaped `.html`, `run_metadata.json`.

### 4. LangGraph and HITL
- `app/state.py` (spec schema, JSON primitives only), `agents/supervisor_agent.py`, `app/graph.py`, `app/run_manager.py` (`start_run`, `get_run_state`, `resume_hitl_run`).
- Load `.env` and check `LANGGRAPH_STRICT_MSGPACK` **before** importing LangGraph.
- The HITL node re-runs from the top on resume, so `AWAITING_HITL` is set in the preceding step and writes after `interrupt()` are upserts.
- Rejection sets `RE_INVESTIGATING` and returns to investigation with the feedback. Approval marks rows `APPROVED` or `OVERRIDDEN`, rewrites both CSVs, then reports.
- Zero exceptions: `hitl_status=SKIPPED`, straight to reporting.

### 5. Streamlit UI and docs
- `ui/streamlit_app.py`: sidebar, three tabs per spec section 8; `run_id` kept in session state and the URL so a paused run survives a refresh.
- `README.md`.

## Verification
Prerequisites: start Docker Desktop (the daemon is not running now). No `psql` is installed, so `scripts/init_db.py` applies the schema.

1. `venv\Scripts\python -m pip install -r requirements.txt`
2. `docker compose up -d`; `python scripts/init_db.py`; `python scripts/generate_synthetic_data.py --reset` (run twice, same counts).
3. `pytest`: the four spec test files plus
   - rule engine matches the planted ground truth for every code;
   - reconciled rows have blank `error_type`/`remark`;
   - read-only role is refused writes;
   - graph paths (no exceptions, pause, reject loop, approve) with a fake LLM;
   - no model name strings in `agents/`, `app/`, `ui/`.
4. `streamlit run ui/streamlit_app.py`: run TPA01/CL100, edit a row, reject once, approve, check all 5 artifacts and DB parity.

## Limits on live LLM testing
No `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GOOGLE_API_KEY` is set in this shell. Tests use fake models, and the end-to-end run can use local Ollama. Hosted providers stay unverified until you add keys to `.env`; their model IDs come from vendor docs checked today.

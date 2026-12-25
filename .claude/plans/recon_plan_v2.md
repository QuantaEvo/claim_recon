# Build Plan v2 (Phases 2 to 7)

Spec: `.claude/specs/recon_spec_v2.md` (section numbers below refer to it). This replaces the remaining phases in `recon_project_initialize.md`.

## Status

**Phase 1 is complete (audited 2026-12-25).** The database is seeded (1,000 ITD claims, 20,157 transactions), all 10 seed checks return OK, the read-only role has no write privileges, the generator reproduces its files exactly, and the UI loads without errors.

- [x] Phase 1: database, seed data, model selection UI
- [x] Phase 2: configuration, skills, database access, LLM factory
  - Notes (2026-12-25): pytest 43 passed after `sql/06_hitl_migration.sql` was run in pgAdmin. Added `pytest.ini` (testpaths = tests) so pytest does not collect from `venv/`. Logging setup has no test; smoke-checked only.
- [x] Phase 3: reconciliation, evidence queries, rule engine (no LLM)
  - Notes (2026-12-25): pytest 94 passed. TPA01/CL100 = 353 claims, 43 exceptions. All 120 planted exceptions match ground truth; all six scopes match status and variance. Decisions: the reconciliation query raises `run_readonly_query`'s row cap to 10000 (only that query; the 100-row cap stays for the tools); reconciliation_result.csv carries the rule-engine error_type and remark for exceptions until review rewrites it; `agents/__init__.py` and `tools/__init__.py` added.
- [x] Phase 4: Investigation and Reporting Agents
  - Notes (2026-12-25): pytest 135 passed (94 earlier + 41 new: `test_investigation_agent.py` 23, `test_reporting_agent.py` 18 including a 2-way parametrized test). No paid calls. `scripts/live_smoke_test.py` run once with approval on 2026-12-25 with Haiku 5.5: 7 of 7 claims matched ground truth, 0 fallbacks, latency 3.2 to 7.3 s per claim. ERR_UNCLASSIFIED is not in the sample (no ground-truth claim has it). Differences from spec: `investigate_all` also takes keyword-only `feedback`, `previous`, `run_id` (for Phase 5 re-investigation and logs); timeout is the constant `AGENT_TIMEOUT_SECONDS = 120`; `build_report` returns text and `write_report_files` writes the 3 report files, while the CSVs and `report_paths` are Phase 5's job; the fallback `state["errors"]` append (spec 8.4) is left to the Phase 5 investigate node; `run_metadata.metrics` also has `net_variance`.
- [x] Phase 5: graph, human review, run manager
  - Notes (2026-12-25): pytest 167 passed (135 earlier + `test_graph_hitl.py` 10, `test_run_manager.py` 19, `test_store_db.py` 1, `test_graph_postgres.py` 2). The PostgreSQL tests run the real `create_agent` path with a fake model and cover a restart (a new graph and checkpointer resume a paused run). No paid calls; no leftover run rows. Differences from spec: `app/store.py` added (all run-table SQL, injected into the graph so tests use a fake); `agents/supervisor_agent.py` holds validation and run IDs; run-table reads use `app_pool()` because `sql/02` revokes the read-only role from `reconciliation_runs` and `reconciliation_exceptions` (found by the PostgreSQL test); `get_report_files` finds files from `reconciliation_runs.output_folder`, since there is no report_paths column; attention reason and rule-engine type go in `evidence_json`; both CSVs are rewritten on REJECT as well as APPROVE, so edits are on disk; `PostgresSaver.setup()` creates LangGraph's checkpoint tables in the database on first use.
- [x] Phase 6: Streamlit
  - Notes (2026-12-25): pytest 195 passed (167 earlier + `test_ui.py` 28: AppTest for each of the 6 phases with a fake run_manager, start/approve/send-back/continue/error paths, editor edits seeded through session state, decision building and filter tests, `$` escaping, missing files, UI import guard). Real run_manager smoke-checked read-only (scopes and unknown run). No API calls, no pgAdmin. Differences from spec: UI error codes are read from `config/error_types.yaml` (the UI does not import `agents`); `ui/display.py` added for `escape_dollars` and `money`; metric values are also `$`-escaped; the five stages are Reconcile, Investigate, Review, Report, Complete, and Report shows only once COMPLETED because the graph sends no progress while writing the report; Start is disabled only when the selected run is RUNNING; charts use `st.bar_chart`. Manual check still to do: start a run, refresh during review, edit one claim, send back two, approve, read the report, download all 5 files.
- [x] Phase 7: live run and documentation
  - Notes (2026-12-25): live run approved by the user. `run_20261225_210722_cc2c4aba`, TPA01/CL100, Haiku for both roles: 43 of 43 exceptions match ground truth (100.0%) before any edit; 0 fallbacks; 0 flagged; 55 s; token cost not tracked. Findings CSV matches `reconciliation_exceptions` for all 43 rows. No model IDs in `agents/`, `app/`, `tools/`, `ui/`. README updated. Approved by GG (reviewer name as given) with no edits: run COMPLETED, report has the 8 sections in order, narrative source LLM, fallback count 0, 5 files on disk. Remaining manual check: open the Report tab and download the 5 files in the browser.

## Working rules

1. One phase per session. Read the spec sections listed for it, then the existing files you will change.
2. Do not edit `sql/01`-`05`, the generator or the seed data.
3. Never print or commit `.env`. Tests make no paid LLM calls.
4. Run Python as `venv\Scripts\python`.
5. A phase is done when its tests **and** all earlier tests pass. Never weaken a test to make it pass.
6. If the spec looks wrong or a library behaves differently, stop and report it. Do not design around it.
7. When done, tick the phase above and add a short "Notes" line under it.

## Phase 2: configuration, skills, database access, LLM factory
Spec: 2, 3, 4, 8.1 (YAML), 12, Appendix A

- `requirements.txt`: remove `sqlalchemy` and `tenacity`, add `jinja2`.
- `config/models.yaml`: `max_tokens: 8000` for both roles.
- `.env.example`: add `INVESTIGATION_MAX_CONCURRENCY=4`. The app defaults to 4 if it is missing from `.env`.
- `config/error_types.yaml`, `config/investigation_rules.yaml`, three `SKILL.md` files, `outputs/.gitkeep`.
- `app/settings.py`, `app/db.py`, `app/skill_loader.py`, `app/logging_setup.py`.
- `app/llm_factory.py`: `get_llm(role, provider, model_name)` built on `app/model_catalog.py`. Omit `temperature` unless allowed; `max_retries=3`; a clear error for an inactive provider or missing key; import provider packages only inside their branch.
- `tests/__init__.py`, `tests/conftest.py` (first line: `import app.settings`).
- `sql/06_hitl_migration.sql`. **Stop and ask the user to run it in pgAdmin.**

Tests: `test_config.py`, `test_skill_loader.py`, `test_llm_factory.py` (Claude gets no temperature, missing key raises, provider change without a matching model raises), `test_db.py` (both pools connect, read-only write is refused, new columns exist).

## Phase 3: reconciliation, evidence queries, rule engine
Spec: 2, 3, 4, 5, 7, 8.1, 8.2 (remark layout)

- `app/state.py`, `agents/artifacts.py` (both CSV writers), `agents/reconciliation_agent.py`, `tools/sql_investigation_tools.py`, `agents/rule_engine.py`.
- `classify(claim)` returns the code, evidence, IDs, tables, expected variance and texts for the fixed remark.

Tests: `test_reconciliation_agent.py` (353 and 43; empty fields on reconciled rows; column order; every claim matches ground truth across all six scopes), `test_sql_guardrails.py`, `test_rule_engine.py` (all 120 exceptions match; expected variance equals actual for rules 1-6).

## Phase 4: Investigation and Reporting Agents
Spec: 2, 5, 8, 10, 12

- `agents/investigation_agent.py`, `agents/reporting_agent.py`, `templates/report.md.j2`, `templates/report.html.j2`.
- `scripts/live_smoke_test.py`: investigates one claim per error code with the real model and prints expected against actual. It is not part of `pytest`. **Ask the user before running it: it uses their API key.**

Tests: `test_investigation_agent.py` (peak concurrency is 4 or less; order kept; a failure or timeout affects one claim; a 401 stops further LLM calls; each attention flag; identical remark layout for both sources), `test_reporting_agent.py` (8 sections in order, zero-exception report, HTML escaping, invented figure triggers fallback, LLM failure triggers fallback).

## Phase 5: graph, human review, run manager
Spec: 2, 4, 5, 6, 7, 8.3, 9, 10, 12

- `agents/supervisor_agent.py`, `app/graph.py` (`build_graph(checkpointer, deps)` so tests can inject fakes), `app/run_manager.py`.

Tests: `test_graph_hitl.py` with `InMemorySaver` and fakes: zero-exception path; pause; approve; edit; send-back re-runs only chosen claims and keeps other edits; two send-back rounds; an edit from round 1 is still `OVERRIDDEN` after approval in round 2; `hitl_gate` writes nothing. `test_run_manager.py`: invalid decisions rejected before resume; double resume refused; error sets `FAILED`; a new graph on the same saver resumes. One `PostgresSaver` test on the real database that runs the real `create_agent` path with a fake chat model and asserts `source == "LLM"` for every claim (this catches a missing `checkpointer=False`, which `InMemorySaver` hides), removing its rows from the run tables and its checkpoints with `delete_thread(run_id)`.

## Phase 6: Streamlit
Spec: 5, 6 (run_manager), 9, 11

- Keep `ui/streamlit_app.py` as the shell; add `run_tab.py`, `review_tab.py`, `report_tab.py`. The UI imports `run_manager`, not the agents.
- Put decision building (`edited_rows`, `claim_numbers`) in a plain function so it can be tested without a browser.

Tests: `test_ui.py` with `AppTest` and a fake `run_manager` for each phase value; decision building; filters keep edits, and switching between two filters with the same row count does not move an edit to another claim; dollar signs escaped; missing report file handled.

Manual check for the user: start a run, refresh during review, edit one claim, send back two, approve, read the report, download all 5 files.

## Phase 7: live run and documentation
Spec: 13

- **With the user's approval,** run `TPA01/CL100` with Haiku. Record accuracy before edits, fallback count, flagged claims, run time and approximate token cost.
- If accuracy is below 95%, report the wrong claims and suggest changes to the skill text. Do not tune against ground truth without asking.
- Update `README.md`; go through every item in spec section 13 and report what passed and what did not.

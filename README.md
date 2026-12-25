# Insurance Claim Reconciliation

Reconciles TPA claim summaries (`claim_itd_summary`) against transaction ledgers (`claim_transactions`), investigates exceptions with Claude, pauses for BSA review, and writes audit reports. Full design: `.claude/specs/`. Build plan: `.claude/plans/`.

## 1. Configure `.env`

Copy `.env.example` to `.env` (already present locally) and fill in every `your-...` value:

- `POSTGRES_*`: your pgAdmin server connection
- `RECON_READONLY_PASSWORD`: password for the read-only role (used in step 3)
- `ANTHROPIC_API_KEY`: the only provider active right now

Leave `OPENAI_*`, `GOOGLE_*`, `OLLAMA_*` commented out until you want those providers.

## 2. Create the schema and seed data (pgAdmin Desktop)

Create an empty database in pgAdmin (for example `claim_recon`), open the Query Tool on it, and run these files **in order** (open file, F5):

| Order | File | What it does |
|---|---|---|
| 1 | `sql/01_schema.sql` | 7 tables and indexes |
| 2 | `sql/02_readonly_role.sql` | read-only role `recon_readonly` (replace the password placeholder first) |
| 3 | `sql/03_seed_synthetic_data.sql` | ~1,000 claims, ~20,000 transactions, all planted issues (~4 MB, takes a few seconds) |
| 4 | `sql/04_verify_seed.sql` | every row should say `OK` |
| 5 | `sql/05_reconciliation_query.sql` | example reconciliation for one TPA/client scope |

To regenerate the seed data (same output every time, seed 42), run `python scripts/generate_synthetic_data.py` and then re-run file 3.

The LangGraph checkpoint tables are created by the app on its first HITL run (`PostgresSaver.setup()`). You do not create them by hand.

## 3. Run the UI

```powershell
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
streamlit run ui/streamlit_app.py
```

Pick a TPA and client, the two models and the tolerance in the sidebar, then press **Start reconciliation run**. The run pauses in the **Review** tab (enter a reviewer name first). Approve, or send chosen claims back with feedback, and the **Report** tab shows the report and 5 downloads. Claude models are live. Other providers appear as `[placeholder - not active]` and fall back to Claude with a warning.

## 4. Live run result (TPA01/CL100, Haiku)

Run `run_20261225_210722_cc2c4aba`, both agents on `claude-haiku-5-5`, tolerance $5.00, measured at the review pause (before any human edit):

| Measure | Result |
|---|---|
| Claims and exceptions | 353 claims, 43 exceptions |
| Accuracy against ground truth | 43 of 43 (100.0%) |
| Fallbacks (rule engine used) | 0 |
| Flagged for attention | 0 |
| Run time (investigation) | 55 s, 4 in parallel |
| Approximate token cost | not recorded (the app does not track token usage) |

Approved by GG with no edits. The run is COMPLETED: the report has the 8 sections in order, the narrative came from the LLM with 0 fallbacks, and all 5 files are written to `outputs/TPA01_CL100_20261225_210722/`.

## Decisions

- **Default model:** `claude-haiku-5-5` for both agents (cheapest Claude). Switch to `claude-sonnet-5-6` in `.env` or the dropdown if investigation quality is too low.
- **Retired models in the original spec were replaced:** Claude 3.x and `gpt-4o`/`o3-mini` are gone or shutting down; Ollama models in the spec are not installed locally.
- **Temperature:** Claude 5-family models reject non-default temperature, so the factory omits it for them (`allow_temperature` in `config/models.yaml`).
- **No Docker:** PostgreSQL runs through pgAdmin Desktop; all setup is plain SQL.

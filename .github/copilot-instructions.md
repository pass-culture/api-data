# Repository Instructions: `data-gcp` (Contextual Multi-Armed Bandit)

This repository owns the **data engineering (dbt), Airflow orchestration, batch model training, offline evaluation, and Vertex AI export** for our Contextual Multi-Armed Bandit (MAB) system. The serving API lives in the separate repository `api-data`.

## Repository Map (verified against code, 2026-12-28)
- dbt project: `orchestration/dags/data_gcp_dbt/` (layers `raw/intermediate/mart/export/metrics/machine_learning`).
- Existing recommendation telemetry pipeline: `int_pcreco__past_offer_context_sink.sql` → `int_pcreco__displayed_offer_event.sql` → `mrt_native__daily_home_recommendation_offer.sql` / `ml_reco__ranking_endpoint_training.sql`. This is not the MAB decision-log and reward pipeline.
- **A Firebase `ViewItem` source exists**: `int_firebase__native_daily_item_viewed` unions `..._v2` and `..._legacy`. It is not proven unique on `(reco_call_id, viewed_item_id)`: v2 deduplicates at a wider grain, the union uses `UNION ALL`, and legacy rows have a NULL `item_displayed_timestamp`. Reuse this source for the observation gate only after validating key coverage, duplicates, and legacy timestamp handling; it is not yet joined to MAB reward logic.
- Candidate arm implementations today: `jobs/ml_jobs/algo_training` (Two-Tower), `jobs/ml_jobs/graph_recommendation` (graph embeddings), `jobs/ml_jobs/retrieval_vector` (LanceDB semantic retrieval). `jobs/ml_jobs/ranking_endpoint` is a Vertex AI prediction-serving reference (Flask `/predict`, `instances`/`predictions` contract), not a bandit.
- No bandit interface, `eligible_arms`/`propensity`/`arm_id`/`model_version`/`context_snapshot` columns, or IPS/DR evaluator exist yet — treat the contract below as the **target design**, not current behavior.
- Sink coverage is a data-quality risk: `explo_tracking/findings.md` reports an `unknown`-origin gap in its 2026-12-12 sample; the adjacent `api-data` playlist pipeline skips sink logging for unauthenticated users. Remeasure coverage and establish whether these users belong in the training population before relying on sink completeness.
- Existing sink fields are legacy telemetry, not the MAB contract: `call_id`, `offer_item_id`, zero-based `offer_order`, and retrieval/ranking metadata do not supply the per-slot MAB decision fields.

## Tooling (verified)
- Python 3.12, `uv` (root project); each `jobs/ml_jobs/<job>` is its own uv project with its own Python version.
- Lint: `make ruff_check` / `make ruff_fix` (root). SQL: `make sqlfmt_check` / `make sqlfmt_fix` for `orchestration/dags`.
- dbt: `uv run dbt build -s <model>` from `orchestration/dags/data_gcp_dbt/`, target `local` only — never `dev`/`stg`/`prod`/`sandbox`/`elementary`.
- Orchestration tests: `uv run pytest tests` from `orchestration/` (env vars per `orchestration/AGENTS.md`).
- Per-job tests: `uv sync --all-extras && PYTHONPATH=. uv run pytest tests` from the job folder.

## Core Contract (Must Match `api-data`)
- **Primary Join Key:** `(reco_call_id, item_id)` — links each logged playlist item from `api-data` with Firebase events (`ViewItem`, `ConsultOffer`).
- **Arm Definition (`arm_id`):** Exclusively **recommendation sources** in v1 (e.g., `two_tower_user_item`, `two_tower_item_item`, `gemma_vector_search`, `graph_embedding`, `trending`).
- **Selection Mechanism:** Source-first slot allocation; each row in the decision log represents one displayed item with its `rank_position`, `arm_id`, `eligible_arms`, `propensity`, `model_version`, and exact `context_snapshot`.
- **Observation Gate:** Filter strictly to **seen items (`ViewItem = 1`)**. Items with `ViewItem = 0` are excluded (`NULL`) from training so they do not inject false negatives.
- **Reward Policy (Global Company Policy):**
  - `ViewItem = 1` AND `ConsultOffer = 1` (within 24h): `w_click + w_div * diversity_gain(user, item)`
  - `ViewItem = 1` AND `ConsultOffer = 0` (after 24h): `0`
  - `ViewItem = 0`: excluded (`NULL`)
  - `w_click` and `w_div` are global dbt vars / training config—never hardcoded onto individual arms.
- **Attribution Window:** `24 hours` from the decision timestamp.
- **Update Cadence:** Daily batch updates orchestrated via **Apache Airflow**.

## Context Features
Train strictly on the logged `context_snapshot` from BigQuery (never retroactively re-fetch Postgres features):
- `user_id`, `device`, `country`, `hour`
- Two-Tower user embedding + mean semantic embedding of the last 5 interactions
- User diversity state features (category, subcategory, venue type, location)

## Architectural Rules
- **Modular Bandit Interface:** Design policies (**LinUCB**, **Contextual Thompson Sampling**) behind a common interface (`select_arm`, `fit`/`update`, `predict_proba`, `save`/`load`) supporting `eligible_arms` masking.
- **Offline Evaluation:** Always use logged `propensity` and `eligible_arms` for unbiased offline evaluation (**IPS** / **Doubly Robust**) before promoting a model to Vertex AI.
- **Schema Changes:** Flag any change to `reco_call_id`, `item_id`, `arm_id`, `eligible_arms`, `propensity`, or `context_snapshot`—it must be mirrored in `api-data`.

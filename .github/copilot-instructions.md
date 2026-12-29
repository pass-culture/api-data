# Repository Instructions: `api-data` (Contextual Multi-Armed Bandit API)

This repository owns the **Cloud Run serving API** for our Contextual Multi-Armed Bandit (MAB) system. Data pipelines (dbt), Airflow orchestration, training, and Vertex AI exports live in the separate repository `data-gcp`.

## Current State vs. Target (read this before editing serving code)
- The live service is `apps/recommendation_v2/` (FastAPI, Python 3.13, `uv`). `apps/recommendation/api/` is legacy/decommissioned (empty).
- Today's pipeline is **retrieve → rank → diversify** (see `src/controllers/pipeline_playlist_recommendation.py`), not yet the ADR's **source-first slot allocation**. Treat MAB work as a redesign, not a rename.
- A UUID v4 **`call_id`** is generated in `src/controllers/pipeline_playlist_recommendation.py`; `unique_call_id` in `src/schemas/playlist_recommendation.py` is a separate UUID. **Keep `call_id` throughout `api-data`** (API payload, Postgres, BigQuery logging columns), not `reco_call_id`. The target client/Firebase contract echoes the value as `reco_call_id`; current Firebase flattening extracts raw `callId`/`call_id` before aliasing it downstream, so verify the client contract with `data-gcp`.
- Cache hits preserve the original `call_id`, generate a new `unique_call_id`, and emit no new tracking rows. Resolve this behavior against the per-request decision-logging target before implementing MAB.
- Per-offer logging exists in `src/core/tracking.py` / `src/schemas/tracking_payload.py` through Cloud Logging and the BigQuery sink (stdout is configured locally). Logging is invoked synchronously for returned offers, skips guests and cache hits, and lacks `arm_id`, `eligible_arms`, `propensity`, and `model_version`. Existing `offer_order` is zero-based; the ADR's target `rank_position` is one-based. Returned offers are not necessarily viewed.
- The Vertex AI client (`src/connectors/vertex_api.py` + `src/services/vertex.py`) is already a layered, swappable adapter — reuse this pattern for the bandit arm-selection client rather than creating a new abstraction.
- Tooling: `uv` (`uv sync --locked`, `uv run ...`), `ruff` (lint), `ty` (type check), `pytest` with mandatory `unit`/`integration` markers (CI fails if a test is unmarked). Commands: `make unit-test`, `make integration-test`, `make test-coverage-term`, or `uv run ruff check .` / `uv run ty check` from `apps/recommendation_v2/`.
- CI reference: `.github/workflows/ci_api_reco_v2.yml` (lint, type-check, marked-tests, tests).

## Core Contract (Must Match `data-gcp`)
- **Primary Join Key:** `(call_id, item_id)` on the `api-data` side, reconciled in `data-gcp` with downstream Firebase `reco_call_id` and the agreed item identifier — generate a UUID v4 `call_id` server-side for every playlist request and return it alongside the items so the client can carry it back into Firebase events (`ViewItem`, `ConsultOffer`) as `reco_call_id`. Verify the raw event parameter name before relying on this target contract.
- **Arm Definition (`arm_id`):** Exclusively **recommendation sources** in v1 (e.g., `two_tower_user_item`, `two_tower_item_item`, `gemma_vector_search`, `graph_embedding`, `trending`).
- **Selection Mechanism:** **Source-first (slot allocation)** — for each slot in the playlist, determine `eligible_arms`, call Vertex AI to choose an `arm_id` over `eligible_arms`, and fetch the item from that source.
- **Decision Logging (Cloud Run Sink → BigQuery):** Log asynchronously **one row per displayed item** in the playlist:
  - `call_id`, `user_id`, `item_id`, `rank_position` (extend existing `offer_order` — confirm semantics match before renaming)
  - `arm_id`, `eligible_arms`, `propensity` (computed strictly over `eligible_arms`)
  - `model_version`, `timestamp` (UTC)
  - Exact **`context_snapshot`** sent to the model

## Serving Flow
1. Receive recommendation request and generate `call_id`.
2. Fetch agreed user features from **Postgres** and combine them with request-time features such as device and hour. Embedding sources and dimensions, freshness, and missing-feature behavior remain contract decisions.
3. For each playlist slot, compute `eligible_arms` and call the **Vertex AI custom endpoint** via a clean, swappable client interface (to allow in-process serving later if needed).
4. Fetch the recommended item from each selected source and assemble the ranked playlist.
5. Asynchronously log one row per displayed item to the Cloud Run Sink (BigQuery).
6. Return the ranked playlist and `call_id` to the client.

## Architectural Rules
- **Decoupled Policy Weights:** Never compute or hardcode `w_click` / `w_div` in `api-data`—reward policy lives strictly in `data-gcp`.
- **Traffic Splitting / Comparison:** Keep the Vertex AI client interface aware of `model_version` so we can compare policies online (A/B or shadow mode).
- **Resilience & Cold Start:** Guard Postgres and Vertex AI calls with explicit timeouts and a configurable fallback (uniform random over `eligible_arms` vs. default source).
- **Strict Pydantic Validation:** Validate all request/response payloads and the logged `context_snapshot` schema.
- **Schema Changes:** Flag any change to `call_id` (aka `reco_call_id` in Firebase), `item_id`, `arm_id`, `eligible_arms`, `propensity`, or `context_snapshot` so it stays aligned with `data-gcp`.

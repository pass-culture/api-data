# ADR-001: Contextual Multi-Armed Bandit Architecture & Tracking Contract

- **Status:** Accepted / Locked for v1
- **Date:** 2026-12-28
- **Repositories:** `data-gcp` (dbt, Airflow, training, Vertex AI export) · `api-data` (Cloud Run serving API)
- **Orchestration:** Apache Airflow

---

## 1. Context & Objectives

We are building a **Contextual Multi-Armed Bandit (MAB)** system end-to-end—covering event tracking, ETL, model training, online serving, and deployment. The design must:

1. Optimize recommendation decisions while balancing **conversion** and **cultural/venue/location diversity** at the **item level**.
2. Support **comparing multiple bandit algorithms** (e.g., LinUCB vs. Contextual Thompson Sampling) both offline and online.
3. Fit cleanly into our existing GCP stack (**Cloud Run → BigQuery → dbt → Postgres → Airflow / Vertex AI**).

---

## 2. Core Architectural Decisions

| Dimension | Decision | Notes / Rationale |
| :--- | :--- | :--- |
| **Bandit Type** | **Contextual Bandit** (fixed arms in v1) | Candidates: **LinUCB**, **Contextual Thompson Sampling**. Interface must be modular to allow easy comparison. |
| **Arm Definition (`arm_id`)** | **Recommendation sources** (exclusively in v1) | e.g., `two_tower_user_item`, `two_tower_item_item`, `gemma_vector_search`, `graph_embedding`, `trending`. |
| **Selection Mechanism** | **Source-first (slot allocation)** | For each slot $k$ in the playlist (`reco_call_id`), the bandit selects an `arm_id` from `eligible_arms`, and that source supplies the item. |
| **Eligibility Masking** | Log `eligible_arms` per slot | Some sources may be unavailable for certain contexts (e.g., cold-start users). `propensity` is computed strictly over `eligible_arms`. |
| **Primary Join Key** | `(reco_call_id, item_id)` | `reco_call_id` identifies the full playlist call; `item_id` identifies the specific item displayed/interacted with. |
| **Observation Gate** | **Seen items only (`ViewItem = 1`)** | Unseen playlist items (`ViewItem = 0`) are excluded (`NULL`) from training to prevent false negatives. |
| **Reward Signal** | **Item-level, click-gated diversity reward** | Computed in dbt using global company policy weights (`w_click`, `w_div`), decoupled from arms and serving API. |
| **Attribution Window** | **24 hours** | Seen items with no qualifying `ConsultOffer` within 24h are imputed as `0`. |
| **Update Cadence** | **Daily / Batch updates** (orchestrated via Airflow) | Aligns with the 24h Firebase attribution delay. |
| **Feature Serving** | Fetched from **Postgres** by `api-data` at request time | Keeps the API payload lightweight for clients. |
| **Algorithm Comparison** | **Both** offline evaluation & online traffic splitting | Offline replay (IPS / Doubly Robust via logged `propensity` & `eligible_arms`) + Online A/B or shadow mode in the API. |
| **Repository Split** | `data-gcp` (dbt, training, model export) / `api-data` (Cloud Run API) | Clear separation between data/ML pipelines and serving backend. |

---

## 3. Item-Level Reward & Global Company Policy

Diversity belongs to the **item** the user interacted with—not hardcoded onto the arm. Weights `w_click` and `w_div` are defined as **global company policy** (dbt vars / training config in `data-gcp`), allowing offline re-weighting without changing `api-data` or the arms.

$$r(\text{user}, \text{item}) = \begin{cases} w_{\text{click}} + w_{\text{div}} \cdot \text{diversity\_gain}(\text{user}, \text{item}) & \text{if } \text{ViewItem} = 1 \text{ and } \text{ConsultOffer} = 1 \text{ (within 24h)} \\ 0 & \text{if } \text{ViewItem} = 1 \text{ and } \text{ConsultOffer} = 0 \\ \text{excluded (NULL)} & \text{if } \text{ViewItem} = 0 \end{cases}$$

- **`diversity_gain(user, item)`**: Computed by comparing the clicked item's **category, subcategory, venue type, and location** (and/or embeddings) against the user's recent history (e.g., last 5 interactions).
- **Click-gating**: `w_div` only applies when `ConsultOffer = 1`, preventing the bandit from favoring diverse items that users ignore.

---

## 4. Logging Schema (One Row per Displayed Item)

`api-data` logs one row per item in the returned playlist via the Cloud Run Sink to BigQuery:

| Field | Type | Purpose |
| :--- | :--- | :--- |
| `reco_call_id` | `STRING` | Playlist call identifier (UUID v4 generated server-side) |
| `user_id` | `STRING` | User identifier |
| `item_id` | `STRING` | Exact item displayed in the playlist |
| `rank_position` | `INT64` | Slot index in the playlist (1, 2, 3…) — needed to account for position bias |
| `arm_id` | `STRING` | Recommendation source that generated this item |
| `eligible_arms` | `ARRAY<STRING>` | Sources available for this slot/context after business/context filtering |
| `propensity` | `FLOAT64` | Probability of selecting `arm_id` over `eligible_arms` |
| `model_version` | `STRING` | Algorithm/version identifier (for online A/B or shadow mode) |
| `timestamp` | `TIMESTAMP` | UTC decision timestamp |
| `context_snapshot` | `JSON` | Exact features sent to Vertex AI (`device`, `country`, `hour`, Two-Tower embedding, mean semantic embedding of last 5 interactions, user diversity state) |

---

## 5. End-to-End Data & ML Flow

```text
[data-gcp (Airflow + dbt)]
  ├── Build user features & embeddings in BigQuery
  └── sync_recommendation: BigQuery → GCS → API Postgres
                                      │
                                      ▼
Client Request
  │
  ▼
[api-data (Cloud Run)]
  ├── 1. Fetch user features & embeddings from Postgres
  ├── 2. Determine eligible_arms per slot → call Vertex AI Endpoint (source-first)
  ├── 3. Source supplies top item for each slot → assemble ranked playlist
  ├── 4. Return playlist + reco_call_id to client
  └── 5. Async Cloud Run Sink logs 1 row per item to BigQuery
                                                                    │
Firebase Events (ViewItem, ConsultOffer with reco_call_id, item_id) ┘
                                                                    │
                                                                    ▼
[data-gcp (Airflow + dbt)]
  ├── 1. dbt joins playlist items <-> Firebase events on (reco_call_id, item_id) within 24h
  ├── 2. Filter strictly to seen items (ViewItem = 1)
  ├── 3. Compute item-level reward using global company policy (w_click, w_div)
  ├── 4. Batch training (LinUCB / Contextual Thompson Sampling) + Offline Eval (IPS / DR)
  └── 5. Export winning/candidate model artifacts to Vertex AI Endpoint
```

### 5.1 User Feature Building & Serving

- **Build (`data-gcp`):** Create a dbt model in BigQuery with one row per `user_id` containing the user features needed by the MAB, including the relevant user embeddings, recent-interaction semantic embedding, and diversity state. Define and document each feature's type, computation window, nullability, and freshness; add dbt tests for the user key and feature contract. Request-time features such as device and hour are supplied by the API rather than precomputed in the user model.
- **Sync (`data-gcp`):** Extend the existing `sync_recommendation` BigQuery-to-Cloud SQL jobs and their Airflow DAG to export the dbt output via GCS into API Postgres. Configure the columns and types, target table, and materialized view as needed. Schedule the sync after a successful dbt build, and make the refreshed data available to the API only after the import and any view refresh succeed. The existing `enriched_user` / `enriched_user_mv` path is a reference; the target layout for MAB features remains to be decided.
- **Serve (`api-data`):** Add the Postgres schema/model and retrieval needed to load these features by `user_id` at request time. Combine them with request-time features into the MAB context and pass it to the Vertex AI endpoint. The exact context sent must be recorded in `context_snapshot` for training and evaluation, rather than reconstructed later from the latest user row.
- **Contract & operations:** Keep feature names, types, transformations, and versioning aligned between dbt, Postgres, API serving, and training. Track the feature generation time and monitor sync failures and feature freshness. Define how missing, stale, or invalid features affect eligibility and fallback before enabling serving.

---

## 6. Architectural Note: Vertex AI Custom Endpoint vs. In-Process Cloud Run

- **Pros:** Clean decoupling between `data-gcp` (ML lifecycle) and `api-data` (serving backend), native versioning and traffic splitting for online comparison (LinUCB vs. Thompson Sampling).
- **Watch-outs:** Extra network hop/latency (Cloud Run → Postgres → Vertex AI) and always-on endpoint cost.
- **Recommendation:** Start with **Vertex AI custom endpoint** behind a clean, swappable client interface in `api-data` so in-memory serving can be substituted later if latency or cost becomes a bottleneck.

---

## 7. Remaining Open Questions (TBD)

- [ ] **Duplicate clicks:** If a user triggers multiple `ConsultOffer` events for the same `(reco_call_id, item_id)` within 24h, do we deduplicate to a single click?
- [ ] **Exact `diversity_gain` formula & policy weights:** Finalize the exact metric combining category/subcategory/venue/location and initial `w_click` / `w_div` defaults.
- [ ] **Cold start & fallback policy:** Uniform random across eligible sources vs. default heuristic (e.g., `trending`) when a model is unavailable or times out.
- [ ] **`propensity` storage detail:** Scalar for the chosen `arm_id` vs. full probability map across `eligible_arms` (helpful for Doubly Robust evaluation).
- [ ] **User feature contract:** Finalize the feature set, embedding sources and dimensions, refresh cadence and acceptable staleness, Postgres table/view layout, and behavior for missing or invalid features.

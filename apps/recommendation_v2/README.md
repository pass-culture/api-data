# Data Recommendation API V2

Recommendation API V2 built with **FastAPI**, **PostgreSQL/PostGIS**, and **Google Cloud Vertex AI**.

This service acts as the core recommendation engine for the pass Culture platform, responsible for generating highly personalized, geo-localized, and diverse cultural playlists for our users.

## 📖 API Documentation

Once the server is running, interactive API documentation is available at:
👉 `<uri-api>/docs` (Swagger UI)

### Source-first slot allocation

`POST /slot_allocation/{user_id}` is an uncached, opt-in alternative; the existing
playlist endpoint is unchanged. It uses the same authentication and location
query parameters. Example body:

```json
{"model_version": "linucb-v1", "size": 20, "is_authenticated": true, "device": "ios", "country": "FR"}
```

`is_authenticated` defaults to `false` and must be set by the calling backend from
its own session, never by trusting a user ID. Decisions log it as `true` only when
the flag is set **and** the user exists in Postgres. `device` and `country` are
optional request context.

The usual playlist filters are supported, except QPI. The response contains a fresh
UUID v4 `call_id`, `reco_call_id`, and `playlist_recommended_offers`: an ordered list
of resolved offer IDs, as in the playlist endpoint. It also contains ordered
`items` with item/offer IDs, one-based `rank_position`, source decision, propensity
and context snapshot. Items without a resolvable offer are not returned.
Keep `call_id` unchanged in api-data; clients echo it as `reco_call_id` in Firebase.

User counters come from `enriched_user_mv`. Policy features come from the data-gcp
table `public.mab_user_features`, read by `user_id`: an embedding or diversity
state is used only when its status is `valid` and all values are finite, otherwise
it is `null` in the snapshot. Statuses and `feature_as_of` are logged too. A
missing row, table or database error masks the arms and the playlist is still
served. `hour` is the current UTC hour.

The bandit arms are `user_based`, `gemma_vector_search` and `graph_embedding`:

- `user_based` is eligible for warm users with a valid Two-Tower embedding.
- `gemma_vector_search` and `graph_embedding` are **always masked** for now: their
  endpoints need seed item IDs, which the feature contract does not provide.

So `user_based` is currently the only selectable arm (propensity `1.0`): these
decisions have no overlap between arms and **must not be used to train or evaluate
a policy**. `booking_trend_desc` (tops) is a fallback-only source, never an arm.

Each slot selects a source before fetching its items. A source is loaded lazily
once per request. Already-booked items and duplicate item/offer IDs are excluded.
Shorter or empty playlists are valid when sources run out.

The dependency `get_slot_policy_client` returns the `VertexAPI` adapter and can be
replaced with an in-process implementation of `fetch_slot_allocation`. Following
the data-gcp serving contract, the endpoint receives one instance with exactly
`context_snapshot` and `eligible_arms`, and must return one prediction:

```json
{
  "arm_id": "user_based",
  "propensity": 1.0,
  "selection_probabilities": {"user_based": 1.0},
  "model_version": "linucb-v1"
}
```

Probabilities must cover exactly the eligible arms, be finite and nonnegative and
sum to one. `propensity` must be positive and equal the selected arm's probability,
and `model_version` must match the requested one.

#### Fallback

A slot is filled outside the bandit when the policy fails (`policy_failure`), the
selected source fails or is empty (`selected_source_failure`,
`selected_source_empty`), or no arm is eligible (`no_eligible_arms`). The offer
comes from reciprocal rank fusion (`rrf`) of the available sources. Only if RRF
fails, it comes from the configured default source or a uniformly drawn one.
Fallback rows have `decision_type: "fallback"`, `fallback_source`,
`fallback_reason`, `model_version: "fallback:<source>"`, and a `null` `arm_id`,
`propensity` and `selection_probabilities`.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `VERTEX_SLOT_ALLOCATION_ENDPOINT_NAME` | `contextual_mab_policy_stg` | Policy endpoint display name |
| `SLOT_ALLOCATION_POLICY_TIMEOUT` | `0.3` | Total policy call budget in seconds, including endpoint discovery |
| `SLOT_ALLOCATION_DATABASE_TIMEOUT` | `1.0` | Each user-feature/source-resolution DB operation budget |
| `SLOT_ALLOCATION_SOURCE_TIMEOUT` | `2.0` | Each source retrieval budget |
| `SLOT_ALLOCATION_FALLBACK` | `uniform` | After an RRF failure: `uniform` random source or `default` source |
| `SLOT_ALLOCATION_DEFAULT_ARM` | `booking_trend_desc` | Source used by `default`; uniform if it has no offer |

An `enriched_user_mv` timeout returns HTTP 503 rather than silently fabricating
user data.

**BigQuery/data-gcp contract:** slot decisions extend the existing tracking sink
rows with `item_id`, `rank_position`, `arm_id`, `eligible_arms`,
`is_authenticated`, `propensity`, `selection_probabilities`, `model_version`,
`decision_type`, `fallback_source`, `fallback_reason`, UTC `timestamp` and the
exact `context_snapshot` sent to the policy. Existing tracking payloads stay
unchanged. FastAPI background tasks emit one row per displayed item after the
response; delivery is best-effort. Unit tests cover serialization only: **validate
ingestion into BigQuery on staging before enabling training.** Reward policy and
its weights remain exclusively in data-gcp.

In Streamlit, open **Allocation par source**, select a user and location/filters,
enter the deployed policy's **Version du modèle**, and request 1-20 offers.
The page displays the same offer carousel as the other routes, in playlist order,
plus a per-position table of selected/eligible sources, propensity and actual
model version (including fallbacks). The full response expander exposes `call_id`
and every context snapshot for debugging. QPI is intentionally unavailable here.
Set **Point de départ** to **Offre (similaires)** to call the similar offer route
below with an input offer and the selected user.

#### Similar offer slot allocation

`POST /slot_allocation/similar_offer/{offer_id}?user_id=...` allocates slots from
an input offer. It takes the same `location` query parameters and returns the same
response as the user route. The body accepts `model_version`, `size`,
`categories`, `subcategories`, `search_group_names`, `device`, `country` and
`is_authenticated`.

The offer is resolved to its item, which seeds all three arms. `user_based` is
Two-Tower **item-to-item** here (the `/similar_offers` coreservation model), so it
does not require a user embedding. The input offer and item are never returned.
An offer that is not recommendable masks every arm and only tops fills the slots;
the response is empty if the only requested search group is books or music.

Rows are logged with `context: "slot_allocation_item"`, the input offer in
`offer_origin_ids`, and `input_offer_id`, `input_item_id` and
`input_search_group_name` in `context_snapshot` (all null on the user route).
**data-gcp only reads `slot_allocation`, so these rows are not used for training
until its decision model is updated.**

---


## 🚨 Coding Standards & Best Practices

Before writing any code or submitting a Pull Request, it is mandatory to read and follow our development standards.
👉 **[Read the API V2 Development Best Practices Guide on Notion](https://www.notion.so/passcultureapp/Qu-elles-sont-les-regles-a-respecter-pour-developper-l-API-de-recommendation-2eaad4e0ff988090b54df96129776d9e?source=copy_link)**

Ensure your code complies with our quality standards. While pre-commit hooks will format your code automatically when you commit, you can (and should) run these checks manually during development:

```bash
# Auto-fix linting and formatting issues
ruff check --fix

# Run strict type checking on the source code
ty check src
```

---

## 🏗️ How it Works: The Recommendation Pipeline

The V2 API operates as a recommendation funnel. It takes millions of potential cultural offers and progressively filters, resolves, scores, and mixes them to return a tailored playlist of up to 60 personalized items.

To drastically decrease repetitive computations and speed up subsequent identical user queries, the API utilizes a **Redis** caching layer with two independent strategies: one that intercepts identical HTTP requests and one that avoids redundant spatial SQL queries during offer resolution.

👉 **[Read the full Cache Strategies documentation](docs/cache_strategies.md)**

Here is the step-by-step lifecycle of a single request:

### 0. ⚡ Cache Interception (`connectors/redis_api.py`)
* **The Goal:** Provide instant responses for identical repeated queries while ensuring data freshness.
* **Process:** Two independent caching strategies are applied at different stages of the pipeline. See **[`docs/cache_strategies.md`](docs/cache_strategies.md)** for a detailed explanation of both strategies, their cache key formats, TTL logic, and configuration flags.

### 1. 👤 Contextualization (`core/user_context.py`, `core/geo.py`)
* **The Goal:** Build a snapshot of the user's state at request time.
* **Process:** Retrieves the user's interaction history (bookings, clicks) and uses PostGIS spatial intersection to find their geographical zone (French 'IRIS'). This stage critically determines if the user is in a "Cold Start" state.

### 2. 🔍 Candidate Retrieval (`core/retrieval.py` -> Vertex AI)
* **The Goal:** Cast a wide net to fetch up to 150 relevant candidate items.
* **Process:** Incoming HTTP parameters (price limits, dates, categories) are translated into vector-search constraints. The primary Vertex AI model is then called to fetch raw items based on the user's profile and these filters.

### 3. 📍 Spatial Resolution (`core/retrieval.py` -> PostgreSQL/PostGIS)
* **The Goal:** Convert abstract ML items (e.g., "The Matrix Movie") into concrete, real-world offers (e.g., "Screening at 8 PM, 2km away").
* **Process:** Digital items are resolved directly in code. Physical items are routed to a PostGIS database query that uses window functions (`ST_Distance`) to retain only the single closest venue for each item.

### 4. 🥇 ML Ranking (`core/ranking.py` -> Vertex AI)
* **The Goal:** Score and re-order the resolved physical and digital offers.
* **Process:** A secondary Vertex AI Ranking model evaluates a dense feature vector (time of day, exact distance, remaining user credit, etc.) to predict the highest probability of engagement and sorts the playlist accordingly.

### 5. 🔀 Diversification (`core/diversification.py`)
* **The Goal:** Prevent "category fatigue" by ensuring a healthy mix of cultural domains (e.g., mixing manga, cinema, and museum tickets).
* **Process:** Offers are grouped by category. A prioritized Round-Robin interleaving algorithm shuffles these domains while respecting the initial ML ranking scores.
* **QPI variant (`core/qpi_diversification.py`):** QPI playlists use a dedicated strategy instead, alternating blocks of at most 3 offers per QPI answer. It is kept separate so it never affects the classic diversification.

### 6. 📈 Telemetry & Feedback Loop (`core/tracking.py` -> GCP Sink)
* **The Goal:** Record the exact context of the recommendation for future model training.
* **Process:** The final playlist and user context are logged as a structured JSON payload. A GCP Sink intercepts this specific log and streams it into BigQuery, serving as the Ground Truth for the Data Science team.

---

## 📂 Folder Structure

```text
src/
├── api/              # FastAPI Routes (HTTP Controllers)
├── config/           # Centralized configuration & Environment variables
├── connectors/       # Adapters bridging core logic and external services (e.g., VertexAPI, Redis)
├── core/             # Core recommendation engine logic
│   ├── pipeline.py         # 1. Main orchestrator tying all steps together
│   ├── user_context.py     # 2. User state management & ML feature engineering
│   ├── geo.py              # 3. PostGIS spatial queries for user location
│   ├── retrieval.py        # 4. Candidate fetching & Spatial routing
│   ├── ranking.py          # 5. Scoring via Vertex Ranking
│   ├── diversification.py  # 6. Business rules & Round-Robin mixing
│   └── tracking.py         # 7. GCP Logging for BigQuery ingestion
├── models/           # SQLAlchemy database models (PostGIS/DB schema)
├── schemas/          # Pydantic models (Input/Output strict validation)
├── services/         # External infrastructure clients (Vertex, DB, Redis, H3, Logger)
└── streamlit/        # Streamlit UI acting as a visual proxy for the API
    ├── app.py            # Router (st.navigation): home page + one page per endpoint
    ├── endpoint_pages.py # Registry of endpoint pages (add new endpoint pages here)
    └── pages/            # Home.py + one page per API endpoint

tests/
├── api/              # Route integration tests
└── conftest.py       # Pytest common fixtures
```

---

## 🛠️ How to DEV (Local Environment)

### 1. Prerequisites
We use `uv`, an ultra-fast tool for managing Python versions and virtual environments:
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 2. Environment Setup

Configuration is split across two types of files:

| File | Purpose |
|------|---------|
| `.env` | Base configuration for the application (DB, GCP, Redis, logging, etc.) |
| `.env.<env>` | Environment-specific overrides for remote access (dev, stg, prod) |

Start by creating your base configuration file:
```bash
cp .env.template .env
# Fill in the missing values
```

If you need to connect to a remote environment (staging, prod), also create the corresponding override file:
```bash
cp .env.remote.template .env.stg   # or .env.dev / .env.prod
# Fill in the remote API URLs, token, and SSH tunnel configuration
```

The `.env.<env>` file is automatically loaded on top of `.env` when you pass `DEPLOY_ENV=<env>` to any Makefile command. Variables defined in `.env.<env>` take precedence over those in `.env`.

### 3. Google Cloud Authentication
To make local calls to the Vertex AI recommendation endpoints, you must authenticate your local machine with Google Cloud:
```bash
gcloud auth application-default login
```
*💡 Note: To ensure your local behavior is ISO with production during development, prioritize using the **PROD Vertex AI models** in your `.env` file.*

### 4. Install Dependencies
```bash
make install
```

### 5. Start Redis (Development / Cache Testing)
If you wish to test or use the cache mechanism during local development, ensure Redis is running via Docker (the `Makefile` automates it when standard API targets are launched, or you can manage it directly):
```bash
make start-redis
```
*💡 Note: To actually use the cache in the API, you must also set `REDIS_CACHE_ENABLED=1` in your `.env` file.*

*(You can interact directly with the cache store via `make redis-cli` or flush it via `make reset-redis`)*

👉 **For a full explanation of the caching strategies and their configuration flags, see [`docs/cache_strategies.md`](docs/cache_strategies.md).**

### 6. Run the API (with Staging Database)
To develop and test locally using the Staging database, we use an automated SSH tunnel. You have two options depending on your needs:

#### **Option A: API Only**
Use this if you only need the backend running for local development or testing via external tools (like Postman or cURL).
```bash
make start-with-remote-db
```

#### **Option B: API + Streamlit Proxy UI (Recommended for Testing)**
This is the best way to visually inspect results, configure filters, and simulate user states (e.g., active or cold start) through a dedicated interface.
```bash
make dev-with-streamlit
```
* **Access:** Navigate to the local URL provided by Streamlit in your terminal.
* **Exit:** Press `Ctrl+C` to gracefully shut down the UI, API, and SSH tunnel simultaneously.

#### 💡 Troubleshooting & Notes
* **Manual SSH Setup:** If the tunnel fails to establish, check your `.env` variables or follow the **[Notion guide for manual SSH setup](https://www.notion.so/passcultureapp/Communiquer-avec-la-base-de-donn-es-de-l-API-Recommendation-Staging-via-sa-machine-locale-2fead4e0ff98808989e9d02d45394904?source=copy_link)**.
* **Local DB:** If you are running a fully local database instance (bypassing the tunnel), simply run `make start`.

### 7. Run Tests
```bash
make test           # all tests
make unit-test      # unit tests only
make integration-test  # integration tests only (requires Docker)
```

---

## 🔌 Accessing Remote Environments

Two dedicated Makefile commands allow you to connect to and inspect remote APIs (dev, staging, prod). Both require:
1. A `.env.<env>` file with the remote API configuration (see `.env.remote.template`).
2. `gcloud` to be authenticated (`make check-gcloud-auth`).
3. The `DEPLOY_ENV` variable to be explicitly passed — both commands **refuse to run without it**.

### Streamlit UI against a remote API

Launches a local Streamlit instance connected to a remote API through a SOCKS5 tunnel. The Streamlit sidebar lets you switch between the main API and its variant deployments (e.g. A/B/C/D test variants, when `REMOTE_API_VARIANT_URLS` is set), configure a proxy, and inspect each request in detail.

```bash
make streamlit-remote DEPLOY_ENV=stg
# or
make streamlit-remote DEPLOY_ENV=prod
```

Once started:
- Open the Streamlit URL in your browser (default: `http://localhost:8501`)
- In the sidebar, set the **Proxy SOCKS5** field to: `socks5h://localhost:1080`
- The environment banner at the top of the page confirms which API you are targeting
- The **Outils locaux** section (e.g. QPI workflow) is hidden, as it only works when the selected API URL is local (localhost)

### Access remote Swagger UI

Opens the Swagger `/docs` of a remote API directly in Google Chrome, routed through a SOCKS5 tunnel. Supports targeting a named variant deployment (e.g. A/B/C/D test variant) instead of the main one.

```bash
make access-remote-swagger DEPLOY_ENV=stg            # opens main API Swagger (REMOTE_API_URL, default)
make access-remote-swagger DEPLOY_ENV=stg VARIANT=B  # opens variant "B" Swagger (from REMOTE_API_VARIANT_URLS)
```

### Get a remote API token

Fetches a valid API token from Google Secret Manager for the specified environment. Useful to authorize requests in the Swagger UI or Streamlit.

```bash
make get-api-token DEPLOY_ENV=stg
make get-api-token DEPLOY_ENV=prod
```

*Requires `GCP_SECRET_PROJECT` and `API_RECO_TOKEN_SECRET_NAME` to be set in the corresponding `.env.<env>` file.*

### Run the Postman collection

A Postman collection to exercise the API (locally or against `dev` / `stg` / `prod`) is available in [`postman/`](postman/), along with a `make postman-run DEPLOY_ENV=<env>` helper that opens the proxy tunnel and runs it via Newman.

👉 See **[`postman/README.md`](postman/README.md)** for full usage (Newman, the Postman app, local runs, and troubleshooting).

---

## ⚙️ Configuration Reference

### Base configuration (`.env`)

Copy `.env.template` to `.env` and fill in the values.
**Note:** For security reasons, sensitive values (IPs, passwords, project IDs) are not committed. Ask the Data Science team for the correct values or check the internal documentation.

#### 🌐 API Server
| Variable | Description |
|----------|-------------|
| `FASTAPI_SERVER_PORT` | The local port where the FastAPI server will run (e.g., `8801`). |

#### 🗄️ Database Connection
Used to connect to the PostgreSQL database. When running locally with `make start-with-remote-db`, these should point to the **local end of the SSH tunnel**.

| Variable | Description |
|----------|-------------|
| `SQL_HOST` | Hostname of the DB. Usually `127.0.0.1` when using the tunnel. |
| `SQL_PORT` | Local port forwarded to the remote DB. |
| `SQL_BASE` | Name of the database. |
| `SQL_BASE_USER` | Database username. |
| `SQL_BASE_PASSWORD` | Database password. |

#### 🧠 Google Cloud & Vertex AI
| Variable | Description |
|----------|-------------|
| `GCP_PROJECT` | GCP Project ID where the Vertex AI endpoints are hosted. |
| `VERTEX_RETRIEVAL_ENDPOINT_NAME` | Name of the Vertex AI Endpoint for the Retrieval model. |
| `VERTEX_RANKING_ENDPOINT_NAME` | Name of the Vertex AI Endpoint for the Ranking model. |
| `VERTEX_GRAPH_ENDPOINT_NAME` | Name of the Vertex AI Endpoint for the Graph model. |

#### 🏗️ Infrastructure & SSH Tunnels
Used by the Makefile to establish secure tunnels to the VPC (for DB access).

| Variable | Description |
|----------|-------------|
| `GCP_ZONE` | GCP Zone where the Bastion VM is located. |
| `GCP_IAP_BASTION_INSTANCE_NAME` | Name of the Bastion VM used for the DB tunnel. |
| `GCP_BASTION_PROJECT` | GCP Project ID where the Bastion VM is hosted. |
| `REMOTE_SQL_HOST` | Internal Private IP of the Cloud SQL instance. |
| `REMOTE_SQL_PORT` | Port of the remote Postgres instance (e.g., `5432`). |

#### 🗄️ Redis Caching Layer

For a detailed explanation of the caching strategies and all related configuration flags, see **[`docs/cache_strategies.md`](docs/cache_strategies.md)**.

| Variable | Description |
|----------|-------------|
| `REDIS_CACHE_ENABLED` | Master switch — set to `1` to enable Redis caching, `0` to disable all cache strategies. Default: `0` locally. |
| `REDIS_URL` | Connection string to the Redis server (e.g., `redis://localhost:6379/0`). |
| `REDIS_CACHE_RESET_HOUR` | The hour [0-23] at which the cache automatically expires (usually `5` AM). |
| `ENDPOINT_RESPONSE_CACHE_ENABLED` | Enables the HTTP endpoint response cache. Default: `0` locally. |
| `OFFER_RESOLUTION_CACHE_ENABLED` | Enables the offer resolution cache (spatial SQL query optimization). Default: `0` locally. |

#### 🛠️ Debugging & Logs
| Variable | Description |
|----------|-------------|
| `LOGS_PRETTY_PRINT` | Set to `1` to enable colored, human-readable JSON logs for local dev. |
| `ENABLE_TRACKING_LOGS` | Set to `0` to disable sending tracking events to BigQuery during dev. |
| `SWAGGER_UI_EXAMPLE_USER_ID` | A valid User ID to pre-fill in the Swagger UI for testing. |
| `SWAGGER_UI_EXAMPLE_OFFER_ID` | A valid Offer ID to pre-fill in the Swagger UI for testing. |
| `SWAGGER_UI_EXAMPLE_OFFER_NAME` | A valid Offer name to pre-fill in the Swagger UI for testing. |

---

### Remote environment configuration (`.env.<env>`)

Copy `.env.remote.template` to `.env.dev`, `.env.stg`, or `.env.prod` and fill in the values.
These variables override the base `.env` when `DEPLOY_ENV=<env>` is passed to a Makefile command.

| Variable | Description |
|----------|-------------|
| `REMOTE_API_URL` | URL of the main remote API (used by `streamlit-remote` and `access-remote-swagger`). |
| `REMOTE_API_VARIANT_URLS` | Named alternative API deployments, e.g. A/B/C/D test variants, as comma-separated `NAME=URL` pairs (`B=https://...,C=https://...`). Optional; enables the variant selector in Streamlit and `VARIANT=<NAME>` in `access-remote-swagger`. |
| `REMOTE_API_TOKEN` | API authentication token, pre-filled in the Streamlit sidebar. |
| `REMOTE_API_SOCKS_PORT` | Local port for the SOCKS5/HTTP proxy tunnel (default: `1080`). |
| `BASTION_HTTP_PROXY_PORT` | Remote port tinyproxy listens on, on the IAP bastion — used by `http-proxy-tunnel` (default: `8888`). |
| `GCP_IAP_BASTION_INSTANCE_NAME` | Bastion VM name if different from the one in `.env`. |
| `GCP_BASTION_PROJECT` | Bastion GCP project if different from the one in `.env`. |
| `GCP_SECRET_PROJECT` | GCP project where the API token secret is stored (used by `get-api-token`). |
| `API_RECO_TOKEN_SECRET_NAME` | Name of the secret in GCP Secret Manager containing the API token (used by `get-api-token`). |

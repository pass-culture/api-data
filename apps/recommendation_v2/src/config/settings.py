"""
Centralized Configuration Module.

This module loads environment variables from a .env file (if present) and
exposes them as strictly typed Python constants. It acts as the single source
of truth for all external configurations (Database, GCP, Logging, etc.).
"""

import logging
import os
from pathlib import Path

from dotenv import load_dotenv


# --- 1. Environment Loading ---
# Resolve the path to the .env file located at the root of the src directory
environment_file_path = Path(".env")

# override=True (default) allows uvicorn's hot-reload to pick up .env changes at runtime
# (uvicorn is configured with reload_includes=[".env"], which triggers a module reimport).
# When running remote commands (streamlit-remote), the shell pre-loads
# the environment from .env.<DEPLOY_ENV> BEFORE the Python process starts. In that case,
# the Makefile injects DOTENV_OVERRIDE=0 so that load_dotenv does NOT override the env vars
# already set in the process environment, letting .env.<DEPLOY_ENV> values take precedence.
_dotenv_override: bool = bool(int(os.environ.get("DOTENV_OVERRIDE", "1")))
load_dotenv(dotenv_path=environment_file_path, override=_dotenv_override)


# --- 2. Application Environment ---
ENV: str = os.environ.get("ENV", "local")

IS_LOCAL: bool = ENV in ("local", "ci")
IS_TESTING: bool = ENV == "testing"
IS_STAGING: bool = ENV == "staging"
IS_PROD: bool = ENV == "production"
IS_CI: bool = ENV == "ci"

# Fail-fast mechanism: prevent the app from starting if the environment is unrecognized
if ENV not in ("local", "testing", "staging", "production", "ci"):  # pragma: no cover
    raise RuntimeError(f"Unknown environment detected: {ENV}")

FASTAPI_SERVER_PORT: int = int(os.environ.get("FASTAPI_SERVER_PORT", "8000"))

RECOMMENDATION_API_VERSION = 2


# --- 3. Logging Configuration ---
# Reduce log noise in production by defaulting to INFO level
LOG_LEVEL: int = logging.DEBUG

LOGS_PRETTY_PRINT: bool = bool(int(os.environ.get("LOGS_PRETTY_PRINT", "1")))


# --- 4. Database Configuration (SQL/PostgreSQL) ---
SQL_BASE_DATABASE: str = os.environ.get("SQL_BASE", "")
SQL_BASE_USER: str = os.environ.get("SQL_BASE_USER", "")
SQL_BASE_PASSWORD: str = os.environ.get("SQL_BASE_PASSWORD", "")
SQL_BASE_PORT: str = os.environ.get("SQL_PORT", "5439")
SQL_BASE_HOST: str = os.environ.get("SQL_HOST", "localhost")

API_TOKEN: str = os.environ.get("API_TOKEN", "")

# Construct the async SQLAlchemy connection string
DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://{DB_USER}:{DB_PASSWORD}@{DB_HOST}/{DB_NAME}".format(
        DB_USER=SQL_BASE_USER,
        DB_PASSWORD=SQL_BASE_PASSWORD,
        DB_HOST=f"{SQL_BASE_HOST}:{SQL_BASE_PORT}",
        DB_NAME=SQL_BASE_DATABASE,
    ),
)

DATABASE_STATEMENT_TIMEOUT_MS: int = int(os.environ.get("DB_STATEMENT_TIMEOUT_MS", "10000"))


# --- 5. Google Cloud Platform & Vertex AI ---
GCP_PROJECT: str = os.environ.get("GCP_PROJECT", "passculture-data-ehp")

VERTEX_RETRIEVAL_ENDPOINT_NAME: str = os.environ.get(
    "VERTEX_RETRIEVAL_ENDPOINT_NAME", "recommendation_user_retrieval_stg"
)

VERTEX_GRAPH_ENDPOINT_NAME: str = os.environ.get("VERTEX_GRAPH_ENDPOINT_NAME", "recommendation_graph_retrieval_stg")

VERTEX_SEMANTIC_ENDPOINT_NAME: str = os.environ.get("VERTEX_SEMANTIC_ENDPOINT_NAME", "semantic_item_retrieval_stg")

VERTEX_RANKING_ENDPOINT_NAME: str = os.environ.get("VERTEX_RANKING_ENDPOINT_NAME", "recommendation_user_ranking_stg")

VERTEX_PREDICTION_TIMEOUT: float = float(os.environ.get("VERTEX_PREDICTION_TIMEOUT", "10.0" if IS_LOCAL else "2.0"))

VERTEX_SLOT_ALLOCATION_ENDPOINT_NAME: str = os.environ.get(
    "VERTEX_SLOT_ALLOCATION_ENDPOINT_NAME", "contextual_mab_policy_stg"
)
SLOT_ALLOCATION_POLICY_TIMEOUT: float = float(os.environ.get("SLOT_ALLOCATION_POLICY_TIMEOUT", "0.3"))
SLOT_ALLOCATION_DATABASE_TIMEOUT: float = float(os.environ.get("SLOT_ALLOCATION_DATABASE_TIMEOUT", "1.0"))
SLOT_ALLOCATION_SOURCE_TIMEOUT: float = float(os.environ.get("SLOT_ALLOCATION_SOURCE_TIMEOUT", "2.0"))
SLOT_ALLOCATION_FALLBACK: str = os.environ.get("SLOT_ALLOCATION_FALLBACK", "uniform")
SLOT_ALLOCATION_DEFAULT_ARM: str = os.environ.get("SLOT_ALLOCATION_DEFAULT_ARM", "trending")

if SLOT_ALLOCATION_FALLBACK not in ("uniform", "default"):
    raise RuntimeError("SLOT_ALLOCATION_FALLBACK must be 'uniform' or 'default'")
if SLOT_ALLOCATION_DEFAULT_ARM not in (
    "two_tower_user_item",
    "two_tower_item_item",
    "gemma_vector_search",
    "graph_embedding",
    "trending",
    "user_based",
    "booking_trend_desc",
):
    raise RuntimeError("SLOT_ALLOCATION_DEFAULT_ARM is not a supported source")
if any(
    not 0 < timeout < float("inf")
    for timeout in (
        SLOT_ALLOCATION_POLICY_TIMEOUT,
        SLOT_ALLOCATION_DATABASE_TIMEOUT,
        SLOT_ALLOCATION_SOURCE_TIMEOUT,
    )
):
    raise RuntimeError("Slot allocation timeouts must be positive finite seconds")

# Human-readable descriptions logged to BigQuery via the tracking sink.
VERTEX_GRAPH_RETRIEVAL_MODEL_DESCRIPTION: str = os.environ.get(
    "VERTEX_GRAPH_RETRIEVAL_MODEL_DESCRIPTION", "Similar offers based on graph retrieval."
)
VERTEX_SIMILAR_OFFER_MODEL_DESCRIPTION: str = os.environ.get(
    "VERTEX_SIMILAR_OFFER_MODEL_DESCRIPTION", "Similar Offer Configuration (default)"
)
VERTEX_SEMANTIC_RETRIEVAL_MODEL_DESCRIPTION: str = os.environ.get(
    "VERTEX_SEMANTIC_RETRIEVAL_MODEL_DESCRIPTION",
    "Similar offers based on semantic.",
)
VERTEX_RECOMMENDATION_MODEL_DESCRIPTION: str = os.environ.get(
    "VERTEX_RECOMMENDATION_MODEL_DESCRIPTION", "Recommendation Configuration (default)"
)

# --- 6. Swagger UI for API Testing ---
SWAGGER_UI_EXAMPLE_USER_ID: str = os.environ.get("SWAGGER_UI_EXAMPLE_USER_ID", "")
SWAGGER_UI_EXAMPLE_OFFER_ID: str = os.environ.get("SWAGGER_UI_EXAMPLE_OFFER_ID", "")

# --- 7. Model Context Configuration ---
SIMILAR_OFFER_MODEL_CONTEXT: str = os.environ.get("SIMILAR_OFFER_MODEL_CONTEXT", "default")
PLAYLIST_RECOMMENDATION_MODEL_CONTEXT: str = os.environ.get("RECO_MODEL_CONTEXT", "default")

# --- 7b. Deployment Version ---
# Stable label identifying the A/B test variant served by this Cloud Run revision.
# Convention: "main" for baseline, "<ab-test-name>" for variants (e.g. "ab71-graph-music").
# Injected automatically into the HTTP cache key, API response and BigQuery tracking sink.
# See docs/ab_testing.md for the full A/B testing strategy and conventions.
AB_TEST_VARIANT_LABEL: str = os.environ.get("AB_TEST_VARIANT_LABEL", "main")

# --- 8. Tracking Configuration ---
ENABLE_TRACKING_LOGS: bool = bool(int(os.environ.get("ENABLE_TRACKING_LOGS", "1")))

# --- 9. Geospatial Configuration ---
GEOSPATIAL_RETRIEVAL_H3_RESOLUTION: int = int(os.environ.get("GEOSPATIAL_RETRIEVAL_H3_RESOLUTION", "5"))

# Fail-fast: only resolutions that are materialised as indexed
# columns on the Venue model (venue_h3_mapping_mv) are valid.
VALID_H3_RESOLUTIONS: tuple[int, ...] = (5, 6, 7, 8, 9)
if GEOSPATIAL_RETRIEVAL_H3_RESOLUTION not in VALID_H3_RESOLUTIONS:  # pragma: no cover
    raise RuntimeError(
        f"Invalid GEOSPATIAL_RETRIEVAL_H3_RESOLUTION={GEOSPATIAL_RETRIEVAL_H3_RESOLUTION!r}. "
        f"Must be one of {VALID_H3_RESOLUTIONS}."
    )

# --- 10. Redis & Cache Configuration ---
# REDIS_CACHE_ENABLED is the global master switch.
# When False, the Redis client will not connect and ALL cache strategies below are forced to False,
# regardless of their individual environment variable values.
REDIS_CACHE_ENABLED: bool = bool(int(os.environ.get("REDIS_CACHE_ENABLED", "0" if IS_LOCAL else "1")))
REDIS_URL: str = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
REDIS_CACHE_RESET_HOUR: int = int(os.environ.get("REDIS_CACHE_RESET_HOUR", "5"))
REDIS_CA_CERT_PATH: str = os.environ.get("REDIS_CA_CERT_PATH", "")  # Path to PEM file for Redis TLS
REDIS_AUTH_STRING: str = os.environ.get("REDIS_AUTH_STRING", "")  # Optional auth string for Redis
REDIS_TIMEOUT_SECONDS: float = float(os.environ.get("REDIS_TIMEOUT_SECONDS", "0.3"))

# Cache Strategy Flags
# Each flag controls an independent caching strategy.
# All are automatically forced to False if REDIS_CACHE_ENABLED (the master switch) is off,
# even if the individual env var is set to "1". This ensures a single env var is enough
# to fully disable Redis in an environment without having to touch each strategy flag.

# Controls HTTP endpoint response caching (playlist_recommendation and similar_offer endpoints).
# When enabled, the full pipeline result is stored in Redis and returned directly on cache hits.
ENDPOINT_RESPONSE_CACHE_ENABLED: bool = REDIS_CACHE_ENABLED and bool(
    int(os.environ.get("ENDPOINT_RESPONSE_CACHE_ENABLED", "0" if IS_LOCAL else "1"))
)

ENDPOINT_RESPONSE_CACHE_H3_RESOLUTION: int = int(os.environ.get("ENDPOINT_RESPONSE_CACHE_H3_RESOLUTION", "8"))

# Caches the DB-resolved (offer_id, venue) for "tops" multi-venue items keyed by H3 cell,
# allowing partial cache hits and avoiding the spatial SQL query for already-resolved items.
OFFER_RESOLUTION_CACHE_ENABLED: bool = REDIS_CACHE_ENABLED and bool(
    int(os.environ.get("OFFER_RESOLUTION_CACHE_ENABLED", "0" if IS_LOCAL else "1"))
)

# H3 resolution used to build the offer-resolution cache key. Resolution 8 → cell area ~0.74 km².
OFFER_RESOLUTION_CACHE_H3_RESOLUTION: int = int(os.environ.get("OFFER_RESOLUTION_CACHE_H3_RESOLUTION", "8"))

# --- 11. Playlist Top Artists Configuration ---
# Score variant used to rank each category's top artists in `artist_top_by_category`
# when none is explicitly requested via the `score_name` query param. Exposed as a
# setting (rather than a hardcoded constant) so it can be overridden per Cloud Run
# revision, enabling A/B testing between different score variants.
PLAYLIST_TOP_ARTISTS_DEFAULT_SCORE_NAME: str = os.environ.get(
    "PLAYLIST_TOP_ARTISTS_DEFAULT_SCORE_NAME", "consultations_plus_main_category_bookings_last_30d"
)

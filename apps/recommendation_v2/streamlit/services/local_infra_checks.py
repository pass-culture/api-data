"""
Health checks for the local infrastructure required by the "Parcours QPI (local)" page.

Blocks the workflow early with an actionable message, instead of failing later on an
obscure error:
- Redis is required by pcapi's signin (rate limiting / sessions) — signin fails without it.
- PostgreSQL is required to create the test user (`flask shell`) and by pcapi itself.
- The local recommendation API (`recommendation_v2`) is called by pcapi for the playlist.

URLs are read from pcapi's own env files (see `services/pcapi_env.py`), so the checks
target the same services as the local pcapi, whether they run natively or via Docker.
"""

import redis
import requests
from services.pcapi_database import is_pcapi_database_up
from services.pcapi_env import EXPECTED_LOCAL_RECOMMENDATION_API_URL
from services.pcapi_env import load_pcapi_env


# pcapi's default `REDIS_URL` (`pcapi.settings`).
DEFAULT_PCAPI_REDIS_URL = "redis://localhost:6379"


def get_pcapi_redis_url() -> str:
    return load_pcapi_env().get("REDIS_URL") or DEFAULT_PCAPI_REDIS_URL


def get_recommendation_api_url() -> str:
    return load_pcapi_env().get("RECOMMENDATION_API_URL") or EXPECTED_LOCAL_RECOMMENDATION_API_URL


def is_redis_up(redis_url: str | None = None) -> bool:
    """Whether the local Redis answers a `PING` (short timeouts, never raises)."""
    client = redis.Redis.from_url(redis_url or get_pcapi_redis_url(), socket_connect_timeout=1, socket_timeout=1)
    try:
        return bool(client.ping())
    except redis.exceptions.RedisError:
        return False
    finally:
        client.close()


def is_postgres_up() -> bool:
    """Whether the local pcapi PostgreSQL database accepts connections (never raises)."""
    return is_pcapi_database_up()


def is_recommendation_api_up(recommendation_api_url: str | None = None) -> bool:
    """Whether the recommendation API called by pcapi answers its health check (`GET /`)."""
    try:
        response = requests.get(f"{(recommendation_api_url or get_recommendation_api_url()).rstrip('/')}/", timeout=2)
    except requests.exceptions.RequestException:
        return False
    return response.ok

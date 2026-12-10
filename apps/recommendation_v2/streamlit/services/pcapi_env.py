"""
Read the local `pass-culture-main/api` (pcapi) configuration, the same way pcapi does.

`pcapi.settings` loads `.env.<ENV>` (`ENV` defaults to `development`), then overrides it with
`.env.local.secret`. This module merges the same files (without touching `os.environ`) so the
"Parcours QPI (local)" page can:
- connect to the same PostgreSQL/Redis as the local pcapi (Docker or native install);
- check that pcapi is configured to call the local recommendation API
  (`RECOMMENDATION_BACKEND=...HttpBackend`, `RECOMMENDATION_API_URL`...).

pcapi reads these files at startup only: after editing them, pcapi must be restarted.
"""

from dataclasses import dataclass

from dotenv import dotenv_values
from services.pass_culture_main_location import get_pcapi_dir


PCAPI_ENV_FILE_NAMES = (".env.development", ".env.local.secret")

# Variables pcapi needs to call the local recommendation API, see
# `pcapi.connectors.recommendations.api._get_backend` (only the class name is used).
EXPECTED_RECOMMENDATION_BACKEND_CLASS = "HttpBackend"
EXPECTED_LOCAL_RECOMMENDATION_API_URL = "http://localhost:8801"


@dataclass(frozen=True)
class EnvCheck:
    name: str
    is_ok: bool
    current_value: str | None
    expected_value: str
    is_required: bool = True


def load_pcapi_env() -> dict[str, str]:
    """Merged pcapi env (`.env.development` overridden by `.env.local.secret`), missing files skipped."""
    merged_env: dict[str, str] = {}
    for env_file in (get_pcapi_dir() / file_name for file_name in PCAPI_ENV_FILE_NAMES):
        if env_file.is_file():
            merged_env.update({key: value for key, value in dotenv_values(env_file).items() if value is not None})
    return merged_env


def to_asyncpg_url(database_url: str) -> str:
    """`postgresql://...` (pcapi, psycopg) -> `postgresql+asyncpg://...` (SQLAlchemy async)."""
    for prefix in ("postgresql+psycopg2://", "postgresql+psycopg://", "postgresql://", "postgres://"):
        if database_url.startswith(prefix):
            return "postgresql+asyncpg://" + database_url.removeprefix(prefix)
    return database_url


def check_recommendation_env(pcapi_env: dict[str, str]) -> list[EnvCheck]:
    """Check the variables pcapi needs to call the local recommendation API.

    `RECOMMENDATION_API_AUTHENTICATION_TOKEN` is reported but not required: the local
    recommendation API does not check it.
    """
    backend = pcapi_env.get("RECOMMENDATION_BACKEND")
    api_url = pcapi_env.get("RECOMMENDATION_API_URL")
    email_bypass = pcapi_env.get("ENABLE_EMAIL_CONFIRMATION_BYPASS")
    token = pcapi_env.get("RECOMMENDATION_API_AUTHENTICATION_TOKEN")
    return [
        EnvCheck(
            "RECOMMENDATION_BACKEND",
            is_ok=bool(backend) and backend.rsplit(".", 1)[-1] == EXPECTED_RECOMMENDATION_BACKEND_CLASS,
            current_value=backend,
            expected_value="pcapi.connectors.recommendation.HttpBackend",
        ),
        EnvCheck(
            "RECOMMENDATION_API_URL",
            is_ok=bool(api_url),
            current_value=api_url,
            expected_value=EXPECTED_LOCAL_RECOMMENDATION_API_URL,
        ),
        EnvCheck(
            "ENABLE_EMAIL_CONFIRMATION_BYPASS",
            is_ok=email_bypass == "1",
            current_value=email_bypass,
            expected_value="1",
        ),
        EnvCheck(
            "RECOMMENDATION_API_AUTHENTICATION_TOKEN",
            is_ok=bool(token),
            current_value="***" if token else None,
            expected_value="<n'importe quelle valeur> (optionnel en local)",
            is_required=False,
        ),
    ]

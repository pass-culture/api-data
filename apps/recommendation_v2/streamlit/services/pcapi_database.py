"""
Direct (read-only) access to the local `pass-culture-main` Postgres database.

Used by the "Parcours QPI (local)" Streamlit page to inspect data that pcapi's
native API never exposes over HTTP: a user's raw cultural survey (QPI) answers
are only read internally by the `/recommendation/playlist` route to build the
request sent to the recommendation API — they're never included in the JSON
response (see `pcapi.routes.native.v1.recommendation.playlist` and
`pcapi.core.cultural_survey.models.UserCulturalSurvey`).

This module never writes to the database: it only runs read-only `SELECT`s
against the same Postgres as the local pcapi (`DATABASE_URL` from its env files, see
`services/pcapi_env.py`), whether it runs natively or via `docker compose`.
"""

import asyncio

from services.pcapi_env import load_pcapi_env
from services.pcapi_env import to_asyncpg_url
from sqlalchemy import pool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


# Fallback when pcapi's env files don't define `DATABASE_URL`: the `postgres` container of
# `docker-compose-backend.yml` (port mapped to `localhost:5434`).
FALLBACK_PCAPI_DATABASE_URL = "postgresql+asyncpg://pass_culture:passq@localhost:5434/pass_culture"


def get_pcapi_database_url() -> str:
    """`DATABASE_URL` of the local pcapi (`.env.development` + `.env.local.secret`), as an asyncpg URL."""
    database_url = load_pcapi_env().get("DATABASE_URL")
    return to_asyncpg_url(database_url) if database_url else FALLBACK_PCAPI_DATABASE_URL


def _run_async(coroutine_factory):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coroutine_factory())
    finally:
        loop.close()


def is_pcapi_database_up(database_url: str | None = None) -> bool:
    """Whether the local pcapi Postgres accepts connections (`SELECT 1`, 2s timeout, never raises)."""

    async def _ping_async() -> None:
        temp_engine = create_async_engine(
            database_url or get_pcapi_database_url(), poolclass=pool.NullPool, connect_args={"timeout": 2}
        )
        try:
            async with temp_engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        finally:
            await temp_engine.dispose()

    try:
        _run_async(_ping_async)
    except Exception:
        return False
    return True


def get_user_qpi_answers(email: str, database_url: str | None = None) -> list[dict] | None:
    """Fetch the raw `user_cultural_survey.answers` JSONB column for a user, by email.

    Returns:
        The list of `{"questionId": ..., "answerIds": [...]}` dicts the user submitted,
        `[]` if the user exists but hasn't filled the cultural survey yet, or `None` if
        no user matches `email`.
    """

    async def _fetch_answers_async() -> list[dict] | None:
        temp_engine = create_async_engine(database_url or get_pcapi_database_url(), poolclass=pool.NullPool)
        try:
            async with temp_engine.connect() as connection:
                result = await connection.execute(
                    text(
                        """
                        SELECT user_cultural_survey.answers
                        FROM "user"
                        LEFT JOIN user_cultural_survey ON user_cultural_survey."userId" = "user".id
                        WHERE "user".email = :email
                        """
                    ),
                    {"email": email},
                )
                row = result.first()
        finally:
            await temp_engine.dispose()

        if row is None:
            return None
        return row[0] if row[0] is not None else []

    return _run_async(_fetch_answers_async)

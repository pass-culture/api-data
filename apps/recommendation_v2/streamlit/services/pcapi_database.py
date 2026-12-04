"""
Direct (read-only) access to the local `pass-culture-main` Postgres database.

Used by the "Backend Local Tests" Streamlit page to inspect data that pcapi's
native API never exposes over HTTP: a user's raw cultural survey (QPI) answers
are only read internally by the `/recommendation/playlist` route to build the
request sent to the recommendation API — they're never included in the JSON
response (see `pcapi.routes.native.v1.recommendation.playlist` and
`pcapi.core.cultural_survey.models.UserCulturalSurvey`).

This module never writes to the database: it only runs read-only `SELECT`s
against the local Postgres instance started via
`docker compose -f docker-compose-backend.yml up --detach postgres`.
"""

import asyncio

from sqlalchemy import pool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


# Matches `pass-culture-main/api/.env.local.secret` (`DATABASE_URL`), with the
# `postgres` container's port mapped to `localhost:5434` in `docker-compose-backend.yml`.
DEFAULT_PCAPI_DATABASE_URL = "postgresql+asyncpg://pass_culture:passq@localhost:5434/pass_culture"


def get_user_qpi_answers(email: str, database_url: str = DEFAULT_PCAPI_DATABASE_URL) -> list[dict] | None:
    """Fetch the raw `user_cultural_survey.answers` JSONB column for a user, by email.

    Returns:
        The list of `{"questionId": ..., "answerIds": [...]}` dicts the user submitted,
        `[]` if the user exists but hasn't filled the cultural survey yet, or `None` if
        no user matches `email`.
    """

    async def _fetch_answers_async() -> list[dict] | None:
        temp_engine = create_async_engine(database_url, poolclass=pool.NullPool)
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

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(_fetch_answers_async())
    finally:
        loop.close()

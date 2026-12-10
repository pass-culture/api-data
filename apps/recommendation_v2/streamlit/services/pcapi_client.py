"""
HTTP client for communicating with the `pass-culture-main` backend (`pcapi`, Flask).

Used by the "Parcours QPI (local)" page to drive the QPI -> playlist recommendation
flow against a local `pcapi` instance (see `docs/qpi_gtl_labels_test_protocol.md`):
signin, cultural survey questions/answers, then the playlist recommendation route.

Only the routes needed by this flow are exposed (no generic route caller), so that the
page can't be used to send arbitrary requests.

Unlike `backend_api_client.py` (which talks to the `recommendation_v2` FastAPI
service), this module targets the Flask `pcapi` backend directly.
"""

import requests


REQUEST_TIMEOUT_SECONDS = 30
QPI_PLAYLIST_PATH = "/native/v1/recommendation/playlist"
QPI_PLAYLIST_BODY = {"isQpi": True}


def build_pcapi_url(pcapi_base_url: str, path: str) -> str:
    return f"{pcapi_base_url.rstrip('/')}{path}"


def _auth_headers(access_token: str) -> dict:
    return {"Authorization": f"Bearer {access_token}"}


def is_pcapi_up(pcapi_base_url: str) -> bool:
    """Quick health check against `GET /health/api` (no auth required)."""
    try:
        response = requests.get(build_pcapi_url(pcapi_base_url, "/health/api"), timeout=2)
    except requests.exceptions.RequestException:
        return False
    return response.ok


def signin(pcapi_base_url: str, identifier: str, password: str) -> dict:
    """POST /native/v1/signin and return the raw JSON response.

    Returns:
        The raw JSON response (contains `accessToken`, `refreshToken`, `accountState`...).

    Raises:
        requests.exceptions.RequestException: If the request fails (network error, 4xx/5xx).
    """
    response = requests.post(
        build_pcapi_url(pcapi_base_url, "/native/v1/signin"),
        json={"identifier": identifier, "password": password},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()


def get_cultural_survey_questions(pcapi_base_url: str, access_token: str) -> list[dict]:
    """GET /native/v1/cultural_survey/questions and return the list of questions.

    Each question is `{"id", "title", "answers": [{"id", "title", "subtitle", "sub_question"}]}`.

    Raises:
        requests.exceptions.RequestException: If the request fails (network error, 4xx/5xx).
    """
    response = requests.get(
        build_pcapi_url(pcapi_base_url, "/native/v1/cultural_survey/questions"),
        headers=_auth_headers(access_token),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()["questions"]


def post_cultural_survey_answers(pcapi_base_url: str, access_token: str, answers_payload: dict) -> requests.Response:
    """POST /native/v1/cultural_survey/answers (expects a 204 on success).

    Args:
        answers_payload: `{"answers": [{"questionId": ..., "answerIds": [...]}]}`.

    Raises:
        requests.exceptions.RequestException: If the request fails (network error, 4xx/5xx).
    """
    response = requests.post(
        build_pcapi_url(pcapi_base_url, "/native/v1/cultural_survey/answers"),
        json=answers_payload,
        headers=_auth_headers(access_token),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response


def get_qpi_playlist(
    pcapi_base_url: str,
    access_token: str,
    latitude: float | None = None,
    longitude: float | None = None,
) -> requests.Response:
    """POST /native/v1/recommendation/playlist with `{"isQpi": true}`.

    Returns the raw `requests.Response` (status, timing and body are displayed by the caller).
    """
    query_params = (
        {"latitude": latitude, "longitude": longitude} if latitude is not None and longitude is not None else None
    )
    return requests.post(
        build_pcapi_url(pcapi_base_url, QPI_PLAYLIST_PATH),
        params=query_params,
        json=QPI_PLAYLIST_BODY,
        headers=_auth_headers(access_token),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )

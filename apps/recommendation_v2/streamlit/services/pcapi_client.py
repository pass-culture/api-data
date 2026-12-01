"""
HTTP client for communicating with the `pass-culture-main` backend (`pcapi`, Flask).

Used by the "Backend Local Tests" page to authenticate against a local `pcapi`
instance and call arbitrary native routes (e.g. the QPI -> GTL labels playlist
recommendation test protocol, see `docs/qpi_gtl_labels_test_protocol.md`).

Unlike `backend_api_client.py` (which talks to the `recommendation_v2` FastAPI
service), this module targets the Flask `pcapi` backend directly.
"""

import requests


def signin(pcapi_base_url: str, identifier: str, password: str) -> dict:
    """POST /native/v1/signin and return the raw JSON response.

    Args:
        pcapi_base_url: Base URL of the local `pcapi` instance (e.g. http://localhost:5001).
        identifier: User email.
        password: User password.

    Returns:
        The raw JSON response (contains `accessToken`, `refreshToken`, `accountState`...).

    Raises:
        requests.exceptions.RequestException: If the request fails (network error, 4xx/5xx).
    """
    response = requests.post(
        f"{pcapi_base_url.rstrip('/')}/native/v1/signin",
        json={"identifier": identifier, "password": password},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def call_route(
    pcapi_base_url: str,
    method: str,
    path: str,
    access_token: str | None = None,
    query_params: dict | None = None,
    json_body: dict | None = None,
) -> requests.Response:
    """Call an arbitrary `pcapi` route and return the raw `requests.Response`.

    Args:
        pcapi_base_url: Base URL of the local `pcapi` instance.
        method: HTTP method (GET, POST, PUT, PATCH, DELETE).
        path: Route path, with or without a leading slash (e.g. "native/v1/recommendation/playlist").
        access_token: Optional bearer token added as an `Authorization` header.
        query_params: Optional URL query parameters.
        json_body: Optional JSON request body (ignored for GET/DELETE).

    Returns:
        The raw `requests.Response` (status code, headers and body are inspected by the caller).
    """
    normalized_path = path if path.startswith("/") else f"/{path}"
    url = f"{pcapi_base_url.rstrip('/')}{normalized_path}"
    headers = {"Authorization": f"Bearer {access_token}"} if access_token else {}
    method_upper = method.upper()

    return requests.request(
        method=method_upper,
        url=url,
        params=query_params or None,
        json=json_body if method_upper in ("POST", "PUT", "PATCH") else None,
        headers=headers,
        timeout=30,
    )

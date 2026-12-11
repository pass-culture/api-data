import pytest
from fastapi import status
from httpx import AsyncClient

from connectors.redis_api import RedisAPI

from tests.factories.schemas import RecommendableItemFactory


# Non-geolocated items are dropped for geolocated users: pin a single-venue item at the request
# coordinates so the pipeline deterministically returns a non-empty, cacheable result.
_PARIS_SINGLE_VENUE_ITEM = RecommendableItemFactory.build(
    is_geolocated=True,
    total_offers=1,
    example_venue_latitude=48.8566,
    example_venue_longitude=2.3522,
)


@pytest.mark.asyncio
async def test_nearby_coordinates_in_same_h3_cell_share_cache_key(
    client: AsyncClient, redis_service, mocker, mock_vertex_retrieval
):
    """Two coordinates inside the same H3 cell normalize to the same location_h3,
    so a user moving a few metres reuses the existing playlist cache entry.

    A real Redis container (via redis_service) backs the cache, so the second request is a
    genuine cache hit (from_cache=True). A spy on RedisAPI.fetch_cached_response captures the
    request_signature_data of each call without replacing the real implementation.
    """
    mock_vertex_retrieval[0].return_value = [_PARIS_SINGLE_VENUE_ITEM]
    fetch_spy = mocker.spy(RedisAPI, "fetch_cached_response")

    first_response = await client.post(
        "/playlist_recommendation/user-nearby?latitude=48.8566&longitude=2.3522", json={}
    )
    second_response = await client.post(
        "/playlist_recommendation/user-nearby?latitude=48.8568&longitude=2.3524", json={}
    )

    # Cache-key logic (H3): the two calls share the same normalized location.
    assert fetch_spy.call_count == 2
    first_sig = fetch_spy.call_args_list[0].kwargs["request_signature_data"]
    second_sig = fetch_spy.call_args_list[1].kwargs["request_signature_data"]
    assert first_sig["location_h3"] is not None
    assert first_sig["location_h3"] == second_sig["location_h3"]

    # Real cache behavior: first call misses, second call hits.
    assert first_response.status_code == status.HTTP_200_OK
    assert first_response.json()["from_cache"] is False
    assert second_response.status_code == status.HTTP_200_OK
    assert second_response.json()["from_cache"] is True


@pytest.mark.asyncio
async def test_distant_coordinates_produce_different_cache_keys(client: AsyncClient, redis_service, mocker):
    """Two coordinates in different H3 cells produce different location_h3 values,
    so a user moving a large distance generates a new playlist cache entry.

    Backed by a real Redis container, both requests miss the cache (from_cache=False)
    because their signatures — and therefore their cache keys — differ.
    """
    fetch_spy = mocker.spy(RedisAPI, "fetch_cached_response")

    first_response = await client.post(
        "/playlist_recommendation/user-distant?latitude=48.8566&longitude=2.3522", json={}
    )
    second_response = await client.post(
        "/playlist_recommendation/user-distant?latitude=48.8048&longitude=2.1203", json={}
    )

    # Cache-key logic (H3): the two calls normalize to different locations.
    assert fetch_spy.call_count == 2
    first_sig = fetch_spy.call_args_list[0].kwargs["request_signature_data"]
    second_sig = fetch_spy.call_args_list[1].kwargs["request_signature_data"]
    assert first_sig["location_h3"] is not None
    assert first_sig["location_h3"] != second_sig["location_h3"]

    # Real cache behavior: different keys mean neither call is served from cache.
    assert first_response.status_code == status.HTTP_200_OK
    assert first_response.json()["from_cache"] is False
    assert second_response.status_code == status.HTTP_200_OK
    assert second_response.json()["from_cache"] is False


@pytest.mark.asyncio
async def test_category_order_in_body_does_not_affect_cache_key(
    client: AsyncClient, redis_service, mocker, mock_vertex_retrieval
):
    """categories sent in the POST body in a different order must resolve to the same cache entry.

    playlist_recommendation embeds params.model_dump() (including categories as an unsorted list)
    directly in the request_signature_data. generate_cache_key._deep_normalize now sorts list
    elements recursively, so the second request — with categories reversed — is a genuine cache
    hit (from_cache=True) backed by a real Redis container.
    """
    mock_vertex_retrieval[0].return_value = [_PARIS_SINGLE_VENUE_ITEM]
    fetch_spy = mocker.spy(RedisAPI, "fetch_cached_response")

    first_response = await client.post(
        "/playlist_recommendation/user-categories?latitude=48.8566&longitude=2.3522",
        json={"categories": ["CINEMA", "LIVRE"]},
    )
    second_response = await client.post(
        "/playlist_recommendation/user-categories?latitude=48.8566&longitude=2.3522",
        json={"categories": ["LIVRE", "CINEMA"]},
    )

    # Both signatures must carry the same params dict after deep-normalization.
    assert fetch_spy.call_count == 2

    # Real cache behavior: first call misses, reordered second call hits.
    assert first_response.status_code == status.HTTP_200_OK
    assert first_response.json()["from_cache"] is False
    assert second_response.status_code == status.HTTP_200_OK
    assert second_response.json()["from_cache"] is True

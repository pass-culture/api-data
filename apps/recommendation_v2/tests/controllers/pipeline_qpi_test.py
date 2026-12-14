import pytest
from fastapi import FastAPI
from httpx import ASGITransport
from httpx import AsyncClient
from pydantic import ValidationError

from api.playlist_recommendation import get_playlist
from api.playlist_recommendation import router
from config import settings
from connectors.redis_api import RedisAPI
from controllers.pipeline_playlist_recommendation import generate_playlist_recommendations
from core.retrieval import build_all_playlist_recommendation_retrieval_payloads
from core.retrieval import fetch_qpi_retrieval_candidate_items
from core.user_context import UserContext
from schemas.location import LocationParams
from schemas.playlist_recommendation import PlaylistRequestParams
from schemas.playlist_recommendation import RecommendationMetadata
from schemas.playlist_recommendation import RecommendationResponse
from services.db import get_database_session

from tests.factories.schemas import EnrichedRecommendableOfferFactory
from tests.factories.schemas import RecommendableItemFactory
from tests.factories.schemas import VertexPredictionResultFactory


def _items(*item_ids):
    return [RecommendableItemFactory.build(item_id=item_id) for item_id in item_ids]


@pytest.mark.asyncio
async def test_qpi_retrieval_sends_one_payload_per_answer_and_tags_items(mocker):
    user = UserContext(user_id="123", is_authenticated=True)
    params = PlaylistRequestParams(is_qpi=True)
    items_by_label = {"Manga / Manhwa / Man Hua": _items("manga", "shared"), "Science-fiction": _items("shared", "sf")}
    fetch = mocker.patch(
        "core.retrieval.fetch_retrieval_predictions_from_vertex",
        new_callable=mocker.AsyncMock,
        side_effect=lambda payload: VertexPredictionResultFactory.build(
            predictions=items_by_label[payload["params"]["$and"][-1]["gtl_l2"]["$in"][0]]
        ),
    )

    items, qpi_answer_by_item_id = await fetch_qpi_retrieval_candidate_items(
        user, "call-id", params, {"MANGAS": ["Manga / Manhwa / Man Hua"], "SF": ["Science-fiction"]}
    )

    payloads = [call.args[0] for call in fetch.call_args_list]
    assert [payload["params"]["$and"][-1] for payload in payloads] == [
        {"gtl_l2": {"$in": ["Manga / Manhwa / Man Hua"]}},
        {"gtl_l2": {"$in": ["Science-fiction"]}},
    ]
    assert all(payload["model_type"] == "tops" for payload in payloads)
    assert all(payload["vector_column_name"] == "booking_release_trend_desc" for payload in payloads)
    assert [item.item_id for item in items] == ["manga", "shared", "sf"]
    assert qpi_answer_by_item_id == {"manga": "MANGAS", "shared": "MANGAS", "sf": "SF"}


def test_classic_retrieval_does_not_apply_qpi_labels():
    params = PlaylistRequestParams(is_qpi=True, qpi_answers={"METAL": ["Hard Rock / Heavy Metal"]})
    user = UserContext(user_id="123")

    payload = build_all_playlist_recommendation_retrieval_payloads(user, "call-id", params)[0]

    assert all("gtl_l2" not in condition for condition in payload["params"]["$and"])


@pytest.mark.parametrize("is_cold_start", [True, False])
def test_classic_retrieval_filters_on_gtl_l2_labels(is_cold_start):
    params = PlaylistRequestParams.model_validate({"gtlL2Labels": ["Electro", "Techno"]})
    user = UserContext(user_id="123", user_is_embedded=not is_cold_start, bookings_count=2)

    payloads = build_all_playlist_recommendation_retrieval_payloads(user, "call-id", params)

    assert all({"gtl_l2": {"$in": ["Electro", "Techno"]}} in payload["params"]["$and"] for payload in payloads)


@pytest.mark.asyncio
async def test_qpi_retrieval_replaces_client_gtl_l2_labels_by_answer_labels(mocker):
    fetch = mocker.patch(
        "core.retrieval.fetch_retrieval_predictions_from_vertex",
        new_callable=mocker.AsyncMock,
        return_value=VertexPredictionResultFactory.build(predictions=[]),
    )
    params = PlaylistRequestParams(is_qpi=True, gtl_l2_labels=["Jazz"])

    await fetch_qpi_retrieval_candidate_items(UserContext(user_id="123"), "call-id", params, {"METAL": ["Metal"]})

    gtl_filters = [condition for condition in fetch.call_args.args[0]["params"]["$and"] if "gtl_l2" in condition]
    assert gtl_filters == [{"gtl_l2": {"$in": ["Metal"]}}]
    assert params.gtl_l2_labels == ["Jazz"]


@pytest.mark.parametrize(
    "qpi_answers",
    [["Electro"], [{"question_id": "MUSIQUES", "answer_ids": ["ELECTRO"]}]],
)
def test_qpi_rejects_non_grouped_answers(qpi_answers):
    with pytest.raises(ValidationError):
        PlaylistRequestParams.model_validate({"isQpi": True, "qpiAnswers": qpi_answers})


def _mock_database_user(mocker):
    db = mocker.AsyncMock()
    db.get.return_value = mocker.Mock(
        user_subscription_latitude=None,
        user_subscription_longitude=None,
        user_theoretical_remaining_credit=100,
        user_birth_date=None,
        booking_cnt=0,
        consult_offer=0,
        has_added_offer_to_favorites=0,
        user_is_embedded=False,
    )
    return db


@pytest.mark.asyncio
async def test_qpi_pipeline_alternates_blocks_of_offers_per_answer(mocker, mock_vertex_retrieval, mock_vertex_ranking):
    db = _mock_database_user(mocker)
    mangas = [f"manga{i}" for i in range(25)]
    sf = [f"sf{i}" for i in range(5)]
    qpi_answers = {"MANGAS": ["Manga / Manhwa / Man Hua"], "SF": ["Science-fiction"], "AUCUN": []}
    fetch_qpi = mocker.patch(
        "controllers.pipeline_playlist_recommendation.fetch_qpi_retrieval_candidate_items",
        new_callable=mocker.AsyncMock,
        return_value=(_items(*mangas, *sf), {**dict.fromkeys(mangas, "MANGAS"), **dict.fromkeys(sf, "SF")}),
    )
    mocker.patch(
        "controllers.pipeline_playlist_recommendation.filter_out_already_booked_items",
        new_callable=mocker.AsyncMock,
        side_effect=lambda candidate_items, **_: candidate_items,
    )
    mocker.patch(
        "controllers.pipeline_playlist_recommendation.resolve_closest_venues_from_items",
        new_callable=mocker.AsyncMock,
        side_effect=lambda candidate_items, **_: [
            EnrichedRecommendableOfferFactory.build(offer_id=item.item_id, item_id=item.item_id)
            for item in candidate_items
        ],
    )
    tracking = mocker.patch("controllers.pipeline_playlist_recommendation.log_past_offer_context_to_sink")

    response = await generate_playlist_recommendations(
        db, "123", None, None, PlaylistRequestParams(is_qpi=True, qpi_answers=qpi_answers)
    )

    assert fetch_qpi.call_args.kwargs["qpi_answers"] == {
        "MANGAS": ["Manga / Manhwa / Man Hua"],
        "SF": ["Science-fiction"],
    }
    mock_vertex_retrieval[0].assert_not_awaited()
    mock_vertex_ranking[0].assert_not_awaited()
    assert response.playlist_recommended_offers == [*mangas[0:3], *sf[0:3], *mangas[3:6], *sf[3:5], *mangas[6:15]]
    final_playlist = tracking.call_args.kwargs["final_playlist"]
    assert {offer.qpi_answer for offer in final_playlist} == {"MANGAS", "SF"}
    assert response.params.reco_origin == "qpi"
    assert tracking.call_args.kwargs["reco_origin"] == "qpi"
    assert tracking.call_args.kwargs["user_context"].is_qpi is True


@pytest.mark.asyncio
@pytest.mark.parametrize("qpi_answers", [None, {}, {"AUCUN": []}])
async def test_qpi_without_labels_falls_back_to_classic_flow(
    qpi_answers, mocker, mock_vertex_retrieval, mock_vertex_ranking
):
    db = _mock_database_user(mocker)
    mock_vertex_retrieval[0].return_value = []
    fetch_qpi = mocker.patch(
        "controllers.pipeline_playlist_recommendation.fetch_qpi_retrieval_candidate_items",
        new_callable=mocker.AsyncMock,
    )
    mocker.patch(
        "controllers.pipeline_playlist_recommendation.filter_out_already_booked_items",
        new_callable=mocker.AsyncMock,
        return_value=[],
    )
    mocker.patch(
        "controllers.pipeline_playlist_recommendation.resolve_closest_venues_from_items",
        new_callable=mocker.AsyncMock,
        return_value=[],
    )
    tracking = mocker.patch("controllers.pipeline_playlist_recommendation.log_past_offer_context_to_sink")

    response = await generate_playlist_recommendations(
        db, "123", None, None, PlaylistRequestParams(is_qpi=True, qpi_answers=qpi_answers)
    )

    fetch_qpi.assert_not_awaited()
    mock_vertex_retrieval[0].assert_awaited_once()
    mock_vertex_ranking[0].assert_awaited_once()
    assert response.params.reco_origin == "cold_start"
    assert tracking.call_args.kwargs["user_context"].is_qpi is False


@pytest.mark.asyncio
async def test_qpi_labels_are_included_in_cache_signature(mocker):
    mocker.patch.object(settings, "ENDPOINT_RESPONSE_CACHE_ENABLED", new=True)
    fetch = mocker.patch("api.playlist_recommendation.redis_api.fetch_cached_response", new_callable=mocker.AsyncMock)
    mocker.patch("api.playlist_recommendation.redis_api.store_endpoint_response", new_callable=mocker.AsyncMock)
    mocker.patch(
        "api.playlist_recommendation.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
        return_value=RecommendationResponse(
            playlist_recommended_offers=["1"],
            params=RecommendationMetadata(reco_origin="qpi", model_origin="test", call_id="call-id"),
        ),
    )
    location = LocationParams()
    for qpi_answers in (
        {"ELECTRO": ["Electro"], "MANGAS": ["Manga"]},
        {"MANGAS": ["Manga"], "ELECTRO": ["Electro"]},
        {"JAZZ": ["Jazz"]},
    ):
        params = PlaylistRequestParams(is_qpi=True, qpi_answers=qpi_answers)
        await get_playlist(params, mocker.AsyncMock(), location, "123")

    signatures = [call.kwargs["request_signature_data"] for call in fetch.call_args_list]
    keys = [RedisAPI.generate_cache_key("playlist_recommendation", signature) for signature in signatures]
    assert keys[0] == keys[1]
    assert keys[0] != keys[2]
    assert signatures[0]["params"]["qpi_answers"] == {"ELECTRO": ["Electro"], "MANGAS": ["Manga"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer_key", ["qpi_answers", "qpiAnswers"])
async def test_http_qpi_request_forwards_backend_labels(answer_key, mocker):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_database_session] = lambda: mocker.AsyncMock()
    mocker.patch.object(settings, "ENDPOINT_RESPONSE_CACHE_ENABLED", new=False)
    pipeline = mocker.patch(
        "api.playlist_recommendation.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
        return_value=RecommendationResponse(
            playlist_recommended_offers=["1"],
            params=RecommendationMetadata(reco_origin="qpi", model_origin="test", call_id="call-id"),
        ),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/playlist_recommendation/123",
            json={"is_qpi": True, answer_key: {"MANGAS": ["Manga / Manhwa / Man Hua"], "ELECTRO": ["Electro"]}},
        )

    assert response.status_code == 200
    assert response.json()["params"]["reco_origin"] == "qpi"
    assert pipeline.call_args.kwargs["params"].qpi_answers == {
        "MANGAS": ["Manga / Manhwa / Man Hua"],
        "ELECTRO": ["Electro"],
    }

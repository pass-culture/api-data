import asyncio
import json
from unittest.mock import AsyncMock
from unittest.mock import Mock

import pytest
from fastapi import BackgroundTasks
from fastapi import FastAPI
from fastapi import HTTPException
from google.cloud.aiplatform_v1.types import PredictResponse
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Value
from httpx import ASGITransport
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from api.slot_allocation import router
from config import settings
from connectors.vertex_api import VertexAPI
from connectors.vertex_api import VertexPredictionResult
from controllers.pipeline_slot_allocation import generate_slot_allocations
from controllers.pipeline_slot_allocation import get_slot_policy_client
from controllers.pipeline_slot_allocation import select_slot_arm
from core.tracking import log_slot_allocations_to_sink
from models.user import EnrichedUser
from schemas.slot_allocation import SlotAllocationRequest
from schemas.slot_allocation import SlotPolicyPrediction
from schemas.tracking_payload import SlotTrackingLogPayload
from services.db import get_database_session

from tests.factories.schemas import EnrichedRecommendableOfferFactory
from tests.factories.schemas import RecommendableItemFactory


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def dependencies(mocker):
    record = EnrichedUser(
        user_id="user-1",
        booking_cnt=3,
        consult_offer=4,
        has_added_offer_to_favorites=1,
        user_is_embedded=True,
        user_theoretical_remaining_credit=75,
        user_birth_date=None,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = record

    def choose(request):
        arms = request.context_snapshot.eligible_arms
        return SlotPolicyPrediction(
            arm_id=arms[0],
            probabilities=dict.fromkeys(arms, 1 / len(arms)),
            model_version=request.model_version,
        )

    policy = Mock()
    policy.fetch_slot_allocation = AsyncMock(side_effect=choose)
    retrieval = mocker.patch(
        "controllers.pipeline_slot_allocation.fetch_retrieval_predictions_from_vertex",
        new_callable=AsyncMock,
        return_value=VertexPredictionResult(status="success", predictions=[RecommendableItemFactory.build()]),
    )
    booked_filter = mocker.patch(
        "controllers.pipeline_slot_allocation.filter_out_already_booked_items", new_callable=AsyncMock
    )
    resolver = mocker.patch(
        "controllers.pipeline_slot_allocation.resolve_closest_venues_from_items", new_callable=AsyncMock
    )
    resolver.return_value = [
        EnrichedRecommendableOfferFactory.build(item_id="item-a", offer_id="offer-a"),
        EnrichedRecommendableOfferFactory.build(item_id="item-b", offer_id="offer-b"),
    ]
    return db, policy, retrieval, booked_filter, resolver


async def run_pipeline(dependencies, **kwargs):
    db, policy, *_ = dependencies
    return await generate_slot_allocations(
        db, "user-1", SlotAllocationRequest(model_version="linucb-v1", **kwargs), policy, None, None
    )


async def test_source_first_decisions_use_postgres_context_and_remove_exhausted_duplicates(dependencies, mocker):
    db, policy, retrieval, booked_filter, resolver = dependencies
    first, second = resolver.return_value
    third = EnrichedRecommendableOfferFactory.build(item_id="item-c", offer_id="offer-c")
    resolver.side_effect = [[first, second], [second, third]]
    trace = Mock()
    trace.attach_mock(policy.fetch_slot_allocation, "policy")
    trace.attach_mock(retrieval, "retrieve")
    call_id, user, offers, decisions = await run_pipeline(dependencies, size=4)

    db.get.assert_awaited_once_with(EnrichedUser, "user-1")
    assert user.bookings_count == 3
    assert [offer.item_id for offer in offers] == ["item-a", "item-b", "item-c"]
    assert [decision.rank_position for decision in decisions] == [1, 2, 3]
    assert [decision.propensity for decision in decisions] == [0.5, 0.5, 1.0]
    assert [decision.arm_id for decision in decisions] == ["user_based", "user_based", "trending"]
    for decision in decisions:
        assert decision.selection_probabilities is not None
        assert set(decision.selection_probabilities) == set(decision.eligible_arms)
    assert trace.mock_calls[0][0] == "policy"
    assert trace.mock_calls[1][0] == "retrieve"
    assert booked_filter.await_count == 2
    assert len(policy.fetch_slot_allocation.await_args_list) == 3
    for decision, invocation in zip(decisions, policy.fetch_slot_allocation.await_args_list, strict=True):
        request = invocation.args[0]
        assert request.call_id == call_id
        assert decision.context_snapshot == request.context_snapshot
        assert decision.model_version == "linucb-v1"
        assert decision.timestamp.utcoffset().total_seconds() == 0
    snapshot = decisions[2].context_snapshot
    assert snapshot.displayed_item_ids == ["item-a", "item-b"]
    assert snapshot.eligible_arms == ["trending"]
    assert snapshot.device is snapshot.country is snapshot.two_tower_embedding is None
    assert snapshot.semantic_embedding_last_5 is snapshot.diversity_state is None
    assert snapshot.remaining_credit == 75


@pytest.mark.parametrize("source_failure", ["empty", "timeout"])
async def test_unavailable_source_is_excluded_before_retrying_same_slot(dependencies, source_failure):
    _, policy, retrieval, _, resolver = dependencies
    if source_failure == "empty":
        resolver.side_effect = [[], resolver.return_value]
    else:
        retrieval.side_effect = [TimeoutError(), retrieval.return_value]
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert len(decisions) == 1
    assert decisions[0].arm_id is None
    assert decisions[0].propensity is None
    assert decisions[0].decision_type == "fallback"
    assert decisions[0].fallback_source == "rrf"
    assert policy.fetch_slot_allocation.await_count == 1


async def test_cold_start_only_exposes_tops_and_never_uses_missing_embeddings(dependencies):
    db, policy, *_ = dependencies
    db.get.return_value.user_is_embedded = False
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert decisions[0].eligible_arms == ["trending"]
    assert policy.fetch_slot_allocation.await_args.args[0].context_snapshot.two_tower_embedding is None


async def test_warm_user_exposes_available_three_retrieval_arms(dependencies):
    db, _policy, *_ = dependencies
    db.get.return_value.two_tower_embedding = [0.1, 0.2]
    db.get.return_value.semantic_embedding_last_5 = [0.3, 0.4]
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert set(decisions[0].eligible_arms) == {
        "two_tower_user_item",
        "gemma_vector_search",
        "graph_embedding",
        "trending",
    }


@pytest.mark.parametrize("mode", ["uniform", "default"])
async def test_policy_timeout_falls_back_to_rrf(dependencies, mocker, mode):
    _, policy, *_ = dependencies
    mocker.patch.object(settings, "SLOT_ALLOCATION_POLICY_TIMEOUT", 0.001)
    mocker.patch.object(settings, "SLOT_ALLOCATION_FALLBACK", mode)
    mocker.patch.object(settings, "SLOT_ALLOCATION_DEFAULT_ARM", "trending")

    async def stalled(request):
        await asyncio.sleep(10)

    policy.fetch_slot_allocation.side_effect = stalled
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert decisions[0].propensity is None
    assert decisions[0].arm_id is None
    assert decisions[0].decision_type == "fallback"
    assert decisions[0].fallback_source == "rrf"
    assert decisions[0].model_version == f"fallback:{mode}"


async def test_ineligible_default_degrades_to_uniform(dependencies, mocker):
    db, policy, *_ = dependencies
    db.get.return_value.user_is_embedded = False
    mocker.patch.object(settings, "SLOT_ALLOCATION_FALLBACK", "default")
    mocker.patch.object(settings, "SLOT_ALLOCATION_DEFAULT_ARM", "user_based")
    policy.fetch_slot_allocation.side_effect = TimeoutError()
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert decisions[0].arm_id is None
    assert decisions[0].propensity is None
    assert decisions[0].fallback_source == "rrf"
    assert decisions[0].decision_type == "fallback"


@pytest.mark.parametrize(
    "changes",
    [
        {"probabilities": {"user_based": 1.0}},
        {"probabilities": {"user_based": 0.2, "trending": 0.2}},
        {"probabilities": {"user_based": 0.0, "trending": 1.0}},
        {"model_version": "wrong-policy"},
    ],
)
async def test_invalid_policy_output_is_logged_and_falls_back(dependencies, mocker, changes):
    _, policy, *_ = dependencies
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    request = policy.fetch_slot_allocation.await_args.args[0]
    prediction = SlotPolicyPrediction(
        arm_id="user_based",
        probabilities={"user_based": 0.5, "trending": 0.5},
        model_version="linucb-v1",
    ).model_copy(update=changes)
    policy.fetch_slot_allocation.side_effect = None
    policy.fetch_slot_allocation.return_value = prediction
    warning = mocker.patch("controllers.pipeline_slot_allocation.logger.warning")
    result = await select_slot_arm(policy, request)
    assert result.model_version == "fallback:uniform"
    assert result.probabilities == {"user_based": 0.5, "trending": 0.5}
    warning.assert_called_once()
    assert decisions


async def test_postgres_timeout_is_explicit_and_never_calls_vertex(dependencies, mocker):
    db, policy, *_ = dependencies
    mocker.patch.object(settings, "SLOT_ALLOCATION_DATABASE_TIMEOUT", 0.001)

    async def stalled(*args):
        await asyncio.sleep(10)

    db.get.side_effect = stalled
    with pytest.raises(HTTPException) as error:
        await run_pipeline(dependencies, size=1)
    assert error.value.status_code == 503
    policy.fetch_slot_allocation.assert_not_awaited()


async def test_vertex_adapter_sends_exact_snapshot_and_routes_model_version(dependencies):
    _, policy, *_ = dependencies
    await run_pipeline(dependencies, size=1)
    request = policy.fetch_slot_allocation.await_args.args[0]
    api = VertexAPI("slot-endpoint")
    response = PredictResponse()
    response.predictions.append(
        json_format.ParseDict(
            {
                "arm_id": "user_based",
                "probabilities": {"user_based": 0.75, "booking_trend_desc": 0.25},
                "model_version": "linucb-v1",
            },
            Value(),
        )
    )
    api.vertex_infrastructure_service.execute_grpc_prediction = AsyncMock(return_value=response)
    prediction = await api.fetch_slot_allocation(request)
    assert prediction.probabilities == {"user_based": 0.75, "booking_trend_desc": 0.25}
    api.vertex_infrastructure_service.execute_grpc_prediction.assert_awaited_once_with(
        [request.model_dump(mode="json")]
    )


async def test_background_logging_emits_one_validated_row_per_item_and_continues_after_failure(dependencies, mocker):
    call_id, user, offers, decisions = await run_pipeline(dependencies, size=2)
    mocker.patch.object(settings, "ENABLE_TRACKING_LOGS", new=True)
    info = mocker.patch("core.tracking.logger.info", side_effect=[RuntimeError("sink down"), None])
    error = mocker.patch("core.tracking.logger.error")
    tasks = BackgroundTasks()
    tasks.add_task(
        log_slot_allocations_to_sink,
        user,
        offers,
        SlotAllocationRequest(model_version="linucb-v1"),
        call_id,
        decisions,
    )
    info.assert_not_called()
    await tasks()
    assert info.call_count == len(offers)
    error.assert_called_once()
    for index, invocation in enumerate(info.call_args_list):
        row = SlotTrackingLogPayload.model_validate_json(json.dumps(invocation.kwargs["extra"]))
        assert row.call_id == call_id
        assert row.user_id == "user-1"
        assert row.rank_position == row.offer_order == index + 1
        assert row.item_id == offers[index].item_id
        assert row.context_snapshot == decisions[index].context_snapshot
        assert row.propensity == decisions[index].propensity
        assert row.selection_probabilities == decisions[index].selection_probabilities


async def test_route_generates_fresh_decisions_and_defers_logging(dependencies, mocker):
    db, policy, *_ = dependencies
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_database_session] = lambda: db
    application.dependency_overrides[get_slot_policy_client] = lambda: policy
    tracking = mocker.patch("api.slot_allocation.log_slot_allocations_to_sink")
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as http:
        response = await http.post("/slot_allocation/user-1", json={"model_version": "linucb-v1", "size": 2})
    assert response.status_code == 200
    result = response.json()
    assert set(result) == {"reco_call_id", "call_id", "items", "playlist_recommended_offers"}
    assert len(result["items"]) == 2
    assert result["playlist_recommended_offers"] == ["offer-a", "offer-b"]
    assert result["playlist_recommended_offers"] == [item["offer_id"] for item in result["items"]]
    tracking.assert_called_once()
    assert tracking.call_args.args[3] == result["call_id"]


async def test_route_returns_empty_offer_list_when_no_items_resolve(dependencies, mocker):
    db, policy, _, _, resolver = dependencies
    resolver.return_value = []
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_database_session] = lambda: db
    application.dependency_overrides[get_slot_policy_client] = lambda: policy
    mocker.patch("api.slot_allocation.log_slot_allocations_to_sink")
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as http:
        response = await http.post("/slot_allocation/user-1", json={"model_version": "linucb-v1", "size": 2})
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["playlist_recommended_offers"] == []


async def test_route_accepts_existing_json_filters(dependencies):
    db, policy, retrieval, *_ = dependencies
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_database_session] = lambda: db
    application.dependency_overrides[get_slot_policy_client] = lambda: policy
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as http:
        response = await http.post(
            "/slot_allocation/user-1",
            json={
                "model_version": "linucb-v1",
                "size": 1,
                "categories": ["CINEMA"],
                "startDate": "2026-12-01T00:00:00Z",
            },
        )
    assert response.status_code == 200
    filters = retrieval.await_args.args[0]["params"]["$and"]
    assert {"category": {"$in": ["CINEMA"]}} in filters


@pytest.mark.parametrize(
    "invalid",
    [{"size": 0}, {"size": 21}, {"size": "2"}, {"extra": 1}, {"model_version": ""}, {"is_qpi": True}],
)
async def test_request_validation_rejects_invalid_inputs(invalid):
    with pytest.raises(ValidationError):
        SlotAllocationRequest.model_validate({"model_version": "linucb-v1", **invalid})

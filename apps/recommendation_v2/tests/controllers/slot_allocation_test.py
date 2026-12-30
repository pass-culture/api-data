import asyncio
import json
from datetime import UTC
from datetime import datetime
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
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from api.slot_allocation import router
from config import settings
from connectors.vertex_api import VertexAPI
from connectors.vertex_api import VertexPredictionResult
from controllers import pipeline_slot_allocation as pipeline
from controllers.pipeline_slot_allocation import generate_similar_offer_slot_allocations
from controllers.pipeline_slot_allocation import generate_slot_allocations
from controllers.pipeline_slot_allocation import get_slot_policy_client
from controllers.pipeline_slot_allocation import select_slot_arm
from core.tracking import log_slot_allocations_to_sink
from models.mab_user_features import MabUserFeatures
from models.user import EnrichedUser
from schemas.slot_allocation import SimilarOfferSlotAllocationRequest
from schemas.slot_allocation import SlotAllocationRequest
from schemas.slot_allocation import SlotPolicyPrediction
from schemas.slot_allocation import SlotPolicyRequest
from schemas.tracking_payload import SlotTrackingLogPayload
from services.db import get_database_session

from tests.factories.schemas import EnrichedRecommendableOfferFactory
from tests.factories.schemas import RecommendableItemFactory


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

ARMS = ("user_based", "gemma_vector_search", "graph_embedding")


def offer(name):
    return EnrichedRecommendableOfferFactory.build(item_id=f"item-{name}", offer_id=f"offer-{name}")


def predict(request, *, probabilities=None, arm_id=None):
    arms = request.context_snapshot.eligible_arms
    probabilities = probabilities or dict.fromkeys(arms, 1 / len(arms))
    arm_id = arm_id or arms[0]
    return SlotPolicyPrediction(
        arm_id=arm_id,
        propensity=probabilities[arm_id],
        selection_probabilities=probabilities,
        model_version=request.model_version,
    )


@pytest.fixture
def records():
    return {
        EnrichedUser: EnrichedUser(
            user_id="user-1",
            booking_cnt=3,
            consult_offer=4,
            has_added_offer_to_favorites=1,
            user_is_embedded=True,
            user_theoretical_remaining_credit=75,
            user_birth_date=None,
        ),
        MabUserFeatures: MabUserFeatures(
            user_id="user-1",
            feature_as_of_timestamp=datetime(2026, 12, 1, tzinfo=UTC),
            two_tower_embedding=[0.1, 0.2],
            two_tower_status="valid",
            semantic_embedding_last_5=[0.3, 0.4],
            semantic_status="valid",
            diversity_state={"category:CINEMA": 1.0},
            diversity_status="valid",
        ),
    }


@pytest.fixture
def dependencies(mocker, records):
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = lambda model, key: records[model]
    policy = Mock()
    policy.fetch_slot_allocation = AsyncMock(side_effect=predict)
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
    resolver.return_value = [offer("a"), offer("b")]
    return db, policy, retrieval, booked_filter, resolver


async def run_pipeline(dependencies, **kwargs):
    db, policy, *_ = dependencies
    params = SlotAllocationRequest(model_version="linucb-v1", **{"is_authenticated": True, **kwargs})
    return await generate_slot_allocations(db, "user-1", params, policy, None, None)


def assert_fallback(decision, source, reason):
    assert decision.decision_type == "fallback"
    assert decision.arm_id is None
    assert decision.propensity is None
    assert decision.selection_probabilities is None
    assert (decision.fallback_source, decision.fallback_reason) == (source, reason)


async def test_bandit_slots_use_features_then_tops_fills_once_the_arm_is_exhausted(dependencies):
    db, policy, _, booked_filter, resolver = dependencies
    resolver.side_effect = [[offer("a"), offer("b")], [offer("b"), offer("c")]]
    call_id, user, offers, decisions = await run_pipeline(dependencies, size=4, device="ios", country="FR")

    assert [call.args[0] for call in db.get.await_args_list] == [EnrichedUser, MabUserFeatures]
    assert user.bookings_count == 3
    assert [item.item_id for item in offers] == ["item-a", "item-b", "item-c"]
    assert [decision.rank_position for decision in decisions] == [1, 2, 3]
    assert [decision.arm_id for decision in decisions] == ["user_based", "user_based", None]
    assert [decision.propensity for decision in decisions] == [1.0, 1.0, None]
    assert_fallback(decisions[2], "rrf", "no_eligible_arms")
    assert decisions[2].eligible_arms == []
    assert booked_filter.await_count == 2
    assert policy.fetch_slot_allocation.await_count == 2
    for decision, invocation in zip(decisions[:2], policy.fetch_slot_allocation.await_args_list, strict=True):
        request = invocation.args[0]
        assert request.reco_call_id == call_id
        assert decision.context_snapshot == request.context_snapshot
        assert decision.model_version == "linucb-v1"
        assert decision.timestamp.utcoffset().total_seconds() == 0
    snapshot = decisions[0].context_snapshot
    assert (snapshot.device, snapshot.country) == ("ios", "FR")
    assert snapshot.two_tower_embedding == [0.1, 0.2]
    assert snapshot.semantic_embedding_last_5 == [0.3, 0.4]
    assert snapshot.diversity_state == {"category:CINEMA": 1.0}
    assert (snapshot.two_tower_status, snapshot.semantic_status, snapshot.diversity_status) == ("valid",) * 3
    assert snapshot.feature_as_of == "2026-12-01T00:00:00+00:00"
    assert snapshot.eligible_arms == ["user_based"]
    assert decisions[2].context_snapshot.displayed_item_ids == ["item-a", "item-b"]


@pytest.mark.parametrize(
    ("changes", "masked"),
    [
        ({"two_tower_status": "missing", "two_tower_embedding": None}, True),
        ({"two_tower_status": "duplicate_latest_date"}, True),
        ({"two_tower_embedding": []}, True),
        ({"two_tower_embedding": [float("nan")]}, True),
        ({"semantic_status": "missing", "diversity_status": "missing_history"}, False),
    ],
)
async def test_feature_status_controls_eligibility_and_snapshot(dependencies, records, changes, masked):
    _, policy, *_ = dependencies
    for name, value in changes.items():
        setattr(records[MabUserFeatures], name, value)
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    snapshot = decisions[0].context_snapshot
    if masked:
        policy.fetch_slot_allocation.assert_not_awaited()
        assert snapshot.two_tower_embedding is None
        assert snapshot.eligible_arms == []
        assert_fallback(decisions[0], "rrf", "no_eligible_arms")
    else:
        assert snapshot.semantic_embedding_last_5 is None
        assert snapshot.diversity_state is None
        assert decisions[0].arm_id == "user_based"


@pytest.mark.parametrize("failure", ["missing_row", "missing_table", "timeout"])
async def test_unavailable_features_mask_arms_and_keep_serving(dependencies, records, mocker, failure):
    db, policy, *_ = dependencies
    mocker.patch.object(settings, "SLOT_ALLOCATION_DATABASE_TIMEOUT", 0.01)

    async def get(model, key):
        if model is MabUserFeatures:
            if failure == "missing_table":
                raise ProgrammingError("select", {}, Exception("relation does not exist"))
            if failure == "timeout":
                await asyncio.sleep(10)
            return None
        return records[model]

    db.get.side_effect = get
    _, _, offers, decisions = await run_pipeline(dependencies, size=1)
    assert len(offers) == 1
    assert_fallback(decisions[0], "rrf", "no_eligible_arms")
    policy.fetch_slot_allocation.assert_not_awaited()
    assert db.rollback.await_count == (0 if failure == "missing_row" else 1)


@pytest.mark.parametrize("cold_start", [True, False])
async def test_cold_start_and_guests_are_served_tops_outside_the_bandit(dependencies, records, cold_start):
    _, policy, retrieval, *_ = dependencies
    if cold_start:
        records[EnrichedUser].user_is_embedded = False
    else:
        records[EnrichedUser] = None
        records[MabUserFeatures] = None
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert_fallback(decisions[0], "rrf", "no_eligible_arms")
    assert retrieval.await_args.args[0]["model_type"] == "tops"
    policy.fetch_slot_allocation.assert_not_awaited()


@pytest.mark.parametrize(
    ("flag", "known", "expected"),
    [(True, True, True), (False, True, False), (True, False, False), (False, False, False)],
)
async def test_authentication_needs_backend_assertion_and_known_user(dependencies, records, flag, known, expected):
    if not known:
        records[EnrichedUser] = None
    _, _, _, decisions = await run_pipeline(dependencies, size=1, is_authenticated=flag)
    assert decisions[0].is_authenticated is expected


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("empty", "selected_source_empty"),
        ("error_status", "selected_source_failure"),
        ("timeout", "selected_source_failure"),
    ],
)
async def test_selected_source_failure_falls_back_to_other_sources(dependencies, failure, reason):
    _, policy, retrieval, _, resolver = dependencies
    if failure == "empty":
        resolver.side_effect = [[], [offer("a")]]
    else:
        first = TimeoutError() if failure == "timeout" else VertexPredictionResult(status="error")
        retrieval.side_effect = [first, retrieval.return_value]
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert len(decisions) == 1
    assert_fallback(decisions[0], "rrf", reason)
    assert decisions[0].eligible_arms == ["user_based"]
    assert policy.fetch_slot_allocation.await_count == 1


async def test_all_sources_failing_returns_an_empty_playlist(dependencies):
    _, _, retrieval, *_ = dependencies
    retrieval.side_effect = TimeoutError()
    _, _, offers, decisions = await run_pipeline(dependencies, size=2)
    assert offers == decisions == []


@pytest.mark.parametrize("error", ["timeout", "invalid"])
async def test_policy_failure_falls_back_to_rrf(dependencies, mocker, error):
    _, policy, *_ = dependencies
    mocker.patch.object(settings, "SLOT_ALLOCATION_POLICY_TIMEOUT", 0.001)

    async def stalled(request):
        await asyncio.sleep(10)

    policy.fetch_slot_allocation.side_effect = stalled if error == "timeout" else ValueError("bad output")
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert_fallback(decisions[0], "rrf", "policy_failure")
    assert decisions[0].model_version == "fallback:rrf"


@pytest.mark.parametrize(
    ("mode", "default", "source"),
    [
        ("default", "booking_trend_desc", "booking_trend_desc"),
        ("default", "graph_embedding", "uniform"),
        ("uniform", "booking_trend_desc", "uniform"),
    ],
)
async def test_rrf_failure_falls_back_to_default_then_uniform(dependencies, mocker, mode, default, source):
    _, policy, *_ = dependencies
    policy.fetch_slot_allocation.side_effect = TimeoutError()
    mocker.patch.object(settings, "SLOT_ALLOCATION_FALLBACK", mode)
    mocker.patch.object(settings, "SLOT_ALLOCATION_DEFAULT_ARM", default)
    mocker.patch.object(pipeline, "_rrf_offer", side_effect=ValueError("rrf down"))
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert_fallback(decisions[0], source, "policy_failure")
    assert decisions[0].model_version == f"fallback:{source}"


async def test_probabilities_cover_every_eligible_arm(dependencies, mocker):
    _, policy, retrieval, *_ = dependencies
    mocker.patch.object(pipeline, "_build_sources", return_value=({arm: (retrieval, {}) for arm in ARMS}, {}))
    probabilities = dict(zip(ARMS, (0.2, 0.3, 0.5), strict=True))
    policy.fetch_slot_allocation.side_effect = lambda request: predict(
        request, probabilities=probabilities, arm_id="graph_embedding"
    )
    _, _, _, decisions = await run_pipeline(dependencies, size=1)
    assert decisions[0].eligible_arms == list(ARMS)
    assert decisions[0].selection_probabilities == probabilities
    assert decisions[0].propensity == 0.5


@pytest.mark.parametrize(
    "changes",
    [
        {"selection_probabilities": {"gemma_vector_search": 1.0}},
        {"selection_probabilities": {"user_based": 0.5, "graph_embedding": 0.5}},
        {"selection_probabilities": {"user_based": 0.2}, "propensity": 0.2},
        {"propensity": 0.4},
        {"model_version": "wrong-policy"},
    ],
)
async def test_invalid_policy_output_is_rejected(dependencies, mocker, changes):
    _, policy, *_ = dependencies
    await run_pipeline(dependencies, size=1)
    request = policy.fetch_slot_allocation.await_args.args[0]
    policy.fetch_slot_allocation.side_effect = None
    policy.fetch_slot_allocation.return_value = predict(request).model_copy(update=changes)
    warning = mocker.patch("controllers.pipeline_slot_allocation.logger.warning")
    assert await select_slot_arm(policy, request) is None
    warning.assert_called_once()


async def test_policy_cannot_select_an_arm_outside_the_bandit_set():
    with pytest.raises(ValidationError):
        SlotPolicyPrediction(
            arm_id="booking_trend_desc",
            propensity=1.0,
            selection_probabilities={"booking_trend_desc": 1.0},
            model_version="linucb-v1",
        )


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


async def test_vertex_adapter_uses_the_data_gcp_serving_contract(dependencies):
    _, policy, *_ = dependencies
    await run_pipeline(dependencies, size=1)
    request: SlotPolicyRequest = policy.fetch_slot_allocation.await_args.args[0]
    api = VertexAPI("slot-endpoint")
    response = PredictResponse()
    response.predictions.append(
        json_format.ParseDict(
            {
                "arm_id": "user_based",
                "propensity": 1.0,
                "selection_probabilities": {"user_based": 1.0},
                "model_version": "linucb-v1",
            },
            Value(),
        )
    )
    api.vertex_infrastructure_service.execute_grpc_prediction = AsyncMock(return_value=response)
    prediction = await api.fetch_slot_allocation(request)
    assert prediction.selection_probabilities == {"user_based": 1.0}
    context = request.context_snapshot.model_dump(mode="json")
    api.vertex_infrastructure_service.execute_grpc_prediction.assert_awaited_once_with(
        [{"context_snapshot": context, "eligible_arms": ["user_based"]}]
    )


async def test_logged_rows_carry_the_complete_decision_and_survive_sink_failures(dependencies, mocker):
    call_id, user, offers, decisions = await run_pipeline(dependencies, size=3, device="ios")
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
    assert info.call_count == len(offers) == 2
    error.assert_called_once()
    for index, invocation in enumerate(info.call_args_list):
        raw = json.loads(json.dumps(invocation.kwargs["extra"], allow_nan=False))
        decision = decisions[index]
        expected = decision.model_dump(mode="json")
        assert {key: raw[key] for key in expected} == expected
        assert raw["reco_call_id"] == call_id
        assert raw["user_id"] == "user-1"
        assert raw["is_authenticated"] is True
        assert raw["context_extra_data"]["context"] == "slot_allocation"
        assert datetime.fromisoformat(raw["timestamp"]).utcoffset().total_seconds() == 0
        row = SlotTrackingLogPayload.model_validate_json(json.dumps(raw))
        assert row.rank_position == row.offer_order == index + 1
        assert row.item_id == offers[index].item_id
        assert row.context_snapshot == decision.context_snapshot


async def test_route_generates_fresh_decisions_and_defers_logging(dependencies, mocker):
    db, policy, *_ = dependencies
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_database_session] = lambda: db
    application.dependency_overrides[get_slot_policy_client] = lambda: policy
    tracking = mocker.patch("api.slot_allocation.log_slot_allocations_to_sink")
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as http:
        response = await http.post(
            "/slot_allocation/user-1", json={"model_version": "linucb-v1", "size": 2, "isAuthenticated": True}
        )
    assert response.status_code == 200
    result = response.json()
    assert set(result) == {"reco_call_id", "call_id", "items", "playlist_recommended_offers"}
    assert [item["is_authenticated"] for item in result["items"]] == [True, True]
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
    [
        {"size": 0},
        {"size": 21},
        {"size": "2"},
        {"extra": 1},
        {"model_version": ""},
        {"is_qpi": True},
        {"is_authenticated": "true"},
        {"device": ""},
    ],
)
async def test_request_validation_rejects_invalid_inputs(invalid):
    with pytest.raises(ValidationError):
        SlotAllocationRequest.model_validate({"model_version": "linucb-v1", **invalid})


def seed_rows(db, *, known=True, search_group_name="CINEMA"):
    reference = Mock(item_id="item-seed", venue_latitude=48.8, venue_longitude=2.3) if known else None
    db.execute.side_effect = [
        Mock(scalar_one_or_none=Mock(return_value=reference)),
        Mock(scalar_one_or_none=Mock(return_value=search_group_name)),
    ]


@pytest.fixture
def item_sources(dependencies, mocker):
    retrieval = dependencies[2]
    return {
        "user_based": retrieval,
        **{
            arm: mocker.patch(
                f"controllers.pipeline_slot_allocation.{name}",
                new_callable=AsyncMock,
                return_value=retrieval.return_value,
            )
            for arm, name in (
                ("graph_embedding", "fetch_graph_predictions_from_vertex"),
                ("gemma_vector_search", "fetch_semantic_retrieval_predictions_from_vertex"),
            )
        },
    }


async def run_item_pipeline(dependencies, **kwargs):
    db, policy, *_ = dependencies
    params = SimilarOfferSlotAllocationRequest(model_version="linucb-v1", **kwargs)
    return await generate_similar_offer_slot_allocations(db, "seed", "user-1", params, policy, None, None)


@pytest.mark.parametrize("arm", ARMS)
async def test_every_arm_is_eligible_and_seeded_by_the_input_item(dependencies, records, item_sources, arm):
    db, policy, _, _, resolver = dependencies
    seed_rows(db)
    # The item seeds every arm, so no user embedding is required.
    records[MabUserFeatures].two_tower_status = "missing"
    policy.fetch_slot_allocation.side_effect = lambda request: predict(request, arm_id=arm)
    seed_offer = EnrichedRecommendableOfferFactory.build(item_id="item-seed", offer_id="seed")
    resolver.return_value = [seed_offer, offer("a")]
    _, _, offers, decisions = await run_item_pipeline(dependencies, size=1)

    assert [item.item_id for item in offers] == ["item-a"]
    assert decisions[0].arm_id == arm
    assert decisions[0].eligible_arms == list(ARMS)
    assert decisions[0].propensity == pytest.approx(1 / 3)
    snapshot = decisions[0].context_snapshot
    assert (snapshot.input_offer_id, snapshot.input_item_id, snapshot.input_search_group_name) == (
        "seed",
        "item-seed",
        "CINEMA",
    )
    for name, fetch in item_sources.items():
        assert fetch.await_count == (1 if name == arm else 0)
    payload = item_sources[arm].await_args.args[0]
    assert (payload["model_type"], payload["offer_id"]) == ("similar_offer", "item-seed")


@pytest.mark.parametrize(("group", "served"), [("CINEMA", True), ("LIVRES", False)])
async def test_unknown_offer_masks_arms_and_only_serves_tops_outside_books(dependencies, item_sources, group, served):
    db, policy, *_ = dependencies
    seed_rows(db, known=False)
    _, _, offers, decisions = await run_item_pipeline(dependencies, size=1, search_group_names=[group])
    policy.fetch_slot_allocation.assert_not_awaited()
    item_sources["graph_embedding"].assert_not_awaited()
    assert len(offers) == int(served)
    if served:
        assert_fallback(decisions[0], "rrf", "no_eligible_arms")
        assert item_sources["user_based"].await_args.args[0]["model_type"] == "tops"


async def test_similar_offer_route_logs_item_rows_apart_from_the_user_route(dependencies, item_sources, mocker):
    db, policy, *_ = dependencies
    seed_rows(db)
    mocker.patch.object(settings, "ENABLE_TRACKING_LOGS", new=True)
    info = mocker.patch("core.tracking.logger.info")
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_database_session] = lambda: db
    application.dependency_overrides[get_slot_policy_client] = lambda: policy
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as http:
        response = await http.post(
            "/slot_allocation/similar_offer/seed?user_id=user-1",
            json={"modelVersion": "linucb-v1", "size": 1, "isAuthenticated": True},
        )
    assert response.status_code == 200
    assert response.json()["playlist_recommended_offers"] == ["offer-a"]
    row = info.call_args.kwargs["extra"]
    assert row["context_extra_data"]["context"] == "slot_allocation_item"
    assert row["context_extra_data"]["offer_origin_ids"] == "seed"
    assert row["context_snapshot"]["input_item_id"] == "item-seed"
    assert row["is_authenticated"] is True

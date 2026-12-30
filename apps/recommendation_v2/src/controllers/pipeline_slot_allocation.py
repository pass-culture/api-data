import asyncio
import math
import random
import uuid
from datetime import UTC
from datetime import datetime
from typing import Protocol

from fastapi import HTTPException
from google.api_core.exceptions import GoogleAPICallError
from google.api_core.exceptions import RetryError
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from connectors.vertex_api import VertexAPI
from core.geo import resolve_effective_geolocation
from core.offer_resolution import resolve_closest_venues_from_items
from core.retrieval import build_all_playlist_recommendation_retrieval_payloads
from core.retrieval import fetch_graph_predictions_from_vertex
from core.retrieval import fetch_retrieval_predictions_from_vertex
from core.retrieval import fetch_semantic_retrieval_predictions_from_vertex
from core.retrieval import filter_out_already_booked_items
from core.user_context import UserContext
from models.user import EnrichedUser
from schemas.enriched_offer import EnrichedRecommendableOffer
from schemas.slot_allocation import ArmId
from schemas.slot_allocation import SlotAllocationRequest
from schemas.slot_allocation import SlotContextSnapshot
from schemas.slot_allocation import SlotDecision
from schemas.slot_allocation import SlotPolicyPrediction
from schemas.slot_allocation import SlotPolicyRequest
from services.logger import call_id_context
from services.logger import logger


class SlotPolicyClient(Protocol):
    async def fetch_slot_allocation(self, request: SlotPolicyRequest) -> SlotPolicyPrediction: ...


def get_slot_policy_client() -> SlotPolicyClient:
    return VertexAPI(endpoint_name=settings.VERTEX_SLOT_ALLOCATION_ENDPOINT_NAME)


def _fallback_prediction(request: SlotPolicyRequest) -> SlotPolicyPrediction:
    arms = request.context_snapshot.eligible_arms
    default_arm = next((arm for arm in arms if arm == settings.SLOT_ALLOCATION_DEFAULT_ARM), None)
    if settings.SLOT_ALLOCATION_FALLBACK == "default" and default_arm is not None:
        return SlotPolicyPrediction(
            arm_id=default_arm,
            probabilities={arm: float(arm == default_arm) for arm in arms},
            model_version="fallback:default",
            decision_type="fallback",
            fallback_source=default_arm,
            fallback_reason="policy_failure",
        )
    return SlotPolicyPrediction(
        arm_id=random.SystemRandom().choice(arms),
        probabilities=dict.fromkeys(arms, 1.0 / len(arms)),
        model_version="fallback:uniform",
        decision_type="fallback",
        fallback_source="uniform",
        fallback_reason="policy_failure",
    )


async def select_slot_arm(client: SlotPolicyClient, request: SlotPolicyRequest) -> SlotPolicyPrediction:
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_POLICY_TIMEOUT):
            prediction = await client.fetch_slot_allocation(request)
        arms = request.context_snapshot.eligible_arms
        if set(prediction.probabilities) != set(arms) or prediction.arm_id not in arms:
            raise ValueError("Policy probabilities must cover exactly eligible_arms")
        if not math.isclose(sum(prediction.probabilities.values()), 1.0, rel_tol=0, abs_tol=1e-6):
            raise ValueError("Policy probabilities must sum to one over eligible_arms")
        if prediction.probabilities[prediction.arm_id] <= 0:
            raise ValueError("Selected arm must have positive probability")
        if prediction.model_version != request.model_version:
            raise ValueError("Policy returned a different model_version than requested")
        return prediction
    except (TimeoutError, GoogleAPICallError, RetryError, ValueError, OSError) as error:
        logger.warning(
            "Slot policy unavailable; using configured fallback",
            extra={"call_id": request.call_id, "error": str(error), "model_version": request.model_version},
        )
        return _fallback_prediction(request)


def _snapshot(user: UserContext, eligible_arms: list[ArmId], decisions: list[SlotDecision]) -> SlotContextSnapshot:
    return SlotContextSnapshot(
        user_id=user.user_id,
        age=user.age,
        bookings_count=user.bookings_count,
        clicks_count=user.clicks_count,
        favorites_count=user.favorites_count,
        remaining_credit=user.remaining_credit,
        device=user.device,
        country=user.country,
        hour=datetime.now(UTC).hour,
        two_tower_embedding=user.two_tower_embedding,
        semantic_embedding_last_5=user.semantic_embedding_last_5,
        diversity_state=user.diversity_state,
        rank_position=len(decisions) + 1,
        displayed_item_ids=[decision.item_id for decision in decisions],
        eligible_arms=eligible_arms,
    )


async def _load_source(
    db: AsyncSession, arm: ArmId, payload: dict, user: UserContext
) -> list[EnrichedRecommendableOffer]:
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_SOURCE_TIMEOUT):
            if arm == "graph_embedding":
                result = await fetch_graph_predictions_from_vertex(payload)
            elif arm == "gemma_vector_search":
                result = await fetch_semantic_retrieval_predictions_from_vertex(payload)
            else:
                result = await fetch_retrieval_predictions_from_vertex(payload)
    except (TimeoutError, GoogleAPICallError, RetryError, OSError) as error:
        logger.warning("Slot source unavailable", extra={"error": str(error), "model_type": payload["model_type"]})
        return []
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_DATABASE_TIMEOUT):
            candidates = result.predictions
            if user.is_authenticated:
                candidates = await filter_out_already_booked_items(db, candidates, user.user_id)
            return await resolve_closest_venues_from_items(db=db, candidate_items=candidates, user_context=user)
    except TimeoutError as error:
        logger.error("Slot source database timeout", extra={"user_id": user.user_id})
        raise HTTPException(status_code=503, detail="Source resolution temporarily unavailable") from error


def _rrf_offer(
    queues: dict[ArmId, list[EnrichedRecommendableOffer]],
    displayed_items: set[str],
    displayed_offers: set[str],
) -> EnrichedRecommendableOffer | None:
    """Fuse available source queues with reciprocal rank and return the best unseen offer."""
    fused_scores: dict[str, float] = {}
    offer_by_item_id: dict[str, EnrichedRecommendableOffer] = {}
    for queue in queues.values():
        for rank, offer in enumerate(queue, start=1):
            if offer.item_id in displayed_items or offer.offer_id in displayed_offers:
                continue
            fused_scores[offer.item_id] = fused_scores.get(offer.item_id, 0.0) + 1.0 / (60 + rank)
            offer_by_item_id.setdefault(offer.item_id, offer)
    if not fused_scores:
        return None
    item_id = max(fused_scores, key=fused_scores.__getitem__)
    return offer_by_item_id[item_id]


async def generate_slot_allocations(  # noqa: PLR0912, PLR0915
    db: AsyncSession,
    user_id: str,
    params: SlotAllocationRequest,
    client: SlotPolicyClient,
    latitude: float | None,
    longitude: float | None,
) -> tuple[str, UserContext, list[EnrichedRecommendableOffer], list[SlotDecision]]:
    call_id = str(uuid.uuid4())
    call_id_context.set(call_id)
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_DATABASE_TIMEOUT):
            record = await db.get(EnrichedUser, user_id)
    except TimeoutError as error:
        logger.error("Slot user feature database timeout", extra={"call_id": call_id, "user_id": user_id})
        raise HTTPException(status_code=503, detail="User features temporarily unavailable") from error
    latitude, longitude, geo_source = resolve_effective_geolocation(
        latitude=latitude, longitude=longitude, database_user_record=record, log_extra={"call_id": call_id}
    )
    user = UserContext.build_from_database_record(
        user_id, record, latitude=latitude, longitude=longitude, geolocation_source=geo_source
    )
    # Keep the requested identity for guest impressions, rather than grouping all guests under "-1".
    user.user_id = user_id
    payloads: dict[ArmId, dict] = {}
    personalized_payload: dict | None = None
    for payload in build_all_playlist_recommendation_retrieval_payloads(user, call_id, params):
        arm: ArmId
        if payload["model_type"] == "recommendation":
            arm = "two_tower_user_item" if user.two_tower_embedding is not None else "user_based"
            personalized_payload = payload
        else:
            arm = "trending"
        payloads[arm] = payload
    if personalized_payload is not None and user.two_tower_embedding is not None:
        graph_payload = dict(personalized_payload)
        payloads["graph_embedding"] = graph_payload
    if personalized_payload is not None and user.semantic_embedding_last_5 is not None:
        semantic_payload = dict(personalized_payload)
        payloads["gemma_vector_search"] = semantic_payload
    queues: dict[ArmId, list[EnrichedRecommendableOffer]] = {}
    offers: list[EnrichedRecommendableOffer] = []
    decisions: list[SlotDecision] = []
    displayed_items: set[str] = set()
    displayed_offers: set[str] = set()
    while payloads and len(decisions) < params.size:
        for arm in list(payloads):
            if arm in queues:
                queues[arm] = [
                    offer
                    for offer in queues[arm]
                    if offer.item_id not in displayed_items and offer.offer_id not in displayed_offers
                ]
                if not queues[arm]:
                    del payloads[arm]
        if not payloads:
            break
        snapshot = _snapshot(user, list(payloads), decisions)
        request = SlotPolicyRequest(reco_call_id=call_id, model_version=params.model_version, context_snapshot=snapshot)
        prediction = await select_slot_arm(client, request)
        if prediction.decision_type == "fallback":
            for remaining_arm in list(payloads):
                if remaining_arm not in queues:
                    queues[remaining_arm] = await _load_source(db, remaining_arm, payloads[remaining_arm], user)
                    queues[remaining_arm] = [
                        offer
                        for offer in queues[remaining_arm]
                        if offer.item_id not in displayed_items and offer.offer_id not in displayed_offers
                    ]
            rrf_offer = _rrf_offer(queues, displayed_items, displayed_offers)
            if rrf_offer is not None:
                offer = rrf_offer
                offers.append(offer)
                displayed_items.add(offer.item_id)
                displayed_offers.add(offer.offer_id)
                decisions.append(
                    SlotDecision(
                        item_id=offer.item_id,
                        offer_id=offer.offer_id,
                        rank_position=len(decisions) + 1,
                        eligible_arms=snapshot.eligible_arms,
                        model_version=prediction.model_version,
                        timestamp=datetime.now(UTC),
                        context_snapshot=snapshot,
                        decision_type="fallback",
                        fallback_source="rrf",
                        fallback_reason=prediction.fallback_reason or "policy_failure",
                    )
                )
                continue
        arm = prediction.arm_id
        if arm not in queues:
            queues[arm] = await _load_source(db, arm, payloads[arm], user)
            queues[arm] = [
                offer
                for offer in queues[arm]
                if offer.item_id not in displayed_items and offer.offer_id not in displayed_offers
            ]
            if not queues[arm]:
                del payloads[arm]
                for remaining_arm in list(payloads):
                    if remaining_arm not in queues:
                        queues[remaining_arm] = await _load_source(db, remaining_arm, payloads[remaining_arm], user)
                        queues[remaining_arm] = [
                            offer
                            for offer in queues[remaining_arm]
                            if offer.item_id not in displayed_items and offer.offer_id not in displayed_offers
                        ]
                rrf_offer = _rrf_offer(queues, displayed_items, displayed_offers)
                if rrf_offer is None:
                    continue
                offer = rrf_offer
                offers.append(offer)
                displayed_items.add(offer.item_id)
                displayed_offers.add(offer.offer_id)
                decisions.append(
                    SlotDecision(
                        item_id=offer.item_id,
                        offer_id=offer.offer_id,
                        rank_position=len(decisions) + 1,
                        eligible_arms=snapshot.eligible_arms,
                        model_version=prediction.model_version,
                        timestamp=datetime.now(UTC),
                        context_snapshot=snapshot,
                        decision_type="fallback",
                        fallback_source="rrf",
                        fallback_reason="selected_source_empty",
                    )
                )
                continue
        offer = queues[arm].pop(0)
        offers.append(offer)
        displayed_items.add(offer.item_id)
        displayed_offers.add(offer.offer_id)
        if prediction.decision_type == "fallback":
            decisions.append(
                SlotDecision(
                    item_id=offer.item_id,
                    offer_id=offer.offer_id,
                    rank_position=len(decisions) + 1,
                    eligible_arms=snapshot.eligible_arms,
                    model_version=prediction.model_version,
                    timestamp=datetime.now(UTC),
                    context_snapshot=snapshot,
                    decision_type="fallback",
                    fallback_source=prediction.fallback_source,
                    fallback_reason=prediction.fallback_reason,
                )
            )
        else:
            decisions.append(
                SlotDecision(
                    item_id=offer.item_id,
                    offer_id=offer.offer_id,
                    rank_position=len(decisions) + 1,
                    arm_id=arm,
                    eligible_arms=snapshot.eligible_arms,
                    propensity=prediction.probabilities[arm],
                    selection_probabilities=prediction.probabilities,
                    model_version=prediction.model_version,
                    timestamp=datetime.now(UTC),
                    context_snapshot=snapshot,
                )
            )
    return call_id, user, offers, decisions

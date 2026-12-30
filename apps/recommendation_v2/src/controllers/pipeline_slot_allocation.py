import asyncio
import math
import random
import uuid
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Protocol

from fastapi import HTTPException
from google.api_core.exceptions import GoogleAPICallError
from google.api_core.exceptions import RetryError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from connectors.vertex_api import VertexAPI
from connectors.vertex_api import VertexPredictionResult
from controllers.pipeline_similar_offer import SEARCH_GROUPS_WITH_NO_CORESERVATION_FALLBACK
from core.geo import resolve_effective_geolocation
from core.offer_resolution import resolve_closest_venues_from_items
from core.retrieval import SEMANTIC_RETRIEVAL_SIZE
from core.retrieval import build_all_playlist_recommendation_retrieval_payloads
from core.retrieval import build_similar_offer_retrieval_payload
from core.retrieval import fetch_graph_predictions_from_vertex
from core.retrieval import fetch_retrieval_predictions_from_vertex
from core.retrieval import fetch_semantic_retrieval_predictions_from_vertex
from core.retrieval import filter_out_already_booked_items
from core.user_context import UserContext
from models.mab_user_features import MabUserFeatures
from models.offer import OfferMetadata
from models.offer import RecommendableOffers
from models.user import EnrichedUser
from schemas.categories import SearchGroupNameEnum
from schemas.enriched_offer import EnrichedRecommendableOffer
from schemas.slot_allocation import ArmId
from schemas.slot_allocation import SimilarOfferSlotAllocationRequest
from schemas.slot_allocation import SlotAllocationRequest
from schemas.slot_allocation import SlotContextSnapshot
from schemas.slot_allocation import SlotDecision
from schemas.slot_allocation import SlotPolicyPrediction
from schemas.slot_allocation import SlotPolicyRequest
from schemas.slot_allocation import SlotRequestFields
from services.logger import call_id_context
from services.logger import logger


# Non-bandit source, only used to fill slots on fallback.
TOPS_SOURCE = "booking_trend_desc"

SourceFetcher = Callable[[dict], Awaitable[VertexPredictionResult]]
Source = tuple[SourceFetcher, dict]


@dataclass(frozen=True)
class SlotSeed:
    offer_id: str
    item_id: str | None = None
    search_group_name: str | None = None
    venue_latitude: float | None = None
    venue_longitude: float | None = None


class SlotPolicyClient(Protocol):
    async def fetch_slot_allocation(self, request: SlotPolicyRequest) -> SlotPolicyPrediction: ...


def get_slot_policy_client() -> SlotPolicyClient:
    return VertexAPI(endpoint_name=settings.VERTEX_SLOT_ALLOCATION_ENDPOINT_NAME)


async def select_slot_arm(client: SlotPolicyClient, request: SlotPolicyRequest) -> SlotPolicyPrediction | None:
    """Return a validated bandit selection, or None when the policy cannot be trusted."""
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_POLICY_TIMEOUT):
            prediction = await client.fetch_slot_allocation(request)
        arms = request.context_snapshot.eligible_arms
        probabilities = prediction.selection_probabilities
        if set(probabilities) != set(arms) or prediction.arm_id not in arms:
            raise ValueError("Policy probabilities must cover exactly eligible_arms")
        if not math.isclose(sum(probabilities.values()), 1.0, rel_tol=0, abs_tol=1e-6):
            raise ValueError("Policy probabilities must sum to one over eligible_arms")
        if probabilities[prediction.arm_id] <= 0:
            raise ValueError("Selected arm must have positive probability")
        if not math.isclose(probabilities[prediction.arm_id], prediction.propensity, rel_tol=0, abs_tol=1e-6):
            raise ValueError("Policy propensity must match the selected-arm probability")
        if prediction.model_version != request.model_version:
            raise ValueError("Policy returned a different model_version than requested")
        return prediction
    except (TimeoutError, GoogleAPICallError, RetryError, ValueError, OSError) as error:
        logger.warning(
            "Slot policy unavailable; using fallback",
            extra={"call_id": request.call_id, "error": str(error), "model_version": request.model_version},
        )
        return None


async def _load_features(db: AsyncSession, user_id: str) -> MabUserFeatures | None:
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_DATABASE_TIMEOUT):
            return await db.get(MabUserFeatures, user_id)
    except (SQLAlchemyError, TimeoutError, OSError) as error:
        logger.warning("MAB user features unavailable", extra={"user_id": user_id, "error": str(error)})
        # A failed statement aborts the transaction, which would break source resolution.
        await db.rollback()
        return None


def _is_finite_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _valid_vector(status: str | None, vector: list[float] | None) -> list[float] | None:
    if status == "valid" and vector and all(_is_finite_number(value) for value in vector):
        return list(vector)
    return None


def _apply_features(user: UserContext, features: MabUserFeatures | None) -> None:
    if features is None:
        return
    user.two_tower_embedding = _valid_vector(features.two_tower_status, features.two_tower_embedding)
    user.semantic_embedding_last_5 = _valid_vector(features.semantic_status, features.semantic_embedding_last_5)
    state = features.diversity_state
    if features.diversity_status == "valid" and isinstance(state, dict) and all(map(_is_finite_number, state.values())):
        user.diversity_state = state


def _build_sources(
    user: UserContext, call_id: str, params: SlotAllocationRequest
) -> tuple[dict[ArmId, Source], dict[str, Source]]:
    """
    Split retrieval payloads into eligible bandit arms and fallback-only sources.

    `graph_embedding` and `gemma_vector_search` need seed item IDs, which the feature
    contract does not provide yet, so they stay masked.
    """
    bandit: dict[ArmId, Source] = {}
    fallback_only: dict[str, Source] = {}
    for payload in build_all_playlist_recommendation_retrieval_payloads(user, call_id, params):
        if payload["model_type"] != "recommendation":
            fallback_only[TOPS_SOURCE] = (fetch_retrieval_predictions_from_vertex, payload)
        elif user.two_tower_embedding is not None:
            bandit["user_based"] = (fetch_retrieval_predictions_from_vertex, payload)
    return bandit, fallback_only


def _snapshot(
    user: UserContext,
    features: MabUserFeatures | None,
    eligible_arms: list[ArmId],
    decisions: list[SlotDecision],
    seed: SlotSeed | None = None,
) -> SlotContextSnapshot:
    as_of = features.feature_as_of_timestamp if features else None
    return SlotContextSnapshot(
        input_offer_id=seed.offer_id if seed else None,
        input_item_id=seed.item_id if seed else None,
        input_search_group_name=seed.search_group_name if seed else None,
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
        two_tower_status=features.two_tower_status if features else None,
        semantic_status=features.semantic_status if features else None,
        diversity_status=features.diversity_status if features else None,
        feature_as_of=as_of.isoformat() if as_of else None,
        rank_position=len(decisions) + 1,
        displayed_item_ids=[decision.item_id for decision in decisions],
        eligible_arms=eligible_arms,
    )


async def _load_source(
    db: AsyncSession, source: str, fetch: SourceFetcher, payload: dict, user: UserContext
) -> tuple[list[EnrichedRecommendableOffer], bool]:
    """Return the resolved offers of a source and whether its retrieval failed."""
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_SOURCE_TIMEOUT):
            result = await fetch(payload)
    except (TimeoutError, GoogleAPICallError, RetryError, OSError) as error:
        logger.warning("Slot source unavailable", extra={"error": str(error), "source": source})
        return [], True
    if result.status == "error":
        logger.warning("Slot source failed", extra={"source": source})
        return [], True
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_DATABASE_TIMEOUT):
            candidates = result.predictions
            if user.is_authenticated:
                candidates = await filter_out_already_booked_items(db, candidates, user.user_id)
            offers = await resolve_closest_venues_from_items(db=db, candidate_items=candidates, user_context=user)
    except TimeoutError as error:
        logger.error("Slot source database timeout", extra={"user_id": user.user_id})
        raise HTTPException(status_code=503, detail="Source resolution temporarily unavailable") from error
    return offers, False


def _rrf_offer(queues: dict[str, list[EnrichedRecommendableOffer]]) -> EnrichedRecommendableOffer | None:
    """Fuse source queues with reciprocal rank and return the best offer."""
    fused_scores: dict[str, float] = {}
    offer_by_item_id: dict[str, EnrichedRecommendableOffer] = {}
    for queue in queues.values():
        for rank, offer in enumerate(queue, start=1):
            fused_scores[offer.item_id] = fused_scores.get(offer.item_id, 0.0) + 1.0 / (60 + rank)
            offer_by_item_id.setdefault(offer.item_id, offer)
    if not fused_scores:
        return None
    return offer_by_item_id[max(fused_scores, key=fused_scores.__getitem__)]


def _fallback_offer(
    queues: dict[str, list[EnrichedRecommendableOffer]],
) -> tuple[EnrichedRecommendableOffer, str] | None:
    """Pick an offer with RRF, then from the configured default or a uniformly drawn source."""
    try:
        offer = _rrf_offer(queues)
        if offer is not None:
            return offer, "rrf"
    except (ArithmeticError, KeyError, TypeError, ValueError) as error:
        logger.error("Slot RRF fallback failed", extra={"error": str(error)})
    available = {source: queue for source, queue in queues.items() if queue}
    if not available:
        return None
    default = settings.SLOT_ALLOCATION_DEFAULT_ARM
    if settings.SLOT_ALLOCATION_FALLBACK == "default" and default in available:
        return available[default][0], default
    return available[random.SystemRandom().choice(list(available))][0], "uniform"


async def _load_user(  # noqa: PLR0913
    db: AsyncSession,
    user_id: str,
    params: SlotRequestFields,
    call_id: str,
    latitude: float | None,
    longitude: float | None,
    seed: SlotSeed | None = None,
) -> tuple[UserContext, MabUserFeatures | None, bool]:
    """Return the user context, served features and trusted authentication flag."""
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_DATABASE_TIMEOUT):
            record = await db.get(EnrichedUser, user_id)
    except TimeoutError as error:
        logger.error("Slot user feature database timeout", extra={"call_id": call_id, "user_id": user_id})
        raise HTTPException(status_code=503, detail="User features temporarily unavailable") from error
    latitude, longitude, geo_source = resolve_effective_geolocation(
        latitude=latitude,
        longitude=longitude,
        database_user_record=record,
        fallback_venue_latitude=seed.venue_latitude if seed else None,
        fallback_venue_longitude=seed.venue_longitude if seed else None,
        log_extra={"call_id": call_id},
    )
    user = UserContext.build_from_database_record(
        user_id, record, latitude=latitude, longitude=longitude, geolocation_source=geo_source
    )
    # Keep the requested identity for guest impressions, rather than grouping all guests under "-1".
    user.user_id = user_id
    user.device = params.device
    user.country = params.country
    is_authenticated = params.is_authenticated and record is not None
    features = await _load_features(db, user_id)
    _apply_features(user, features)
    return user, features, is_authenticated


async def _allocate_slots(  # noqa: PLR0913
    db: AsyncSession,
    user: UserContext,
    call_id: str,
    params: SlotRequestFields,
    client: SlotPolicyClient,
    features: MabUserFeatures | None,
    bandit_sources: dict[ArmId, Source],
    fallback_sources: dict[str, Source],
    *,
    is_authenticated: bool,
    seed: SlotSeed | None = None,
) -> tuple[list[EnrichedRecommendableOffer], list[SlotDecision]]:
    sources: dict[str, Source] = {**bandit_sources, **fallback_sources}
    queues: dict[str, list[EnrichedRecommendableOffer]] = {}
    failed_sources: set[str] = set()
    offers: list[EnrichedRecommendableOffer] = []
    decisions: list[SlotDecision] = []
    displayed_items: set[str] = set()
    displayed_offers: set[str] = set()

    # The seed must never be recommended back.
    seed_item_id = seed.item_id if seed else None
    seed_offer_id = seed.offer_id if seed else None

    def unseen(queue: list[EnrichedRecommendableOffer]) -> list[EnrichedRecommendableOffer]:
        return [
            offer
            for offer in queue
            if offer.item_id not in displayed_items
            and offer.offer_id not in displayed_offers
            and offer.item_id != seed_item_id
            and offer.offer_id != seed_offer_id
        ]

    async def load(source: str) -> None:
        if source not in queues:
            queue, failed = await _load_source(db, source, *sources[source], user)
            queues[source] = unseen(queue)
            if failed:
                failed_sources.add(source)

    while len(decisions) < params.size:
        for source, queue in queues.items():
            queues[source] = unseen(queue)
        eligible_arms = [arm for arm in bandit_sources if arm not in queues or queues[arm]]
        snapshot = _snapshot(user, features, eligible_arms, decisions, seed)
        prediction = None
        selected_offer = None
        fallback_reason = "no_eligible_arms"
        if eligible_arms:
            request = SlotPolicyRequest(
                reco_call_id=call_id, model_version=params.model_version, context_snapshot=snapshot
            )
            prediction = await select_slot_arm(client, request)
            fallback_reason = "policy_failure"
            if prediction is not None:
                arm = prediction.arm_id
                await load(arm)
                if queues[arm]:
                    selected_offer = queues[arm][0]
                else:
                    fallback_reason = "selected_source_failure" if arm in failed_sources else "selected_source_empty"

        if selected_offer is not None:
            decision_fields = {
                "arm_id": prediction.arm_id,
                "propensity": prediction.propensity,
                "selection_probabilities": prediction.selection_probabilities,
                "model_version": prediction.model_version,
            }
        else:
            for source in sources:
                await load(source)
            fallback = _fallback_offer(queues)
            if fallback is None:
                break
            selected_offer, strategy = fallback
            decision_fields = {
                "decision_type": "fallback",
                "fallback_source": strategy,
                "fallback_reason": fallback_reason,
                "model_version": f"fallback:{strategy}",
            }

        offers.append(selected_offer)
        displayed_items.add(selected_offer.item_id)
        displayed_offers.add(selected_offer.offer_id)
        decisions.append(
            SlotDecision(
                item_id=selected_offer.item_id,
                offer_id=selected_offer.offer_id,
                rank_position=len(decisions) + 1,
                eligible_arms=eligible_arms,
                is_authenticated=is_authenticated,
                timestamp=datetime.now(UTC),
                context_snapshot=snapshot,
                **decision_fields,
            )
        )
    return offers, decisions


async def generate_slot_allocations(
    db: AsyncSession,
    user_id: str,
    params: SlotAllocationRequest,
    client: SlotPolicyClient,
    latitude: float | None,
    longitude: float | None,
) -> tuple[str, UserContext, list[EnrichedRecommendableOffer], list[SlotDecision]]:
    call_id = str(uuid.uuid4())
    call_id_context.set(call_id)
    user, features, is_authenticated = await _load_user(db, user_id, params, call_id, latitude, longitude)
    bandit_sources, fallback_sources = _build_sources(user, call_id, params)
    offers, decisions = await _allocate_slots(
        db,
        user,
        call_id,
        params,
        client,
        features,
        bandit_sources,
        fallback_sources,
        is_authenticated=is_authenticated,
    )
    return call_id, user, offers, decisions


async def _load_seed(db: AsyncSession, offer_id: str, call_id: str) -> SlotSeed:
    try:
        async with asyncio.timeout(settings.SLOT_ALLOCATION_DATABASE_TIMEOUT):
            reference = (
                await db.execute(select(RecommendableOffers).where(RecommendableOffers.offer_id == offer_id).limit(1))
            ).scalar_one_or_none()
            search_group_name = (
                await db.execute(
                    select(OfferMetadata.search_group_name).where(OfferMetadata.offer_id == offer_id).limit(1)
                )
            ).scalar_one_or_none()
    except TimeoutError as error:
        logger.error("Slot reference offer database timeout", extra={"call_id": call_id, "offer_id": offer_id})
        raise HTTPException(status_code=503, detail="Reference offer temporarily unavailable") from error
    if reference is None:
        logger.warning("Offer not recommendable; arms masked", extra={"call_id": call_id, "offer_id": offer_id})
        return SlotSeed(offer_id=offer_id, search_group_name=search_group_name)
    return SlotSeed(
        offer_id=offer_id,
        item_id=reference.item_id,
        search_group_name=search_group_name,
        venue_latitude=reference.venue_latitude,
        venue_longitude=reference.venue_longitude,
    )


def _build_similar_offer_sources(
    user: UserContext, call_id: str, params: SimilarOfferSlotAllocationRequest, seed: SlotSeed
) -> tuple[dict[ArmId, Source], dict[str, Source]]:
    """All three arms are seeded by the input item; `user_based` is Two-Tower item-to-item."""

    def payload(item_id: str | None, search_group_names: list[SearchGroupNameEnum] | None) -> dict:
        return build_similar_offer_retrieval_payload(
            user_context=user,
            call_id=call_id,
            item_id=item_id,
            categories=params.categories,
            subcategories=params.subcategories,
            search_group_names=search_group_names,
        )

    fallback_only: dict[str, Source] = {
        TOPS_SOURCE: (fetch_retrieval_predictions_from_vertex, payload(None, params.search_group_names))
    }
    if seed.item_id is None:
        return {}, fallback_only
    # Same semantic restriction as /similar_offers: exclude items without metadata.
    semantic_payload = payload(
        seed.item_id, params.search_group_names or [name for name in SearchGroupNameEnum if name.value != "NONE"]
    )
    semantic_payload["size"] = SEMANTIC_RETRIEVAL_SIZE
    bandit: dict[ArmId, Source] = {
        "user_based": (fetch_retrieval_predictions_from_vertex, payload(seed.item_id, params.search_group_names)),
        "gemma_vector_search": (fetch_semantic_retrieval_predictions_from_vertex, semantic_payload),
        "graph_embedding": (fetch_graph_predictions_from_vertex, payload(seed.item_id, params.search_group_names)),
    }
    return bandit, fallback_only


async def generate_similar_offer_slot_allocations(  # noqa: PLR0913
    db: AsyncSession,
    offer_id: str,
    user_id: str,
    params: SimilarOfferSlotAllocationRequest,
    client: SlotPolicyClient,
    latitude: float | None,
    longitude: float | None,
) -> tuple[str, UserContext, list[EnrichedRecommendableOffer], list[SlotDecision]]:
    call_id = str(uuid.uuid4())
    call_id_context.set(call_id)
    seed = await _load_seed(db, offer_id, call_id)
    user, features, is_authenticated = await _load_user(db, user_id, params, call_id, latitude, longitude, seed)
    groups = params.search_group_names
    if (
        seed.item_id is None
        and groups is not None
        and len(groups) == 1
        and groups[0] in SEARCH_GROUPS_WITH_NO_CORESERVATION_FALLBACK
    ):
        return call_id, user, [], []
    bandit_sources, fallback_sources = _build_similar_offer_sources(user, call_id, params, seed)
    offers, decisions = await _allocate_slots(
        db,
        user,
        call_id,
        params,
        client,
        features,
        bandit_sources,
        fallback_sources,
        is_authenticated=is_authenticated,
        seed=seed,
    )
    return call_id, user, offers, decisions

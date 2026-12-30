from datetime import UTC
from datetime import datetime

from config import settings
from core.user_context import UserContext
from schemas.enriched_offer import EnrichedRecommendableOffer
from schemas.playlist_recommendation import PlaylistRequestParams
from schemas.slot_allocation import SimilarOfferSlotAllocationRequest
from schemas.slot_allocation import SlotDecision
from schemas.tracking_payload import GCP_SINK_EVENT_TYPE
from schemas.tracking_payload import SlotTrackingLogPayload
from schemas.tracking_payload import TrackingLabels
from schemas.tracking_payload import TrackingLogPayload
from schemas.tracking_payload import TrackingModelParams
from schemas.tracking_payload import TrackingOfferExtraData
from schemas.tracking_payload import TrackingRequestExtraData
from schemas.tracking_payload import TrackingUserExtraData
from services.logger import logger


def log_past_offer_context_to_sink(  # noqa: PLR0913
    user_context: UserContext,
    final_playlist: list[EnrichedRecommendableOffer],
    params: PlaylistRequestParams | SimilarOfferSlotAllocationRequest | None,
    call_id: str,
    reco_origin: str,
    context_name: str,
    model_description: str,
    input_offer_id: str | None = None,
    slot_decisions: list[SlotDecision] | None = None,
) -> None:
    """
    Formats and logs the full context of the generated recommendation playlist.

    CRITICAL INFRASTRUCTURE WARNING:
    This function does not just output standard application logs. It acts as the
    entry point for our Data Engineering and Machine Learning pipeline.

    Architecture Flow:
    1. This JSON payload is logged to standard output (stdout).
    2. Google Cloud Logging captures it.
    3. A GCP Log Sink matches the 'event_type' label ('recommendation_past_offer_context_sink').
    4. The payload is automatically routed and ingested into a BigQuery table.
    5. Data Scientists use this historical BigQuery data to compute user engagement
       and train future iterations of the Vertex AI recommendation models.

    Changing the keys or formats in this payload without syncing with the Data team
    will break the BigQuery schema and halt model training.

    Args:
        user_context (UserContext): The current state/profile of the user.
        final_playlist (list[EnrichedRecommendableOffer]): The ordered list of offers shown to the user.
        params (PlaylistRequestParams | None): The input filters requested by the client.
        call_id (str): The unique execution trace ID to link multiple logs together.
        reco_origin (str): Indicates if this was a 'cold_start' or an 'algo' recommendation.
        context_name (str): The specific endpoint or UI context calling this function.
        model_description (str): Human-readable label for the model configuration.
        input_offer_id (str | None): The source offer ID used as input (similar_offer context only).
            None for playlist recommendations.
    """

    if slot_decisions is not None and (
        len(slot_decisions) != len(final_playlist)
        or any(
            decision.item_id != offer.item_id
            or decision.offer_id != offer.offer_id
            or decision.rank_position != rank + 1
            for rank, (decision, offer) in enumerate(zip(slot_decisions, final_playlist, strict=True))
        )
    ):
        raise ValueError("Slot decisions must align one-to-one with the displayed playlist")

    # --- 1. Compute Shared Context ---
    # We compute these values once outside the loop to optimize performance
    current_utc_date = datetime.now(UTC)
    request_extra_data = TrackingRequestExtraData(
        reco_origin=reco_origin,
        context=context_name,
        model_params=TrackingModelParams(description=model_description),
        params_in=params.model_dump(by_alias=True, exclude_none=True) if params else None,
        offer_origin_ids=input_offer_id,
        ab_test_variant_label=settings.AB_TEST_VARIANT_LABEL,
    )

    # --- 2. Iterate and Log Each Offer ---
    for rank_index, offer in enumerate(final_playlist):
        ranking_score = getattr(offer, "ranking_score", None)
        offer_retrieval_algorithm = offer.item_origin

        log_payload = TrackingLogPayload(
            # --- GCP Sink Routing Label ---
            labels=TrackingLabels(event_type=GCP_SINK_EVENT_TYPE),
            # --- Execution Metadata ---
            call_id=call_id,
            context=f"{context_name}:{offer.item_origin}",
            context_extra_data=request_extra_data,
            date=current_utc_date,
            # --- User Context & Features ---
            user_id=user_context.user_id,
            user_bookings_count=user_context.bookings_count,
            user_clicks_count=user_context.clicks_count,
            user_favorites_count=user_context.favorites_count,
            user_deposit_remaining_credit=user_context.remaining_credit,
            user_iris_id=user_context.iris_id,
            user_is_geolocated=user_context.is_geolocated,
            user_latitude=None,
            user_longitude=None,
            user_extra_data=TrackingUserExtraData(user_geolocation_source=user_context.geolocation_source),
            # --- Offer Data & Features ---
            offer_id=offer.offer_id,
            offer_item_id=offer.item_id,
            offer_user_distance=offer.offer_user_distance,
            offer_is_geolocated=offer.is_geolocated,
            offer_booking_number=offer.booking_number,
            offer_stock_price=offer.stock_price,
            offer_category=offer.category,
            offer_subcategory_id=offer.subcategory_id,
            offer_item_rank=offer.item_rank,
            offer_item_score=offer.item_score,
            offer_order=rank_index + 1 if slot_decisions is not None else rank_index,
            offer_venue_id=None,
            offer_creation_date=offer.offer_creation_date,
            offer_stock_beginning_date=offer.stock_beginning_date,
            # --- Extra Model & Ranking Scores ---
            offer_extra_data=TrackingOfferExtraData(
                offer_ranking_score=ranking_score,
                offer_ranking_origin="model" if ranking_score else "item_rank",
                offer_booking_number_last_7_days=offer.booking_number_last_7_days,
                offer_booking_number_last_14_days=offer.booking_number_last_14_days,
                offer_booking_number_last_28_days=offer.booking_number_last_28_days,
                offer_semantic_emb_mean=offer.semantic_emb_mean,
                offer_retrieval_algorithm=offer_retrieval_algorithm,
                offer_retrieval_vector_column=offer.retrieval_vector_column,
                offer_retrieval_model_name=offer.retrieval_model_name,
                offer_retrieval_model_version=offer.retrieval_model_version,
                offer_ranking_model_name=offer.ranking_model_name,
                offer_ranking_model_version=offer.ranking_model_version,
            ),
            recommendation_api_version=settings.RECOMMENDATION_API_VERSION,
            ab_test_variant_label=settings.AB_TEST_VARIANT_LABEL,
        )

        # 2. Local Development Noise Control:
        # In local environments, we can disable tracking via a feature flag to prevent flooding the console.
        if settings.IS_LOCAL and not settings.ENABLE_TRACKING_LOGS:
            return

        # Send to stdout for the GCP Logging Agent to capture
        if slot_decisions is not None:
            log_payload = SlotTrackingLogPayload.model_validate(
                {**log_payload.model_dump(), **slot_decisions[rank_index].model_dump(), "reco_call_id": call_id}
            )
        try:
            logger.info("Past Offer Context", extra=log_payload.model_dump(mode="json"))
        except (OSError, ValueError, RuntimeError) as error:
            if slot_decisions is None:
                raise
            logger.error(
                "Slot decision logging failed",
                extra={"call_id": call_id, "item_id": offer.item_id, "error": str(error)},
            )


def log_slot_allocations_to_sink(  # noqa: PLR0913
    user_context: UserContext,
    final_playlist: list[EnrichedRecommendableOffer],
    params: PlaylistRequestParams | SimilarOfferSlotAllocationRequest,
    call_id: str,
    slot_decisions: list[SlotDecision],
    context_name: str = "slot_allocation",
    input_offer_id: str | None = None,
) -> None:
    """Run after the response; isolate individual sink failures and continue with later items."""
    try:
        log_past_offer_context_to_sink(
            user_context=user_context,
            final_playlist=final_playlist,
            params=params,
            call_id=call_id,
            reco_origin="bandit",
            context_name=context_name,
            input_offer_id=input_offer_id,
            model_description="Source-first slot allocation",
            slot_decisions=slot_decisions,
        )
    except (OSError, ValueError, RuntimeError) as error:
        logger.error("Slot allocation logging failed", extra={"call_id": call_id, "error": str(error)})

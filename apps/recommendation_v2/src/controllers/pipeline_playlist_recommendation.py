import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from core.diversification import apply_offer_diversification
from core.geo import get_iris_id_from_coordinates
from core.geo import resolve_effective_geolocation
from core.offer_resolution import resolve_closest_venues_from_items
from core.qpi_diversification import apply_qpi_offer_diversification
from core.ranking import rank_and_sort_offers_with_vertex
from core.retrieval import build_all_playlist_recommendation_retrieval_payloads
from core.retrieval import fetch_all_playlist_recommendation_retrieval_predictions_from_vertex
from core.retrieval import fetch_qpi_retrieval_candidate_items
from core.retrieval import filter_out_already_booked_items
from core.tracking import log_past_offer_context_to_sink
from core.user_context import UNAUTHENTICATED_USER_ID
from core.user_context import UserContext
from models.user import EnrichedUser
from schemas.playlist_recommendation import PlaylistRequestParams
from schemas.playlist_recommendation import RecommendationMetadata
from schemas.playlist_recommendation import RecommendationResponse
from services.logger import call_id_context
from services.logger import logger


PLAYLIST_RECOMMENDATION_MAXIMUM_SIZE = 20


def _determine_recommendation_origin(user_context: UserContext) -> str:
    """
    Determines the 'reco_origin' label used for tracking/analytics based on the user's state.

    Args:
        user_context (UserContext): The contextual data of the current user.

    Returns:
        str: One of "unknown", "qpi", "cold_start", or "algo".
    """
    if user_context.user_id == UNAUTHENTICATED_USER_ID:
        return "unknown"
    if user_context.is_qpi:
        return "qpi"
    if user_context.is_cold_start:
        return "cold_start"
    return "algo"


async def generate_playlist_recommendations(
    db: AsyncSession, user_id: str, latitude: float | None, longitude: float | None, params: PlaylistRequestParams
) -> RecommendationResponse:
    """
    Orchestrates the entire recommendation pipeline to generate a personalized playlist of offers.

    This function acts as the main controller for the recommendation engine, following a standard
    recommender architecture flow: Retrieve -> Filter -> Rank -> Diversify.

    Pipeline Stages:
    1. Context Building: Fetches user profile and geographical data to build a standardized context.
    2. Retrieval: Calls Vertex AI to fetch a broad list of candidate items based on user history and filters.
       For QPI requests, one retrieval is made per QPI answer.
    3. Resolution: Maps ML items to actual physical/digital offers, resolving spatial proximity.
    4. Ranking: Scores and re-orders the resolved offers using a secondary Vertex AI ranking model,
       except for QPI requests.
    5. Diversification: Applies business rules (e.g., round-robin) to avoid category fatigue.
       For QPI requests, offers are capped at 3 per QPI answer in each block.
    6. Logging: Pushes the final context and results to storage for future model training.

    Args:
        db (AsyncSession): The active asynchronous database session.
        user_id (str): The unique identifier of the user requesting the playlist.
        latitude (float | None): The user's current latitude (if geolocated).
        longitude (float | None): The user's current longitude (if geolocated).
        params (PlaylistRequestParams): Filtering parameters and business rules sent by the client.

    Returns:
        RecommendationResponse: A formatted payload containing the ordered list of recommended offer IDs
                              and execution metadata.
    """

    # --- 1. Initialization & Context Building ---
    call_id = str(uuid.uuid4())
    call_id_context.set(call_id)

    db_user = await db.get(EnrichedUser, user_id)
    effective_latitude, effective_longitude, geolocation_source = resolve_effective_geolocation(
        latitude=latitude,
        longitude=longitude,
        database_user_record=db_user,
        log_extra={"user_id": user_id},
    )

    iris_id = await get_iris_id_from_coordinates(db, effective_latitude, effective_longitude)

    user_context = UserContext.build_from_database_record(
        user_id=user_id,
        database_user_record=db_user,
        latitude=effective_latitude,
        longitude=effective_longitude,
        iris_id=iris_id,
        geolocation_source=geolocation_source,
    )
    # QPI answers without GTL labels are ignored; with no usable answer, we fall back to the classic flow.
    qpi_answers = {answer: labels for answer, labels in (params.qpi_answers or {}).items() if labels}
    user_context.is_qpi = params.is_qpi and bool(qpi_answers)
    logger.info(
        "🚀 Starting playlist_recommendation pipeline.",
        extra={
            "user_id": user_id,
            "is_authenticated": user_context.is_authenticated,
            "is_cold_start": user_context.is_cold_start,
            "is_geolocated": user_context.is_geolocated,
            "is_qpi": user_context.is_qpi,
            "iris_id": iris_id,
            "remaining_credit": user_context.remaining_credit,
            "bookings_count": user_context.bookings_count,
        },
    )
    if not user_context.is_authenticated and not user_context.is_geolocated:
        logger.debug(
            "⏭️ Skipping recommendation pipeline: user is neither authenticated nor geolocated.",
            extra={"user_id": user_id},
        )
        return RecommendationResponse(
            playlist_recommended_offers=[],
            params=RecommendationMetadata(
                reco_origin="unknown",
                model_origin=settings.PLAYLIST_RECOMMENDATION_MODEL_CONTEXT,
                call_id=call_id,
                ab_test=settings.AB_TEST_VARIANT_LABEL,
            ),
            from_cache=False,
        )

    # --- 2. Retrieval Phase ---
    qpi_answer_by_item_id: dict[str, str] = {}
    if user_context.is_qpi:
        raw_candidate_items, qpi_answer_by_item_id = await fetch_qpi_retrieval_candidate_items(
            user_context=user_context, call_id=call_id, params=params, qpi_answers=qpi_answers
        )
    else:
        # Build all retrieval payloads (1 for cold start, 4 for warm start) and fetch them in parallel
        retrieval_payloads = build_all_playlist_recommendation_retrieval_payloads(
            user_context=user_context, call_id=call_id, params=params
        )
        logger.info(
            "📡 Sending retrieval payloads to Vertex AI.",
            extra={
                "payload_count": len(retrieval_payloads),
                "is_cold_start": user_context.is_cold_start,
            },
        )
        raw_candidate_items = await fetch_all_playlist_recommendation_retrieval_predictions_from_vertex(
            retrieval_payloads=retrieval_payloads
        )

    logger.info(
        "📦 Raw candidates retrieved from Vertex AI.",
        extra={"raw_candidate_count": len(raw_candidate_items)},
    )

    # --- 3. Filtering Phase & Resolution ---
    if user_context.is_authenticated:
        unbooked_candidate_items = await filter_out_already_booked_items(
            db=db, candidate_items=raw_candidate_items, user_id=user_context.user_id
        )
        logger.info(
            "🚫 Already-booked items filtered out.",
            extra={
                "before_filter": len(raw_candidate_items),
                "after_filter": len(unbooked_candidate_items),
                "filtered_out": len(raw_candidate_items) - len(unbooked_candidate_items),
            },
        )
    else:
        unbooked_candidate_items = raw_candidate_items
        logger.info(
            "⏭️ Skipping already-booked filter: user is not authenticated or not in database.",
            extra={"user_id": user_id},
        )

    # Convert abstract items into actionable offers, keeping only the closest venues for physical items
    resolved_offers = await resolve_closest_venues_from_items(
        db=db, candidate_items=unbooked_candidate_items, user_context=user_context
    )

    logger.info(
        "📍 Offers resolved from items (venue proximity applied).",
        extra={"resolved_offers_count": len(resolved_offers)},
    )

    # --- 4. Ranking & 5. Diversification Phases ---
    if user_context.is_qpi:
        logger.info("⏭️ Skipping Vertex AI ranking for QPI.", extra={"resolved_offers_count": len(resolved_offers)})
        diversified_offers = apply_qpi_offer_diversification(resolved_offers, qpi_answer_by_item_id)
    else:
        ranked_offers = await rank_and_sort_offers_with_vertex(resolved_offers, user_context)
        logger.info(
            "🏆 Offers ranked by Vertex AI scoring model.",
            extra={"ranked_offers_count": len(ranked_offers)},
        )
        # Shuffle and interleave categories to ensure a diverse final playlist
        diversified_offers = apply_offer_diversification(ranked_offers, should_shuffle_initial_list=False)

    # Cap the final playlist to a strict maximum
    final_playlist = diversified_offers[:PLAYLIST_RECOMMENDATION_MAXIMUM_SIZE]

    logger.info(
        "🎨 Diversification applied — final playlist ready.",
        extra={
            "after_diversification": len(diversified_offers),
            "final_playlist_size": len(final_playlist),
            "truncated": len(diversified_offers) > len(final_playlist),
        },
    )

    # --- 6. Logging & Formatting Phase ---
    recommendation_origin = _determine_recommendation_origin(user_context)

    if user_context.is_authenticated:
        log_past_offer_context_to_sink(
            user_context=user_context,
            final_playlist=final_playlist,
            params=params,
            call_id=call_id,
            reco_origin=recommendation_origin,
            context_name="recommendation",
            model_description=settings.VERTEX_RECOMMENDATION_MODEL_DESCRIPTION,
        )
    else:
        # If the user does not exist in our database (is_authenticated=False), we skip tracking to avoid polluting
        # the dataset with guest/unknown users who cannot produce engagement signals (clicks/bookings).
        logger.debug(
            "⏭️ Skipping tracking: User is not authenticated (guest/unknown user).",
            extra={"user_id": user_id},
        )

    return RecommendationResponse(
        playlist_recommended_offers=[offer.offer_id for offer in final_playlist],
        params=RecommendationMetadata(
            reco_origin=recommendation_origin,
            model_origin=settings.PLAYLIST_RECOMMENDATION_MODEL_CONTEXT,
            call_id=call_id,
            ab_test=settings.AB_TEST_VARIANT_LABEL,
        ),
        from_cache=False,
    )

import asyncio
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from connectors.vertex_api import VertexPredictionResult
from controllers.pipeline_playlist_recommendation import generate_playlist_recommendations
from core.diversification import apply_offer_diversification
from core.geo import get_iris_id_from_coordinates
from core.geo import resolve_effective_geolocation
from core.offer_resolution import resolve_closest_venues_from_items
from core.ranking import rank_and_sort_offers_with_vertex
from core.ranking import reciprocal_rank_fusion
from core.retrieval import SEMANTIC_RETRIEVAL_SIZE
from core.retrieval import build_similar_offer_retrieval_payload
from core.retrieval import fetch_graph_predictions_from_vertex
from core.retrieval import fetch_retrieval_predictions_from_vertex
from core.retrieval import fetch_semantic_retrieval_predictions_from_vertex
from core.retrieval import filter_out_already_booked_items
from core.tracking import log_past_offer_context_to_sink
from core.user_context import UNAUTHENTICATED_USER_ID
from core.user_context import UserContext
from models.offer import RecommendableOffers
from models.user import EnrichedUser
from schemas.categories import CategoryEnum
from schemas.categories import SearchGroupNameEnum
from schemas.categories import SubcategoryEnum
from schemas.playlist_recommendation import PlaylistRequestParams
from schemas.playlist_recommendation import RecommendationMetadata
from schemas.similar_offer import SimilarOfferModelChoices
from schemas.similar_offer import SimilarOfferResponse
from schemas.vertex_prediction_item import RecommendableItem
from services.logger import call_id_context
from services.logger import logger


SIMILAR_OFFERS_LIST_MAXIMUM_SIZE = 20


@dataclass
class SimilarOfferRetrievalResult:
    """
    Output of the "retrieval" phase (stages 1-3) of the ``generate_similar_offers`` pipeline.

    Bundles everything the "finalize" phase (stages 3bis-8, see :func:`finalize_similar_offers`)
    needs, so the two phases can be run with a gap in between — e.g. to let a
    higher-priority playlist finish first and provide its ``exclude_item_ids`` before
    finalizing this one (see ``pipeline_offer_page_playlists.generate_offer_page_playlists``).
    """

    call_id: str
    offer_id: str
    retrieval_model: SimilarOfferModelChoices
    user_context: UserContext
    unbooked_candidate_items: list[RecommendableItem]
    categories: list[CategoryEnum] | None
    subcategories: list[SubcategoryEnum] | None
    search_group_names: list[SearchGroupNameEnum] | None
    vertex_retrieval_status: str
    rrf_semantic_mix: bool = False


async def retrieve_similar_offer_candidates(  # noqa: PLR0913
    db: AsyncSession,
    offer_id: str,
    retrieval_model: SimilarOfferModelChoices,
    user_id: str | None,
    categories: list[CategoryEnum] | None,
    subcategories: list[SubcategoryEnum] | None,
    search_group_names: list[SearchGroupNameEnum] | None,
    latitude: float | None,
    longitude: float | None,
    *,
    rrf_semantic_mix: bool = False,
) -> SimilarOfferRetrievalResult:
    """
    Runs stages 1-3 of the ``generate_similar_offers`` pipeline: context building,
    Vertex AI retrieval, and already-booked filtering.

    Extracted from ``generate_similar_offers`` so that this (network-bound) phase can be
    run concurrently for a lower-priority playlist while a higher-priority playlist finishes
    its own full pipeline — see :func:`finalize_similar_offers` and
    ``pipeline_offer_page_playlists.generate_offer_page_playlists``.

    Args:
        db: The active asynchronous database session.
        offer_id: The unique identifier of the offer to find similarities for.
        retrieval_model: The retrieval model to use for similar offers (coreservation, graph or semantic).
        user_id: Optional user ID for personalized filtering (e.g., excluding booked items).
        categories: Optional list of categories to filter the similar offers.
        subcategories: Optional list of subcategories to filter the similar offers.
        search_group_names: Optional list of search group names to filter the similar offers.
        latitude: The user's current latitude (if geolocated).
        longitude: The user's current longitude (if geolocated).
        rrf_semantic_mix: Whether to fuse coreservation and semantic results.

    Returns:
        A :class:`SimilarOfferRetrievalResult` ready to be passed to :func:`finalize_similar_offers`.
    """

    # --- 1. Initialization & Context Building ---
    call_id = str(uuid.uuid4())
    call_id_context.set(call_id)

    # 1.1. Fetch the reference offer from the database.
    # We use .limit(1) because an offer_id can have multiple rows (e.g. different cinema screenings).
    offer_query_result = await db.execute(
        select(RecommendableOffers).where(RecommendableOffers.offer_id == offer_id).limit(1)
    )
    reference_offer = offer_query_result.scalar_one_or_none()

    if not reference_offer:
        logger.warning(
            "Offer not found in recommendable offers table. Falling back to 'tops' model.",
            extra={"offer_id": offer_id},
        )
        reference_item_id = None
    else:
        reference_item_id = reference_offer.item_id

    # 1.2. Fetch user record (needed for subscription location fallback below)
    effective_user_id = user_id if user_id else UNAUTHENTICATED_USER_ID
    db_user = await db.get(EnrichedUser, effective_user_id)

    # 1.3. Determine geolocation context
    # Priority: GPS > user's subscription department centroid > reference offer's venue location
    effective_latitude, effective_longitude, geolocation_source = resolve_effective_geolocation(
        latitude=latitude,
        longitude=longitude,
        database_user_record=db_user,
        fallback_venue_latitude=reference_offer.venue_latitude if reference_offer else None,
        fallback_venue_longitude=reference_offer.venue_longitude if reference_offer else None,
        log_extra={"offer_id": offer_id, "user_id": effective_user_id},
    )

    iris_id = await get_iris_id_from_coordinates(db, effective_latitude, effective_longitude)
    # If latitude and longitude are None, get_iris_id_from_coordinates returns None

    user_context = UserContext.build_from_database_record(
        user_id=effective_user_id,
        database_user_record=db_user,
        latitude=effective_latitude,
        longitude=effective_longitude,
        iris_id=iris_id,
        geolocation_source=geolocation_source,
    )

    logger.info(
        "🚀 Starting similar_offers pipeline.",
        extra={
            "offer_id": offer_id,
            "item_id": reference_item_id,
            "retrieval_model": retrieval_model,
            "user_id": effective_user_id,
            "is_authenticated": user_context.is_authenticated,
            "is_geolocated": user_context.is_geolocated,
            "has_filters": any([categories, subcategories, search_group_names]),
        },
    )

    # --- 2. Retrieval Phase ---
    logger.info(
        "📡 Fetching similar offers from Vertex AI.",
        extra={
            "item_id": reference_item_id,
            "has_filters": any([categories, subcategories, search_group_names]),
        },
    )

    # TODO remove this quick fix when item without metadata
    #  (search_group_name etc) will be excluded from vertex semantic retrieval
    if retrieval_model == SimilarOfferModelChoices.semantic and not search_group_names:
        search_group_names = list(set(SearchGroupNameEnum) - {SearchGroupNameEnum.NONE})

    retrieval_payload = build_similar_offer_retrieval_payload(
        user_context=user_context,
        call_id=call_id,
        item_id=reference_item_id,
        categories=categories,
        subcategories=subcategories,
        search_group_names=search_group_names,
    )
    if rrf_semantic_mix:
        semantic_payload = build_similar_offer_retrieval_payload(
            user_context=user_context,
            call_id=call_id,
            item_id=reference_item_id,
            categories=categories,
            subcategories=subcategories,
            search_group_names=search_group_names,
        )
        semantic_payload["size"] = SEMANTIC_RETRIEVAL_SIZE
        coreservation_predictions, semantic_predictions = await asyncio.gather(
            fetch_retrieval_predictions_from_vertex(prediction_payload=retrieval_payload),
            fetch_semantic_retrieval_predictions_from_vertex(prediction_payload=semantic_payload),
        )

        fused_items = reciprocal_rank_fusion(
            semantic_items=semantic_predictions.predictions,
            recommendation_items=coreservation_predictions.predictions,
            semantic_weight=1.5,
            recommendation_weight=1.0,
        )
        both_sources_failed = coreservation_predictions.status == "error" and semantic_predictions.status == "error"
        vertex_raw_predictions = VertexPredictionResult(
            status="error" if both_sources_failed else "success",
            predictions=fused_items,
        )

    elif retrieval_model == SimilarOfferModelChoices.graph:
        vertex_raw_predictions = await fetch_graph_predictions_from_vertex(prediction_payload=retrieval_payload)
    elif retrieval_model == SimilarOfferModelChoices.semantic:
        retrieval_payload["size"] = SEMANTIC_RETRIEVAL_SIZE
        vertex_raw_predictions = await fetch_semantic_retrieval_predictions_from_vertex(
            prediction_payload=retrieval_payload
        )
    else:
        vertex_raw_predictions = await fetch_retrieval_predictions_from_vertex(prediction_payload=retrieval_payload)

    logger.info(
        "📦 Raw candidates retrieved from Vertex AI.",
        extra={"raw_candidate_count": len(vertex_raw_predictions.predictions)},
    )

    # --- 3. Filtering Phase ---
    # Remove already-booked items if the user is authenticated
    if user_context.is_authenticated:
        unbooked_candidate_items = await filter_out_already_booked_items(
            db=db, candidate_items=vertex_raw_predictions.predictions, user_id=user_context.user_id
        )
        logger.info(
            "🚫 Already-booked items filtered out.",
            extra={
                "before_filter": len(vertex_raw_predictions.predictions),
                "after_filter": len(unbooked_candidate_items),
                "filtered_out": len(vertex_raw_predictions.predictions) - len(unbooked_candidate_items),
            },
        )
    else:
        unbooked_candidate_items = vertex_raw_predictions.predictions
        logger.info(
            "⏭️ Skipping already-booked filter: user is not authenticated or not in database.",
            extra={"user_id": effective_user_id},
        )

    return SimilarOfferRetrievalResult(
        call_id=call_id,
        offer_id=offer_id,
        retrieval_model=retrieval_model,
        user_context=user_context,
        unbooked_candidate_items=unbooked_candidate_items,
        categories=categories,
        subcategories=subcategories,
        search_group_names=search_group_names,
        vertex_retrieval_status=vertex_raw_predictions.status,
        rrf_semantic_mix=rrf_semantic_mix,
    )


async def finalize_similar_offers(
    db: AsyncSession,
    retrieval: SimilarOfferRetrievalResult,
    exclude_item_ids: set[str] | None = None,
) -> SimilarOfferResponse:
    """
    Runs stages 3bis-8 of the ``generate_similar_offers`` pipeline: cross-playlist
    deduplication, resolution, ranking, diversification/truncation, fallback and logging.

    Args:
        db: The active asynchronous database session (same one used for the retrieval phase,
            or a fresh one — both work since a single ``AsyncSession`` is only ever used
            sequentially within one playlist's coroutine).
        retrieval: The output of :func:`retrieve_similar_offer_candidates`.
        exclude_item_ids: Optional set of ``item_id`` values to exclude from the
                        candidate pool (e.g. items already used by another playlist on the same page,
                        such as the offer_page_playlists pipeline deduplicating across playlists).
                        Applied before ranking/diversification/truncation so the final list size is
                        not artificially reduced afterward. Not applied to the fallback path (see
                        stage 7): ``generate_playlist_recommendations`` is a rare, legacy code path
                        likely to be replaced/removed, so it is intentionally kept dedup-free.

    Returns:
        SimilarOfferResponse: A structured payload containing the ordered list of similar offer IDs.
    """
    call_id = retrieval.call_id
    offer_id = retrieval.offer_id
    retrieval_model = retrieval.retrieval_model
    user_context = retrieval.user_context
    unbooked_candidate_items = retrieval.unbooked_candidate_items
    categories = retrieval.categories
    subcategories = retrieval.subcategories
    search_group_names = retrieval.search_group_names
    vertex_retrieval_status = retrieval.vertex_retrieval_status
    rrf_semantic_mix = retrieval.rrf_semantic_mix

    call_id_context.set(call_id)

    # --- 3bis. Cross-playlist deduplication ---
    # Remove candidates whose item_id was already used by another playlist on the same page
    # (e.g. the offer_page_playlists pipeline, which generates playlists sequentially and
    # excludes item_ids already shown in a higher-priority playlist).
    if exclude_item_ids:
        candidate_items_before_dedup = len(unbooked_candidate_items)
        unbooked_candidate_items = [item for item in unbooked_candidate_items if item.item_id not in exclude_item_ids]
        logger.info(
            "🧹 Cross-playlist item_id deduplication applied.",
            extra={
                "before_filter": candidate_items_before_dedup,
                "after_filter": len(unbooked_candidate_items),
                "excluded_item_ids_count": len(exclude_item_ids),
            },
        )

    # --- 4. Resolution Phase ---
    # Convert abstract items into actionable offers, keeping only the closest venues for physical items
    resolved_offers = await resolve_closest_venues_from_items(
        db=db, candidate_items=unbooked_candidate_items, user_context=user_context
    )

    logger.info(
        "📍 Offers resolved from items (venue proximity applied).",
        extra={"resolved_offers_count": len(resolved_offers)},
    )

    # --- 5. Ranking Phase ---
    # Re-order the filtered offers using a dedicated scoring model
    if rrf_semantic_mix:
        ranked_offers = sorted(
            resolved_offers, key=lambda offer: offer.item_rank if offer.item_rank is not None else float("inf")
        )
    else:
        ranked_offers = await rank_and_sort_offers_with_vertex(resolved_offers, user_context)

    logger.info(
        "🏆 Offers ranked by Vertex AI scoring model.",
        extra={"ranked_offers_count": len(ranked_offers)},
    )

    # --- 6. Diversification & Truncation Phase ---
    # Shuffle and interleave categories to ensure a diverse final list
    diversified_offers = apply_offer_diversification(ranked_offers, should_shuffle_initial_list=False)

    # Cap the final list to a strict maximum
    final_similar_offers = diversified_offers[:SIMILAR_OFFERS_LIST_MAXIMUM_SIZE]

    logger.info(
        "🎨 Diversification applied — final similar offers list ready.",
        extra={
            "after_diversification": len(diversified_offers),
            "final_list_size": len(final_similar_offers),
        },
    )

    # --- 7. Fallback Phase (coreservation only) ---
    # If the full pipeline produced zero results, delegate entirely to generate_playlist_recommendations.
    # That function handles its own retrieval, ranking, diversification, and logging — no duplication needed.
    # Note: cross-playlist item_id deduplication (exclude_item_ids) intentionally does NOT apply here.
    # This fallback is a rare, legacy code path likely to be replaced/removed, so it is kept simple.
    # This fallback is meant for a genuine absence of similar offers, not for a transient Vertex AI
    # failure: when retrieval fails, vertex_raw_predictions.status is "error" (see VertexAPI), and we
    # must NOT delegate to the playlist pipeline — an honest empty response allows a future retry
    # instead of masking the failure behind unrelated playlist recommendations.
    # Like graph, semantic is excluded from this fallback: it is its own distinct retrieval source
    # and a genuine zero-result case should surface as an empty response, not be masked by the
    # playlist pipeline.
    vertex_retrieval_failed = vertex_retrieval_status == "error"
    is_coreservation_model = retrieval_model == SimilarOfferModelChoices.coreservation
    if is_coreservation_model and len(final_similar_offers) == 0 and not vertex_retrieval_failed:
        logger.warning(
            "⚠️ No similar offers found with coreservation model. Falling back to standard recommendation pipeline.",
            extra={
                "offer_id": offer_id,
                "latitude": user_context.latitude,
                "longitude": user_context.longitude,
                "categories": categories,
                "subcategories": subcategories,
                "search_group_names": search_group_names,
            },
        )
        fallback_params = PlaylistRequestParams(
            categories=categories,
            subcategories=subcategories,
            search_group_names=search_group_names,
        )
        fallback_response = await generate_playlist_recommendations(
            db=db,
            user_id=user_context.user_id,
            latitude=user_context.latitude,
            longitude=user_context.longitude,
            params=fallback_params,
        )

        logger.info(
            "↩️ Fallback to playlist_recommendation pipeline completed.",
            extra={
                "fallback_call_id": fallback_response.params.call_id,
                "fallback_results_count": len(
                    fallback_response.playlist_recommended_offers[:SIMILAR_OFFERS_LIST_MAXIMUM_SIZE]
                ),
            },
        )

        return SimilarOfferResponse(
            results=fallback_response.playlist_recommended_offers[:SIMILAR_OFFERS_LIST_MAXIMUM_SIZE],
            params=RecommendationMetadata(
                reco_origin="recommendation_fallback",
                model_origin=fallback_response.params.model_origin,
                call_id=call_id,
                ab_test=settings.AB_TEST_VARIANT_LABEL,
            ),
        )

    # --- 8. Logging Phase ---
    retrieval_model_to_recommendation_origin: dict[SimilarOfferModelChoices, str] = {
        SimilarOfferModelChoices.coreservation: "similar_offer",
        SimilarOfferModelChoices.graph: "graph",
        SimilarOfferModelChoices.semantic: "semantic",
    }
    retrieval_model_to_model_description: dict[SimilarOfferModelChoices, str] = {
        SimilarOfferModelChoices.coreservation: settings.VERTEX_SIMILAR_OFFER_MODEL_DESCRIPTION,
        SimilarOfferModelChoices.graph: settings.VERTEX_GRAPH_RETRIEVAL_MODEL_DESCRIPTION,
        SimilarOfferModelChoices.semantic: settings.VERTEX_SEMANTIC_RETRIEVAL_MODEL_DESCRIPTION,
    }
    recommendation_origin = retrieval_model_to_recommendation_origin[retrieval_model]
    model_description = retrieval_model_to_model_description[retrieval_model]

    # For the RRF mix, the final order (item_rank/item_score) is determined by reciprocal_rank_fusion,
    # not by the ranking model (Vertex ranking is skipped). These rows must therefore not be used as training
    # data for the ranking model: ml_reco__ranking_endpoint_training excludes
    # reco_origin_request_type = "cinema", so the tracked reco_origin is forced to "cinema".
    # The API response keeps the real recommendation_origin.
    tracking_reco_origin = "cinema" if rrf_semantic_mix else recommendation_origin

    log_past_offer_context_to_sink(
        user_context=user_context,
        final_playlist=final_similar_offers,
        params=None,
        call_id=call_id,
        reco_origin=tracking_reco_origin,
        context_name="similar_offer",
        model_description=model_description,
        input_offer_id=offer_id,
    )

    return SimilarOfferResponse(
        results=[offer.offer_id for offer in final_similar_offers],
        params=RecommendationMetadata(
            reco_origin=recommendation_origin,
            model_origin=settings.SIMILAR_OFFER_MODEL_CONTEXT,
            call_id=call_id,
            ab_test=settings.AB_TEST_VARIANT_LABEL,
        ),
    )


async def generate_similar_offers(  # noqa: PLR0913
    db: AsyncSession,
    offer_id: str,
    retrieval_model: SimilarOfferModelChoices = SimilarOfferModelChoices.coreservation,
    user_id: str | None = None,
    categories: list[CategoryEnum] | None = None,
    subcategories: list[SubcategoryEnum] | None = None,
    search_group_names: list[SearchGroupNameEnum] | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    *,
    rrf_semantic_mix: bool = False,
    exclude_item_ids: set[str] | None = None,
) -> SimilarOfferResponse:
    """
    Orchestrates the pipeline to generate a list of offers similar to a given offer.

    This function is specifically designed for the "similar offers" use case, where the input is a single
    offer ID rather than a user ID. It follows a similar flow to the main recommendation pipeline but is
    optimized for item-to-item similarity rather than personalized user recommendations.

    This is a thin wrapper chaining :func:`retrieve_similar_offer_candidates` (stages 1-3) and
    :func:`finalize_similar_offers` (stages 3bis-8) sequentially. Callers that need to overlap the
    retrieval phase of one playlist with the full pipeline of another (e.g. the offer_page_playlists
    pipeline, for partial parallelization while still deduplicating cross-playlist item_ids) should call
    those two functions directly instead — see ``pipeline_offer_page_playlists.generate_offer_page_playlists``.

    Pipeline Stages:
    1. Context Building: Builds a minimal context based on the input offer and optional user/location data.
    2. Retrieval: Calls Vertex AI to fetch candidate offers that are similar to the input offer,
     applying any provided filters.
    3. Filtering: Removes already-booked items if a user_id is provided.
    4. Resolution: Maps ML items to actual offers, resolving spatial proximity if location data is provided.
    5. Ranking: Re-orders the resolved offers using a dedicated Vertex AI scoring model.
    6. Diversification & Truncation: Shuffles and interleaves categories, then caps the list to a maximum size.
    7. Fallback (coreservation only): If the pipeline produces zero results, delegates entirely to
     generate_playlist_recommendations, preserving the original category filters.
    8. Logging: Pushes the context and results to storage for future analysis.

    Args:
        db (AsyncSession): The active asynchronous database session.
        offer_id (str): The unique identifier of the offer to find similarities for.
        user_id (str | None): Optional user ID for personalized filtering (e.g., excluding booked items).
        categories (list[CategoryEnum] | None): Optional list of categories to filter the similar offers.
        subcategories (list[SubcategoryEnum] | None): Optional list of subcategories to filter the similar offers.
        search_group_names (list[SearchGroupNameEnum] | None):
                        Optional list of search group names to filter the similar offers.
        latitude (float | None): The user's current latitude (if geolocated).
        longitude (float | None): The user's current longitude (if geolocated).
        retrieval_model (SimilarOfferModelChoices):
                        The retrieval model to use for similar offers (coreservation or graph).
        exclude_item_ids (set[str] | None): Optional set of ``item_id`` values to exclude from the
                        candidate pool (e.g. items already used by another playlist on the same page,
                        such as the offer_page_playlists pipeline deduplicating across playlists).
                        Applied before ranking/diversification/truncation so the final list size is
                        not artificially reduced afterward. Not applied to the fallback path (see
                        stage 7): ``generate_playlist_recommendations`` is a rare, legacy code path
                        likely to be replaced/removed, so it is intentionally kept dedup-free.
    Returns:
        SimilarOfferResponse: A structured payload containing the ordered list of similar offer IDs.
    """
    retrieval = await retrieve_similar_offer_candidates(
        db=db,
        offer_id=offer_id,
        retrieval_model=retrieval_model,
        user_id=user_id,
        categories=categories,
        subcategories=subcategories,
        search_group_names=search_group_names,
        latitude=latitude,
        longitude=longitude,
        rrf_semantic_mix=rrf_semantic_mix,
    )
    return await finalize_similar_offers(db=db, retrieval=retrieval, exclude_item_ids=exclude_item_ids)

import pytest

from controllers.pipeline_similar_offer import SIMILAR_OFFERS_LIST_MAXIMUM_SIZE
from controllers.pipeline_similar_offer import generate_similar_offers
from core.user_context import GeoLocationSource
from schemas.categories import SearchGroupNameEnum
from schemas.enriched_offer import EnrichedRecommendableOffer
from schemas.playlist_recommendation import RecommendationMetadata
from schemas.playlist_recommendation import RecommendationResponse
from schemas.similar_offer import SimilarOfferModelChoices
from schemas.similar_offer import SimilarOfferResponse
from schemas.vertex_prediction_item import ItemOrigin

from tests.factories.models import EnrichedUserFactory
from tests.factories.models import NonRecommendableItemsFactory
from tests.factories.models import RecommendableOffersFactory
from tests.factories.schemas import RecommendableItemFactory
from tests.factories.schemas import VertexPredictionResultFactory


PARIS_LATITUDE = 48.8566
PARIS_LONGITUDE = 2.3522


def _make_enriched_offer(
    offer_id: str,
    search_group_name: str = "LIVRES",
    item_score: float = 1.0,
) -> EnrichedRecommendableOffer:
    return EnrichedRecommendableOffer(
        offer_id=offer_id,
        item_id=f"item-{offer_id}",
        offer_creation_date=None,
        stock_beginning_date=None,
        is_geolocated=False,
        venue_latitude=None,
        venue_longitude=None,
        offer_user_distance=None,
        item_score=item_score,
        item_rank=1,
        item_origin=ItemOrigin.TOPS,
        retrieval_vector_column=None,
        semantic_emb_mean=None,
        stock_price=0.0,
        category="LIVRES_PAPIER",
        subcategory_id="LIVRE_PAPIER",
        search_group_name=search_group_name,
        booking_number=0,
        booking_number_last_7_days=0,
        booking_number_last_14_days=0,
        booking_number_last_28_days=0,
    )


@pytest.mark.asyncio
async def test_similar_offer_returns_successful_response(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies the nominal end-to-end behaviour for a similar offer request.

    20 single-venue physical items located next to the reference offer venue are returned
    by the Vertex retrieval mock (the venue location is used as geolocation fallback).
    The pipeline must produce a non-empty, size-bounded result list.
    """
    reference_offer = await RecommendableOffersFactory.create_async(
        offer_id="offer-ref", item_id="item-ref", venue_latitude=48.8566, venue_longitude=2.3522
    )

    physical_items = [
        RecommendableItemFactory.build(
            item_id=f"item-{i}",
            example_offer_id=str(i),
            is_geolocated=True,
            total_offers=1,
            example_venue_latitude=48.8566,
            example_venue_longitude=2.3522,
        )
        for i in range(20)
    ]

    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=physical_items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
    )

    assert isinstance(response, SimilarOfferResponse)
    assert len(response.results) <= SIMILAR_OFFERS_LIST_MAXIMUM_SIZE
    assert len(response.results) > 0
    assert response.params.reco_origin == "similar_offer"


@pytest.mark.asyncio
async def test_similar_offer_handles_unknown_offer_id(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies the pipeline handles a reference offer that does not exist in the database.

    When the offer_id is not found the pipeline logs a warning but must still
    call Vertex and return a valid (possibly empty) response without raising.
    """
    digital_items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]

    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=digital_items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id="non-existent-offer-id",
    )

    assert response.params.reco_origin == "similar_offer"
    assert isinstance(response, SimilarOfferResponse)


@pytest.mark.asyncio
async def test_similar_offer_filters_out_already_booked_items(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that already-booked items are excluded when an authenticated user_id is provided.

    Setup:
    - Vertex returns three items: item-A, item-B, item-C.
    - item-A is persisted in NonRecommendableItems for the authenticated user.

    Expected behaviour:
    - item-A must be absent from the candidates forwarded to resolve_closest_venues_from_items.
    - Only offer-B and offer-C appear in the final results.
    """
    user = await EnrichedUserFactory.create_warm()
    user_id = str(user.user_id)
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    item_a = RecommendableItemFactory.build(item_id="item-A", is_geolocated=False, total_offers=1)
    item_b = RecommendableItemFactory.build(item_id="item-B", is_geolocated=False, total_offers=1)
    item_c = RecommendableItemFactory.build(item_id="item-C", is_geolocated=False, total_offers=1)

    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=[item_a, item_b, item_c])

    await NonRecommendableItemsFactory.create_async(user_id=user_id, item_id="item-A")

    offer_b = _make_enriched_offer("offer-B")
    offer_c = _make_enriched_offer("offer-C")

    mock_resolve = mocker.patch(
        "controllers.pipeline_similar_offer.resolve_closest_venues_from_items",
        new_callable=mocker.AsyncMock,
        return_value=[offer_b, offer_c],
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        user_id=user_id,
    )

    call_args = mock_resolve.call_args
    resolved_item_ids = [
        item.item_id
        for item in (call_args.kwargs.get("candidate_items") or call_args[1].get("candidate_items") or call_args[0][1])
    ]

    assert "item-A" not in resolved_item_ids
    assert "item-B" in resolved_item_ids
    assert "item-C" in resolved_item_ids

    assert "offer-B" in response.results
    assert "offer-C" in response.results
    assert response.params.reco_origin == "similar_offer"


@pytest.mark.asyncio
async def test_similar_offer_skips_booked_filter_for_unauthenticated_user(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that the booked-item filter is skipped when no user_id is provided.

    filter_out_already_booked_items must NOT be called for unauthenticated requests
    since there is no user history to query.
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers

    mock_filter = mocker.patch(
        "controllers.pipeline_similar_offer.filter_out_already_booked_items",
        new_callable=mocker.AsyncMock,
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        user_id=None,
    )

    mock_filter.assert_not_called()


@pytest.mark.asyncio
async def test_similar_offer_falls_back_to_offer_location_when_user_has_no_gps(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that the pipeline uses the reference offer's venue coordinates when
    the user provides no GPS data but the offer has a known location.

    The user_context passed to resolve_closest_venues_from_items must carry the
    offer's venue coordinates as the effective user location.
    """
    reference_offer = await RecommendableOffersFactory.create_async(
        offer_id="offer-geo",
        item_id="item-geo",
        venue_latitude=48.8566,
        venue_longitude=2.3522,
    )

    items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers

    mock_resolve = mocker.patch(
        "controllers.pipeline_similar_offer.resolve_closest_venues_from_items",
        new_callable=mocker.AsyncMock,
        return_value=[],
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        latitude=None,
        longitude=None,
    )

    call_args = mock_resolve.call_args
    user_context = call_args.kwargs.get("user_context") or call_args[1].get("user_context") or call_args[0][2]

    assert user_context.latitude == PARIS_LATITUDE
    assert user_context.longitude == PARIS_LONGITUDE


@pytest.mark.asyncio
async def test_similar_offer_caps_results_at_maximum_size(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that the pipeline never returns more than SIMILAR_OFFERS_LIST_MAXIMUM_SIZE results.
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    many_offers = [_make_enriched_offer(f"offer-{i}") for i in range(50)]

    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=[])
    mocker.patch(
        "controllers.pipeline_similar_offer.resolve_closest_venues_from_items",
        new_callable=mocker.AsyncMock,
        return_value=many_offers,
    )
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
    )

    assert response.params.reco_origin == "similar_offer"
    assert len(response.results) <= SIMILAR_OFFERS_LIST_MAXIMUM_SIZE


@pytest.mark.asyncio
async def test_similar_offer_uses_graph_retrieval_when_model_is_graph(
    db_session,
    mock_vertex_ranking,
    mocker,
):
    """When retrieval_model=graph, the graph retrieval client must be used."""
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    graph_items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    mock_graph_fetch = mocker.patch(
        "controllers.pipeline_similar_offer.fetch_graph_predictions_from_vertex",
        new_callable=mocker.AsyncMock,
        return_value=VertexPredictionResultFactory.build(predictions=graph_items),
    )
    mock_standard_fetch = mocker.patch(
        "controllers.pipeline_similar_offer.fetch_retrieval_predictions_from_vertex",
        new_callable=mocker.AsyncMock,
    )
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        retrieval_model=SimilarOfferModelChoices.graph,
    )

    assert response.params.reco_origin == "graph"
    mock_graph_fetch.assert_called_once()
    mock_standard_fetch.assert_not_called()


@pytest.mark.asyncio
async def test_similar_offer_falls_back_to_playlist_recommendation_pipeline_when_coreservation_returns_no_results(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies the coreservation fallback: when the full similar-offer pipeline produces
    zero results, generate_playlist_recommendations is called and its output is returned
    with reco_origin='recommendation_fallback' and the model_origin from the fallback response.

    Setup:
    - Vertex retrieval returns no predictions → the pipeline naturally produces zero results.
    - generate_playlist_recommendations is mocked to return a predictable RecommendationResponse.

    Expected behaviour:
    - generate_playlist_recommendations is called exactly once.
    - The response results match the fallback offer IDs.
    - reco_origin is overridden to 'recommendation_fallback'.
    - model_origin reflects the playlist recommendation model (not the similar-offer model).
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    # Force the similar-offer pipeline to produce zero *legitimate* results (Vertex succeeded, no candidates).
    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=[], status="success")

    # Prepare a predictable fallback response
    fallback_offer_ids = ["fallback-offer-1", "fallback-offer-2", "fallback-offer-3"]
    fallback_model_origin = "playlist-recommendation-model"
    mock_generate_playlist = mocker.patch(
        "controllers.pipeline_similar_offer.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
        return_value=RecommendationResponse(
            playlist_recommended_offers=fallback_offer_ids,
            params=RecommendationMetadata(
                reco_origin="algo",
                model_origin=fallback_model_origin,
                call_id="fallback-call-id",
            ),
        ),
    )

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
    )

    mock_generate_playlist.assert_called_once()
    assert response.params.reco_origin == "recommendation_fallback"
    assert response.params.model_origin == fallback_model_origin
    assert response.results == fallback_offer_ids


@pytest.mark.asyncio
async def test_similar_offer_does_not_fall_back_when_vertex_retrieval_fails(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that a Vertex retrieval failure (status='error') does NOT trigger the
    playlist fallback, even though it also produces zero results.

    The fallback exists to handle a genuine absence of similar offers (Vertex
    responded with status='success' and 0 candidates), not to absorb an infra
    failure. On failure the pipeline must return an honest empty response so the
    caller can retry, instead of masking it with unrelated playlist recommendations.

    Setup:
    - Vertex retrieval returns status='error' with no predictions (as VertexAPI does
      when it swallows an exception, see vertex_api.py fetch_retrieval_predictions).

    Expected behaviour:
    - generate_playlist_recommendations is never called.
    - reco_origin remains 'similar_offer' (not 'recommendation_fallback').
    - results is an empty list.
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=[], status="error")

    mock_generate_playlist = mocker.patch(
        "controllers.pipeline_similar_offer.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
    )

    mock_generate_playlist.assert_not_called()
    assert response.params.reco_origin == "similar_offer"
    assert response.results == []


# ---------------------------------------------------------------------------
# LIVRES/MUSIQUE no-coreservation-fallback rule (DE-4897)
# ---------------------------------------------------------------------------
#
# Two independent short-circuits share the same `has_no_fallback_search_group` flag:
#   A) The reference offer is not found in the database (early return, before any
#      Vertex call) — tested via offer_id="non-existent-offer-id".
#   B) The reference offer exists but the full pipeline naturally produced zero
#      results (inside the "Fallback Phase") — tested via empty Vertex predictions.
#
# The flag must be True only when `search_group_names` is scoped to *exactly one*
# of LIVRES/MUSIQUE, and False for every other shape (None, empty, both combined,
# or part of a larger cross-category list).


@pytest.mark.asyncio
@pytest.mark.parametrize("no_fallback_search_group", [SearchGroupNameEnum.LIVRES, SearchGroupNameEnum.MUSIQUE])
async def test_similar_offer_suppresses_fallback_when_offer_not_found_and_search_group_is_livres_or_musique_only(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
    no_fallback_search_group,
):
    """
    Verifies short-circuit (A): when the reference offer is not found AND the search
    is scoped to exactly one of ['LIVRES'] / ['MUSIQUE'], the pipeline returns an
    empty list immediately, without ever calling Vertex AI.
    """
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id="non-existent-offer-id",
        search_group_names=[no_fallback_search_group],
    )

    mock_vertex_retrieval[1].assert_not_called()
    assert response.results == []
    assert response.params.reco_origin == "similar_offer"


@pytest.mark.asyncio
async def test_similar_offer_does_not_suppress_fallback_when_offer_not_found_and_search_groups_combine_livres_and_musique(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that combining LIVRES and MUSIQUE in the same search does NOT suppress
    the fallback: the pipeline must still proceed to call Vertex AI (as it does for
    any other offer-not-found case), instead of short-circuiting to an empty list.
    """
    digital_items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=digital_items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    await generate_similar_offers(
        db=db_session,
        offer_id="non-existent-offer-id",
        search_group_names=[SearchGroupNameEnum.LIVRES, SearchGroupNameEnum.MUSIQUE],
    )

    mock_vertex_retrieval[1].assert_called_once()


@pytest.mark.asyncio
async def test_similar_offer_does_not_suppress_fallback_when_offer_not_found_and_search_groups_span_other_categories(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that a cross-category search including LIVRES among several other
    categories (e.g. CINEMA's "other categories" playlist) does NOT suppress the
    fallback: the pipeline must still proceed to call Vertex AI.
    """
    digital_items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=digital_items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    await generate_similar_offers(
        db=db_session,
        offer_id="non-existent-offer-id",
        search_group_names=[
            SearchGroupNameEnum.CINEMA,
            SearchGroupNameEnum.LIVRES,
            SearchGroupNameEnum.MUSIQUE,
            SearchGroupNameEnum.SPECTACLES,
        ],
    )

    mock_vertex_retrieval[1].assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("no_fallback_search_group", [SearchGroupNameEnum.LIVRES, SearchGroupNameEnum.MUSIQUE])
async def test_similar_offer_suppresses_recommendation_fallback_for_livres_or_musique_only_search_group(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
    no_fallback_search_group,
):
    """
    Verifies short-circuit (B): when the reference offer exists but the full pipeline
    naturally produces zero results, and the search is scoped to exactly one of
    LIVRES/MUSIQUE, the pipeline returns an empty list WITHOUT delegating to
    generate_playlist_recommendations.
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=[], status="success")
    mock_generate_playlist = mocker.patch(
        "controllers.pipeline_similar_offer.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        search_group_names=[no_fallback_search_group],
    )

    mock_generate_playlist.assert_not_called()
    assert response.results == []
    assert response.params.reco_origin == "recommendation_fallback"


@pytest.mark.asyncio
async def test_similar_offer_does_not_suppress_recommendation_fallback_when_search_groups_combine_livres_and_musique(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that combining LIVRES and MUSIQUE does NOT suppress the recommendation
    fallback: generate_playlist_recommendations must still be called and its output
    returned, exactly like the standard (no-filter) fallback case.
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=[], status="success")

    fallback_offer_ids = ["fallback-offer-1", "fallback-offer-2"]
    mock_generate_playlist = mocker.patch(
        "controllers.pipeline_similar_offer.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
        return_value=RecommendationResponse(
            playlist_recommended_offers=fallback_offer_ids,
            params=RecommendationMetadata(
                reco_origin="algo",
                model_origin="playlist-recommendation-model",
                call_id="fallback-call-id",
            ),
        ),
    )

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        search_group_names=[SearchGroupNameEnum.LIVRES, SearchGroupNameEnum.MUSIQUE],
    )

    mock_generate_playlist.assert_called_once()
    assert response.results == fallback_offer_ids
    assert response.params.reco_origin == "recommendation_fallback"


@pytest.mark.asyncio
async def test_similar_offer_does_not_suppress_recommendation_fallback_for_cross_category_search_groups(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that a cross-category search including LIVRES/MUSIQUE among several
    other categories (e.g. CINEMA's "other categories" playlist) does NOT suppress
    the recommendation fallback.
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=[], status="success")

    fallback_offer_ids = ["fallback-offer-1", "fallback-offer-2"]
    mock_generate_playlist = mocker.patch(
        "controllers.pipeline_similar_offer.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
        return_value=RecommendationResponse(
            playlist_recommended_offers=fallback_offer_ids,
            params=RecommendationMetadata(
                reco_origin="algo",
                model_origin="playlist-recommendation-model",
                call_id="fallback-call-id",
            ),
        ),
    )

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        search_group_names=[
            SearchGroupNameEnum.CINEMA,
            SearchGroupNameEnum.LIVRES,
            SearchGroupNameEnum.MUSIQUE,
            SearchGroupNameEnum.SPECTACLES,
        ],
    )

    mock_generate_playlist.assert_called_once()
    assert response.results == fallback_offer_ids
    assert response.params.reco_origin == "recommendation_fallback"


@pytest.mark.asyncio
async def test_similar_offer_does_not_fall_back_when_retrieval_model_is_graph(
    db_session,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that the fallback is NOT triggered for the graph retrieval model,
    even when offer resolution produces zero results.

    The fallback is a coreservation-only safety net (mirroring v1 behaviour).
    A graph request where resolution returns no offers must return an empty list
    without delegating to generate_playlist_recommendations.

    Setup:
    - The graph retrieval returns candidate items.
    - resolve_closest_venues_from_items returns an empty list (zero resolved offers).

    Expected behaviour:
    - generate_playlist_recommendations is never called.
    - reco_origin remains 'graph'.
    - results is an empty list.
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    graph_items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    mocker.patch(
        "controllers.pipeline_similar_offer.fetch_graph_predictions_from_vertex",
        new_callable=mocker.AsyncMock,
        return_value=VertexPredictionResultFactory.build(predictions=graph_items),
    )
    # Resolution returns nothing → final_similar_offers will be empty
    mocker.patch(
        "controllers.pipeline_similar_offer.resolve_closest_venues_from_items",
        new_callable=mocker.AsyncMock,
        return_value=[],
    )
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers
    mock_generate_playlist = mocker.patch(
        "controllers.pipeline_similar_offer.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        retrieval_model=SimilarOfferModelChoices.graph,
    )

    mock_generate_playlist.assert_not_called()
    assert response.params.reco_origin == "graph"
    assert response.results == []


@pytest.mark.asyncio
async def test_similar_offer_uses_semantic_retrieval_when_model_is_semantic(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """When retrieval_model=semantic, the semantic retrieval client must be used exclusively."""
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    semantic_items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    _, mock_standard_fetch, mock_graph_fetch, mock_semantic_fetch = mock_vertex_retrieval
    mock_semantic_fetch.return_value = VertexPredictionResultFactory.build(predictions=semantic_items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        retrieval_model=SimilarOfferModelChoices.semantic,
    )

    assert response.params.reco_origin == "semantic"
    mock_semantic_fetch.assert_called_once()
    mock_standard_fetch.assert_not_called()
    mock_graph_fetch.assert_not_called()


@pytest.mark.asyncio
async def test_similar_offer_does_not_fall_back_when_retrieval_model_is_semantic(
    db_session,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that the fallback is NOT triggered for the semantic retrieval model,
    even when it produces zero results, mirroring the graph retrieval behaviour.
    """
    reference_offer = await RecommendableOffersFactory.create_async(offer_id="offer-ref", item_id="item-ref")

    mocker.patch(
        "controllers.pipeline_similar_offer.fetch_semantic_retrieval_predictions_from_vertex",
        new_callable=mocker.AsyncMock,
        return_value=VertexPredictionResultFactory.build(predictions=[], status="success"),
    )
    mock_generate_playlist = mocker.patch(
        "controllers.pipeline_similar_offer.generate_playlist_recommendations",
        new_callable=mocker.AsyncMock,
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    response = await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        retrieval_model=SimilarOfferModelChoices.semantic,
    )

    mock_generate_playlist.assert_not_called()
    assert response.params.reco_origin == "semantic"
    assert response.results == []


@pytest.mark.asyncio
async def test_similar_offer_uses_subscription_centroid_when_gps_missing(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that the pipeline falls back to the user's subscription department centroid
    when no GPS coordinates are provided, and that geolocation_source is set accordingly.

    The subscription fallback takes priority over the offer's venue location.

    Setup:
    - The user has user_subscription_latitude and user_subscription_longitude set.
    - The reference offer also has a venue location (lower-priority fallback).
    - No GPS coordinates are passed.

    Expected behaviour:
    - user_context forwarded to resolve_closest_venues_from_items uses the
      subscription centroid, NOT the offer venue.
    - user_context.geolocation_source is "subscription_department".
    """
    bordeaux_lat, bordeaux_lon = 44.84, -0.58  # approximate Gironde department centroid
    marseille_lat, marseille_lon = 43.30, 5.37

    user = await EnrichedUserFactory.create_warm(
        user_subscription_latitude=bordeaux_lat,
        user_subscription_longitude=bordeaux_lon,
    )
    reference_offer = await RecommendableOffersFactory.create_async(
        offer_id="offer-ref",
        item_id="item-ref",
        venue_latitude=marseille_lat,
        venue_longitude=marseille_lon,
    )

    items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers

    mock_resolve = mocker.patch(
        "controllers.pipeline_similar_offer.resolve_closest_venues_from_items",
        new_callable=mocker.AsyncMock,
        return_value=[],
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        user_id=str(user.user_id),
        latitude=None,
        longitude=None,
    )

    call_args = mock_resolve.call_args
    user_context = call_args.kwargs.get("user_context") or call_args[1].get("user_context") or call_args[0][2]

    assert user_context.latitude == bordeaux_lat
    assert user_context.longitude == bordeaux_lon
    assert user_context.geolocation_source == "subscription_department", (
        "Subscription centroid must take priority over offer venue when GPS is absent."
    )


@pytest.mark.asyncio
async def test_similar_offer_sets_geolocation_source_offer_venue_when_no_user_and_no_gps(
    db_session,
    mock_vertex_retrieval,
    mock_vertex_ranking,
    mocker,
):
    """
    Verifies that geolocation_source is set to 'offer_venue' when neither a user
    (with subscription coords) nor GPS coordinates are available, but the reference
    offer has a known venue location.

    Expected behaviour:
    - user_context.geolocation_source is "offer_venue".
    - user_context carries the offer's venue coordinates as the effective location.
    """
    offer_lat, offer_lon = PARIS_LATITUDE, PARIS_LONGITUDE

    reference_offer = await RecommendableOffersFactory.create_async(
        offer_id="offer-with-venue",
        item_id="item-with-venue",
        venue_latitude=offer_lat,
        venue_longitude=offer_lon,
    )

    items = [RecommendableItemFactory.build(is_geolocated=False, total_offers=1) for _ in range(5)]
    mock_vertex_retrieval[1].return_value = VertexPredictionResultFactory.build(predictions=items)
    mock_vertex_ranking[1].side_effect = lambda offers, _ctx: offers

    mock_resolve = mocker.patch(
        "controllers.pipeline_similar_offer.resolve_closest_venues_from_items",
        new_callable=mocker.AsyncMock,
        return_value=[],
    )
    mocker.patch("controllers.pipeline_similar_offer.log_past_offer_context_to_sink")

    await generate_similar_offers(
        db=db_session,
        offer_id=reference_offer.offer_id,
        user_id=None,
        latitude=None,
        longitude=None,
    )

    call_args = mock_resolve.call_args
    user_context = call_args.kwargs.get("user_context") or call_args[1].get("user_context") or call_args[0][2]

    assert user_context.latitude == offer_lat
    assert user_context.longitude == offer_lon
    assert user_context.geolocation_source == GeoLocationSource.OFFER_VENUE.value, (
        "geolocation_source must be 'offer_venue' when GPS and subscription coords are both absent."
    )

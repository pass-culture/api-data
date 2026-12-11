# Offer Page Playlists (`/offer_page_playlists/{offer_id}`)

This endpoint returns all recommendation playlists to display on an offer detail page in a single round-trip.

The recommendation API resolves the offer's category (`search_group_name`) directly from the `offer_metadata_mv` database table.
If the offer is not found in the database (e.g., created after the latest daily database sync), the endpoint returns HTTP 404 Not Found.

## Playlist Composition Rules

### Books (`LIVRES`) and Music (`MUSIQUE`)

Two same-type playlists with different retrieval models:

| Order | Title | Retrieval model | Scope | Analytics type (`analytics_playlist_type`) |
| --- | --- | --- | --- | --- |
| 1 | "Les fans aiment aussi" | Coreservation | Same category | `sameCategorySimilarOffersTwoTower` |
| 2 | "Dans la même catégorie" | Graph | Same category | `sameCategorySimilarOffersGraph` |

### All other categories

One same-type playlist and one cross-type playlist:

| Order | Title | Retrieval model | Scope | Analytics type (`analytics_playlist_type`) |
| --- | --- | --- | --- | --- |
| 1 | "Les fans aiment aussi" | Coreservation | Same category | `sameCategorySimilarOffersTwoTower` |
| 2 | "Ça peut aussi te plaire" | Coreservation | All other categories | `otherCategoriesSimilarOffersTwoTower` |

> 🧪 **CINEMA only**: for `CINEMA` offers, the 1st playlist ("Les fans aiment aussi") mixes coreservation and
> semantic retrievals ranked with RRF, over **all categories** (except `NONE`) to allow cross-category
> recommendations (e.g. a WW2 movie → other WW2 movies and books on the same topic). It carries the analytics type
> `allCategoriesSimilarOffersTwoTowerSemanticRrf`. The 2nd playlist ("Ça peut aussi te plaire") is unchanged.

## Legacy analytics mapping (`analytics_playlist_type`)

Each playlist item exposed by the API carries an `analytics_playlist_type` value (`AnalyticsPlaylistTypeEnum`, `src/schemas/offer_page_playlists.py`), encoding both the playlist scope (same/other category) and the retrieval model ("two tower" i.e. coreservation, or graph):

- `sameCategorySimilarOffersTwoTower`: same-category playlist retrieved with the "two tower" (coreservation) model.
- `sameCategorySimilarOffersGraph`: same-category playlist retrieved with the graph model.
- `otherCategoriesSimilarOffersTwoTower`: cross-category playlist retrieved with the "two tower" (coreservation) model.
- `allCategoriesSimilarOffersTwoTowerSemanticRrf`: cross-category playlist (all categories except `NONE`) mixing coreservation and semantic retrievals, ranked with RRF (CINEMA only).

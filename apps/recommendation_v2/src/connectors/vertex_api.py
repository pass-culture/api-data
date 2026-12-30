import traceback
from collections.abc import Mapping

from fastapi import HTTPException
from pydantic import BaseModel

from config import settings
from schemas.slot_allocation import SlotPolicyPrediction
from schemas.slot_allocation import SlotPolicyRequest
from schemas.vertex_prediction_item import ItemOrigin
from schemas.vertex_prediction_item import RecommendableItem
from services.logger import logger
from services.vertex import VertexService


class VertexPredictionResult(BaseModel):
    """Encapsulates the parsed response from the Retrieval Vertex Model."""

    status: str
    predictions: list[RecommendableItem] = []
    model_version: str = "unknown"
    model_display_name: str = "unknown"


class RankingPrediction(BaseModel):
    """Encapsulates a single scored offer returned by the Ranking Vertex Model."""

    offer_id: str
    score: float


class RankingResult(BaseModel):
    """Encapsulates the full response from the Ranking Vertex Model, including model provenance."""

    predictions: list[RankingPrediction]
    model_name: str = "unknown"
    model_version: str = "unknown"


class VertexAPI:
    """
    Business-level API wrapper for Vertex AI models.

    This class acts as an adapter. It delegates the low-level network and
    gRPC communication to the `VertexService` and focuses strictly on validating
    and parsing the raw Protobuf responses into typed Pydantic business models.

    Architecture Context:
    -------------------
    +----------------+       +-------------------+       +--------------------+
    |   Core Logic   | ----> |     VertexAPI     | ----> |   VertexService    |
    | (retrieval.py) | <---- | (Pydantic Models) | <---- | (Raw gRPC/Protobuf)|
    +----------------+       +-------------------+       +--------------------+

    Example:
        vertex_api = VertexAPI(endpoint_name="my-endpoint")
        predictions = await vertex_api.fetch_ranking_predictions(feature_payloads=[...])
    """

    def __init__(self, endpoint_name: str, location: str = "europe-west1"):
        self.endpoint_name = endpoint_name
        self.vertex_infrastructure_service = VertexService(endpoint_name=endpoint_name, location=location)

    async def fetch_slot_allocation(self, request: SlotPolicyRequest) -> SlotPolicyPrediction:
        """Use the existing transport without hiding failures from the fallback policy."""
        context = request.context_snapshot.model_dump(mode="json")
        # data-gcp's serving adapter accepts exactly these two keys.
        instance = {"context_snapshot": context, "eligible_arms": context["eligible_arms"]}
        response = await self.vertex_infrastructure_service.execute_grpc_prediction([instance])
        if len(response.predictions) != 1:
            raise ValueError("Slot policy must return exactly one prediction")
        raw_prediction = response.predictions[0]
        if not isinstance(raw_prediction, Mapping):
            raise ValueError("Slot policy prediction must be an object")
        prediction = dict(raw_prediction)
        if isinstance(prediction.get("selection_probabilities"), Mapping):
            prediction["selection_probabilities"] = dict(prediction["selection_probabilities"])
        return SlotPolicyPrediction.model_validate(prediction)

    def get_item_origin(self, model_type: str) -> ItemOrigin:
        """Deduce item_origin from model_type and the current endpoint.

        If this instance targets the graph endpoint and the model did not fall back
        to 'tops', the origin is GRAPH. Otherwise the standard mapping applies.

        Args:
            model_type (str): The model type from the feature payload
                              (e.g. 'recommendation', 'similar_offer', 'tops').

        Returns:
            ItemOrigin: The corresponding item_origin enum value.
        """
        model_type_to_item_origin: dict[str, ItemOrigin] = {
            "recommendation": ItemOrigin.USER_BASED,
            "similar_offer": ItemOrigin.USER_BASED,
            "tops": ItemOrigin.TOPS,
        }

        if model_type not in model_type_to_item_origin:
            logger.error(
                "Unknown model type",
                extra={"unknown_model_type": model_type, "allowed_model_types": model_type_to_item_origin.keys()},
            )
            raise ValueError(
                f"Unknown model_type '{model_type}'. Expected one of: {list(model_type_to_item_origin.keys())}"
            )

        item_origin = model_type_to_item_origin[model_type]

        # If this is the graph endpoint and the model did not fall back to tops,
        # override item_origin to reflect the graph provenance.
        is_graph_endpoint = self.endpoint_name == settings.VERTEX_GRAPH_ENDPOINT_NAME
        if is_graph_endpoint and item_origin != ItemOrigin.TOPS:
            return ItemOrigin.GRAPH

        is_semantic_endpoint = self.endpoint_name == settings.VERTEX_SEMANTIC_ENDPOINT_NAME
        if is_semantic_endpoint and item_origin != ItemOrigin.TOPS:
            return ItemOrigin.SEMANTIC

        return item_origin

    async def fetch_retrieval_predictions(self, feature_payloads: list[dict]) -> VertexPredictionResult:
        """
        Calls the Retrieval model to get a massive list of candidate items.
        This endpoint returns a rich dictionary for each predicted item, which is
        parsed into strictly typed Pydantic models (RecommendableItem) for downstream safety.

        Args:
            feature_payloads (list[dict]): The search context and user constraints.

        Returns:
            VertexPredictionResult: The standardized wrapper containing the list of items.
        """
        try:
            # --- 1. Execute Network Call via Infrastructure Service ---
            response = await self.vertex_infrastructure_service.execute_grpc_prediction(feature_payloads)

            # --- 2. Parse Protobuf Response into Pydantic Models ---
            model_type = feature_payloads[0]["model_type"]
            item_origin = self.get_item_origin(model_type)
            retrieval_vector_column = feature_payloads[0].get("vector_column_name", None)

            retrieval_model_name = self.endpoint_name
            retrieval_model_version = await self.vertex_infrastructure_service.get_deployed_model_display_name(
                self.endpoint_name
            )

            parsed_predictions = []
            for raw_prediction in response.predictions:
                parsed_item = RecommendableItem(
                    item_id=raw_prediction["item_id"],
                    item_rank=raw_prediction["idx"],
                    item_score=raw_prediction.get("_distance", None),
                    item_origin=item_origin,
                    retrieval_vector_column=retrieval_vector_column,
                    retrieval_model_name=retrieval_model_name,
                    retrieval_model_version=retrieval_model_version,
                    semantic_emb_mean=raw_prediction.get("semantic_emb_mean", None),
                    is_geolocated=bool(raw_prediction["is_geolocated"]),
                    booking_number=raw_prediction["booking_number"],
                    booking_number_last_7_days=raw_prediction["booking_number_last_7_days"],
                    booking_number_last_14_days=raw_prediction["booking_number_last_14_days"],
                    booking_number_last_28_days=raw_prediction["booking_number_last_28_days"],
                    stock_price=raw_prediction["stock_price"],
                    category=raw_prediction["category"],
                    subcategory_id=raw_prediction["subcategory_id"],
                    search_group_name=raw_prediction["search_group_name"],
                    offer_creation_date=raw_prediction["offer_creation_date"],
                    stock_beginning_date=raw_prediction["stock_beginning_date"],
                    gtl_id=raw_prediction.get("gtl_id", None),
                    gtl_l1=raw_prediction.get("gtl_l1", None),
                    gtl_l2=raw_prediction.get("gtl_l2", None),
                    gtl_l3=raw_prediction.get("gtl_l3", None),
                    gtl_l4=raw_prediction.get("gtl_l4", None),
                    total_offers=raw_prediction["total_offers"],
                    example_offer_id=raw_prediction.get("example_offer_id", None),
                    example_venue_latitude=raw_prediction.get("example_venue_latitude", None),
                    example_venue_longitude=raw_prediction.get("example_venue_longitude", None),
                )
                parsed_predictions.append(parsed_item)

            logger.debug(
                "✅ Vertex retrieval predictions fetched successfully.",
                extra={
                    "endpoint": self.endpoint_name,
                    "retrieval_model_version": retrieval_model_version,
                    "model_type": feature_payloads[0].get("model_type"),
                    "predictions_count": len(parsed_predictions),
                    "model_version": response.deployed_model_id,
                },
            )

            return VertexPredictionResult(
                status="success",
                model_version=response.deployed_model_id,
                predictions=parsed_predictions,
            )

        except HTTPException:
            raise

        except Exception as error:
            logger.error(
                f"💥 Vertex Retrieval Prediction failed for {self.endpoint_name}",
                extra={"error": str(error), "traceback": traceback.format_exc()},
            )
            # Fail gracefully by returning an empty list rather than crashing the API
            return VertexPredictionResult(status="error", model_display_name=self.endpoint_name, predictions=[])

    async def fetch_ranking_predictions(self, feature_payloads: list[dict]) -> RankingResult:
        """
        Calls the Ranking model to score a specific list of resolved offers.

        Args:
            feature_payloads (list[dict]): The enriched features for the user and each offer.

        Returns:
            RankingResult: The validated offer IDs mapped to their ML score, plus model provenance.
        """
        try:
            # --- 1. Execute Network Call via Infrastructure Service ---
            response = await self.vertex_infrastructure_service.execute_grpc_prediction(feature_payloads)

            # --- 2. Resolve Ranking Model Version
            model_version = await self.vertex_infrastructure_service.get_deployed_model_display_name(self.endpoint_name)

            # --- 3. Parse & Validate Protobuf Response ---
            parsed_results = []
            for raw_prediction in response.predictions:
                try:
                    ranked_item = RankingPrediction(
                        offer_id=str(raw_prediction["offer_id"]), score=float(raw_prediction["score"])
                    )
                    parsed_results.append(ranked_item)

                except (KeyError, ValueError) as format_error:
                    logger.warning(
                        f"⚠️ Invalid ranking prediction format received: {raw_prediction}",
                        extra={"error": str(format_error)},
                    )
                    continue

            logger.debug(
                "✅ Vertex ranking predictions fetched successfully.",
                extra={
                    "endpoint": self.endpoint_name,
                    "ranking_model_version": model_version,
                    "rankings_count": len(parsed_results),
                },
            )

            return RankingResult(
                predictions=parsed_results,
                model_name=self.endpoint_name,
                model_version=model_version,
            )

        except HTTPException:
            raise

        except Exception as error:
            logger.error(
                f"💥 Vertex Ranking Prediction failed for {self.endpoint_name}",
                extra={"error": str(error), "traceback": traceback.format_exc()},
            )
            # Fail gracefully, the caller will fallback to standard ranking
            return RankingResult(predictions=[], model_name=self.endpoint_name)

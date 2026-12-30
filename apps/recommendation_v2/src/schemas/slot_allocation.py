import math
from typing import Annotated
from typing import Literal
from typing import Self

from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import FiniteFloat
from pydantic import computed_field
from pydantic import model_validator
from pydantic.alias_generators import to_camel

from schemas.categories import CategoryEnum
from schemas.categories import SearchGroupNameEnum
from schemas.categories import SubcategoryEnum
from schemas.playlist_recommendation import PlaylistRequestParams


ArmId = Literal["user_based", "gemma_vector_search", "graph_embedding"]
Probability = Annotated[FiniteFloat, Field(ge=0, le=1)]


class SlotRequestFields(BaseModel):
    size: int = Field(default=20, ge=1, le=20, strict=True)
    model_version: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.-]+$")
    device: str | None = Field(default=None, min_length=1, max_length=64)
    country: str | None = Field(default=None, min_length=1, max_length=64)
    # Asserted by the calling backend; a user ID alone does not prove authentication.
    is_authenticated: bool = Field(default=False, strict=True)


class SlotAllocationRequest(SlotRequestFields, PlaylistRequestParams):
    model_config = ConfigDict(extra="forbid")

    is_qpi: Literal[False] = False
    qpi_answers: None = None


class SimilarOfferSlotAllocationRequest(SlotRequestFields):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    categories: list[CategoryEnum] | None = None
    subcategories: list[SubcategoryEnum] | None = None
    search_group_names: list[SearchGroupNameEnum] | None = None


class SlotContextSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    user_id: str
    age: int
    bookings_count: int
    clicks_count: int
    favorites_count: int
    remaining_credit: FiniteFloat
    device: str | None
    country: str | None
    hour: int = Field(ge=0, le=23)
    two_tower_embedding: list[FiniteFloat] | None
    semantic_embedding_last_5: list[FiniteFloat] | None
    diversity_state: dict[str, FiniteFloat] | None
    two_tower_status: str | None
    semantic_status: str | None
    diversity_status: str | None
    feature_as_of: str | None
    # Seed of the similar offer route; null on the user route.
    input_offer_id: str | None = None
    input_item_id: str | None = None
    input_search_group_name: str | None = None
    rank_position: int = Field(ge=1)
    displayed_item_ids: list[str]
    eligible_arms: list[ArmId]


class SlotPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    reco_call_id: str
    model_version: str
    context_snapshot: SlotContextSnapshot

    @property
    def call_id(self) -> str:
        """Legacy compatibility alias; new integrations must use reco_call_id."""
        return self.reco_call_id


class SlotPolicyPrediction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    arm_id: ArmId
    propensity: Probability
    selection_probabilities: dict[ArmId, Probability]
    model_version: str = Field(min_length=1)


class SlotDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    item_id: str
    offer_id: str
    rank_position: int = Field(ge=1)
    arm_id: ArmId | None = None
    eligible_arms: list[ArmId]
    is_authenticated: bool
    propensity: Probability | None = Field(default=None, gt=0)
    selection_probabilities: dict[ArmId, Probability] | None = None
    model_version: str = Field(min_length=1)
    timestamp: AwareDatetime
    context_snapshot: SlotContextSnapshot
    decision_type: Literal["bandit", "fallback"] = "bandit"
    fallback_source: str | None = None
    fallback_reason: str | None = None

    @model_validator(mode="after")
    def validate_decision_context(self) -> Self:  # noqa: PLR0912
        if self.decision_type == "bandit":
            if self.arm_id is None or self.propensity is None or self.selection_probabilities is None:
                raise ValueError("Bandit decisions require arm, propensity and selection probabilities")
            if self.arm_id not in self.eligible_arms:
                raise ValueError("Selected arm must belong to eligible arms")
            if set(self.selection_probabilities) != set(self.eligible_arms):
                raise ValueError("Selection probabilities must cover exactly eligible arms")
            if not math.isclose(sum(self.selection_probabilities.values()), 1.0, rel_tol=0, abs_tol=1e-6):
                raise ValueError("Selection probabilities must sum to one")
            if not math.isclose(self.selection_probabilities[self.arm_id], self.propensity, abs_tol=1e-6):
                raise ValueError("Logged propensity must match the selected-arm probability")
            if self.fallback_source is not None or self.fallback_reason is not None:
                raise ValueError("Bandit decisions cannot contain fallback metadata")
        else:
            if self.arm_id is not None or self.propensity is not None or self.selection_probabilities is not None:
                raise ValueError("Fallback decisions must leave bandit fields null")
            if not self.fallback_source or not self.fallback_reason:
                raise ValueError("Fallback decisions require fallback_source and fallback_reason")
        if len(set(self.eligible_arms)) != len(self.eligible_arms):
            raise ValueError("Eligible arms must be unique")
        if self.context_snapshot.eligible_arms != self.eligible_arms:
            raise ValueError("Logged eligibility must match the model context")
        if self.context_snapshot.rank_position != self.rank_position:
            raise ValueError("Logged rank must match the model context")
        return self


class SlotAllocationResponse(BaseModel):
    reco_call_id: str
    call_id: str | None = None
    items: list[SlotDecision]

    @computed_field
    @property
    def playlist_recommended_offers(self) -> list[str]:
        return [item.offer_id for item in self.items]

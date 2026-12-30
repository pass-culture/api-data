from typing import Annotated
from typing import Literal
from typing import Self

from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import FiniteFloat
from pydantic import model_validator

from schemas.playlist_recommendation import PlaylistRequestParams


ArmId = Literal[
    "two_tower_user_item",
    "two_tower_item_item",
    "gemma_vector_search",
    "graph_embedding",
    "trending",
    "user_based",
    "booking_trend_desc",
]
Probability = Annotated[FiniteFloat, Field(ge=0, le=1)]


class SlotAllocationRequest(PlaylistRequestParams):
    model_config = ConfigDict(extra="forbid")

    size: int = Field(default=20, ge=1, le=20, strict=True)
    model_version: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.-]+$")
    is_qpi: Literal[False] = False
    qpi_answers: None = None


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
    rank_position: int = Field(ge=1)
    displayed_item_ids: list[str]
    eligible_arms: list[ArmId] = Field(min_length=1)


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
    probabilities: dict[ArmId, Probability]
    model_version: str = Field(min_length=1)


class SlotDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    item_id: str
    offer_id: str
    rank_position: int = Field(ge=1)
    arm_id: ArmId
    eligible_arms: list[ArmId] = Field(min_length=1)
    propensity: Probability = Field(gt=0)
    model_version: str = Field(min_length=1)
    timestamp: AwareDatetime
    context_snapshot: SlotContextSnapshot

    @model_validator(mode="after")
    def validate_decision_context(self) -> Self:
        if self.arm_id not in self.eligible_arms or len(set(self.eligible_arms)) != len(self.eligible_arms):
            raise ValueError("Selected arm must belong to unique eligible arms")
        if self.context_snapshot.eligible_arms != self.eligible_arms:
            raise ValueError("Logged eligibility must match the model context")
        if self.context_snapshot.rank_position != self.rank_position:
            raise ValueError("Logged rank must match the model context")
        return self


class SlotAllocationResponse(BaseModel):
    reco_call_id: str
    call_id: str | None = None
    items: list[SlotDecision]

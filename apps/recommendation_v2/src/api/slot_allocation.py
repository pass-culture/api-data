from typing import Annotated

from fastapi import APIRouter
from fastapi import BackgroundTasks
from fastapi import Depends
from fastapi import Path
from fastapi import Query
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.pipeline_slot_allocation import SlotPolicyClient
from controllers.pipeline_slot_allocation import generate_similar_offer_slot_allocations
from controllers.pipeline_slot_allocation import generate_slot_allocations
from controllers.pipeline_slot_allocation import get_slot_policy_client
from core.tracking import log_slot_allocations_to_sink
from schemas.location import LocationParams
from schemas.slot_allocation import SimilarOfferSlotAllocationRequest
from schemas.slot_allocation import SlotAllocationRequest
from schemas.slot_allocation import SlotAllocationResponse
from services.db import get_database_session
from utils.location_presets import PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING


router = APIRouter()


def _coordinates(location: LocationParams) -> tuple[float | None, float | None]:
    if location.preset_location:
        return PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING[location.preset_location]
    return location.latitude, location.longitude


@router.post("/slot_allocation/similar_offer/{offer_id}", response_model=SlotAllocationResponse)
async def allocate_similar_offer_slots(  # noqa: PLR0913
    offer_id: Annotated[str, Path(min_length=1, max_length=256)],
    user_id: Annotated[str, Query(min_length=1, max_length=256)],
    params: SimilarOfferSlotAllocationRequest,
    background_tasks: BackgroundTasks,
    db: Annotated[AsyncSession, Depends(get_database_session)],
    client: Annotated[SlotPolicyClient, Depends(get_slot_policy_client)],
    location: Annotated[LocationParams, Depends()],
) -> SlotAllocationResponse:
    latitude, longitude = _coordinates(location)
    call_id, user, offers, decisions = await generate_similar_offer_slot_allocations(
        db, offer_id, user_id, params, client, latitude, longitude
    )
    background_tasks.add_task(
        log_slot_allocations_to_sink,
        user,
        offers,
        params,
        call_id,
        decisions,
        context_name="slot_allocation_item",
        input_offer_id=offer_id,
    )
    return SlotAllocationResponse(reco_call_id=call_id, call_id=call_id, items=decisions)


@router.post("/slot_allocation/{user_id}", response_model=SlotAllocationResponse)
async def allocate_slots(
    user_id: Annotated[str, Path(min_length=1, max_length=256)],
    params: SlotAllocationRequest,
    background_tasks: BackgroundTasks,
    db: Annotated[AsyncSession, Depends(get_database_session)],
    client: Annotated[SlotPolicyClient, Depends(get_slot_policy_client)],
    location: Annotated[LocationParams, Depends()],
) -> SlotAllocationResponse:
    latitude, longitude = _coordinates(location)
    call_id, user, offers, decisions = await generate_slot_allocations(db, user_id, params, client, latitude, longitude)
    background_tasks.add_task(log_slot_allocations_to_sink, user, offers, params, call_id, decisions)
    return SlotAllocationResponse(reco_call_id=call_id, call_id=call_id, items=decisions)

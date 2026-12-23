"""User profile: the hard and soft constraints the agent plans against."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, status

from cruds.user import UserCRUD
from dependencies.auth_deps import get_current_user
from dependencies.crud_deps import get_user_crud
from models.user import User
from schemas.user import AllergyIn, PreferenceIn, UserOut

router = APIRouter(prefix="/users", tags=["users"])

# Enough for any real diet; small enough that the whole list still fits in a
# search filter and a prompt.
MAX_ALLERGIES = 50


@router.put(
    "/me/allergies",
    response_model=UserOut,
    summary="Replace allergy list",
    description="Hard constraints. The planner's guard node blocks any plan "
    "containing these, so the list is replaced wholesale rather than merged.",
)
async def set_allergies(
    # Capped. Every label is copied into each search's OData filter and into
    # the planner's prompt, so an unbounded list is a request that makes every
    # later request of that user's fail - and the filter is access control, so
    # it is not a limit to discover in production.
    allergies: Annotated[list[AllergyIn], Body(max_length=MAX_ALLERGIES)],
    user: User = Depends(get_current_user),
    crud: UserCRUD = Depends(get_user_crud),
) -> User:
    return await crud.set_allergies(user, allergies)


@router.put(
    "/me/preferences",
    response_model=UserOut,
    status_code=status.HTTP_200_OK,
    summary="Upsert a soft preference",
)
async def upsert_preference(
    preference: PreferenceIn,
    user: User = Depends(get_current_user),
    crud: UserCRUD = Depends(get_user_crud),
) -> User:
    return await crud.upsert_preference(user, preference.key, preference.value, preference.weight)

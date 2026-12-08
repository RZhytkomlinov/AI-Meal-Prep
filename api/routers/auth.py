"""Sign-in: exchange a verified Entra token for the application user."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from dependencies.auth_deps import get_current_user
from models.user import User
from schemas.user import UserOut

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get(
    "/me",
    response_model=UserOut,
    summary="Current user",
    description="Validates the bearer token and returns (creating on first "
    "sign-in) the application user, with allergies and preferences.",
    operation_id="get_current_user",
)
async def me(user: User = Depends(get_current_user)) -> User:
    return user

from __future__ import annotations

from typing import Any

from cruds.user import UserCRUD
from models.user import User
from observability.logger import logger


class UserService:
    def __init__(self, crud: UserCRUD) -> None:
        self.crud = crud

    async def get_or_create_user_from_sso(self, claims: dict[str, Any]) -> User:
        """Map a verified Entra token onto an application user.

        ``created_at`` is no longer taken from the token's ``iat`` claim: that
        is the time the token was issued, not when the account was created,
        and it was being stored as a string. The database sets it now.
        """
        sub = claims.get("sub")
        if not sub:
            # Cannot happen for a token that passed validation (``sub`` is in
            # the required-claims list), so this is a programming error.
            raise ValueError("Verified token has no 'sub' claim")

        user = await self.crud.get_by_sub(sub)
        if user is not None:
            return user

        username = claims.get("preferred_username") or claims.get("upn") or claims.get("email")
        # Tolerates a concurrent first request for the same subject; see
        # ``UserCRUD.create_from_sub``.
        new_user = await self.crud.create_from_sub(
            {
                "sub": sub,
                "username": username,
                "email": claims.get("email") or username,
                "display_name": claims.get("name"),
            }
        )
        logger.info("Provisioned new user id=%s from SSO", new_user.id)
        return new_user

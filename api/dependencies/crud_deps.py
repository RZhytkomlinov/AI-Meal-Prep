from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from cruds.user import UserCRUD
from dependencies.db_deps import get_db_session


async def get_user_crud(session: AsyncSession = Depends(get_db_session)) -> UserCRUD:
    return UserCRUD(session)

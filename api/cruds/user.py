from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cruds.base import CRUDBase
from models.allergy import Allergy
from models.user import User
from models.user_preference import UserPreference


class UserCRUD(CRUDBase[User]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(User, session)

    async def get_by_sub(self, sub: str) -> User | None:
        """Relationships are ``lazy="selectin"``, so allergies and preferences
        come back in the same round trip and never lazy-load after the session
        closes."""
        if not sub:
            return None
        result = await self.session.execute(select(User).where(User.sub == sub).limit(1))
        return result.scalars().first()

    async def get_by_username(self, username: str) -> User | None:
        if not username:
            return None
        result = await self.session.execute(select(User).where(User.username == username).limit(1))
        return result.scalars().first()

    async def set_allergies(self, user: User, labels: list[str]) -> User:
        """Replace the user's allergy set. Labels are lower-cased so the
        agent's guard compares like with like."""
        wanted = {label.strip().lower() for label in labels if label.strip()}
        user.allergies = [Allergy(user_id=user.id, label=label) for label in sorted(wanted)]
        await self.session.commit()
        await self.session.refresh(user)
        return user

    async def upsert_preference(self, user: User, key: str, value: str, weight: float) -> User:
        for existing in user.preferences:
            if existing.key == key:
                existing.value = value
                existing.weight = weight
                break
        else:
            user.preferences.append(
                UserPreference(user_id=user.id, key=key, value=value, weight=weight)
            )
        await self.session.commit()
        await self.session.refresh(user)
        return user

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cruds.base import CRUDBase
from models.allergy import Allergy
from models.user import User
from models.user_preference import UserPreference


class AllergyInput(Protocol):
    """What ``set_allergies`` needs of an allergy.

    A Protocol rather than an import of ``schemas.user.AllergyIn``: a CRUD that
    imports the API's request models has the layering backwards, and the worker
    and the tests pass their own shapes.
    """

    @property
    def label(self) -> str: ...

    @property
    def severity(self) -> str: ...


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

    async def create_from_sub(self, values: dict[str, object]) -> User:
        """Create a user, tolerating a concurrent creation of the same subject.

        ``sub`` is unique, so two first-ever requests carrying the same token -
        two tabs, or a double-clicked sign-in - both see ``get_by_sub`` return
        ``None`` and both insert. One of them used to get an ``IntegrityError``
        and the caller a 500, on the one flow that only ever happens once per
        person and is therefore the least likely to have been exercised.

        The insert goes in a **savepoint** rather than through ``create``,
        whose ``commit`` cannot be undone selectively. The first version
        recovered with ``session.rollback()``, which discards the whole
        request-scoped session - every other CRUD in the request shares it - so
        a caller that provisioned a user after any uncommitted work would have
        lost that work on the one branch that only fires under a race, and
        still been handed a user, so nothing would have surfaced. A savepoint
        undoes the failed statement and leaves the rest of the transaction
        where it was.
        """
        try:
            async with self.session.begin_nested():
                user = User(**values)
                self.session.add(user)
        except IntegrityError:
            # Only a conflict on `sub` is recoverable, and only by finding the
            # row the winner wrote. Anything else - including a call with no
            # `sub` at all - has to carry its own error out, or a genuine
            # constraint failure is answered with somebody else's user.
            subject = values.get("sub")
            existing = await self.get_by_sub(str(subject)) if subject else None
            if existing is None:
                raise
            return existing

        await self.session.commit()
        await self.session.refresh(user)
        return user

    async def get_by_username(self, username: str) -> User | None:
        if not username:
            return None
        result = await self.session.execute(select(User).where(User.username == username).limit(1))
        return result.scalars().first()

    async def set_allergies(self, user: User, allergies: Sequence[AllergyInput]) -> User:
        """Replace the user's allergy set.

        Labels are lower-cased so the agent's guard compares like with like.

        This is a **difference**, not a wholesale replacement, and it has to be.
        Assigning a new list to ``user.allergies`` makes SQLAlchemy delete the
        orphans and insert the new rows, and its unit of work flushes inserts
        before deletes - so replacing ``[milk]`` with ``[milk, egg]`` inserted a
        second ``(user_id, 'milk')`` while the first was still there and tripped
        ``uq_allergy_user_id_label``. The endpoint answered 500 for the most
        ordinary edit there is: adding one allergy to a list. The suite missed
        it because its replacement test swapped ``[peanut, soy]`` for
        ``[dairy]``, which overlaps in nothing.

        Keeping the rows that are staying also keeps their ``severity``, which a
        delete-and-reinsert silently reset to the column default.
        """
        wanted: dict[str, str] = {}
        for entry in allergies:
            label = entry.label.strip().lower()
            if label:
                wanted[label] = entry.severity

        by_label = {allergy.label: allergy for allergy in user.allergies}

        for label, existing in by_label.items():
            if label not in wanted:
                user.allergies.remove(existing)
            elif existing.severity != wanted[label]:
                existing.severity = wanted[label]

        for label in sorted(wanted.keys() - by_label.keys()):
            user.allergies.append(Allergy(user_id=user.id, label=label, severity=wanted[label]))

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

from typing import Any, Generic, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

DatabaseModelT = TypeVar("DatabaseModelT")


class CRUDBase(Generic[DatabaseModelT]):
    """Generic async CRUD base class.

    Usage:
        crud = CRUDBase(User, async_session)
        await crud.create({"username": "bob"})
    """

    def __init__(self, model: type[DatabaseModelT], session: AsyncSession):
        self.model = model
        self.session = session

    async def get_by_id(self, id: Any) -> DatabaseModelT | None:
        """Fetch a single object by primary key."""
        return await self.session.get(self.model, id)

    async def list(self, skip: int = 0, limit: int = 100) -> list[DatabaseModelT]:
        """Return a list of objects."""
        stmt = select(self.model).offset(skip).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create(self, obj_in: dict[str, Any]) -> DatabaseModelT:
        """Create a new DB object from a dict of attributes."""
        obj = self.model(**obj_in)
        self.session.add(obj)
        await self.session.commit()
        await self.session.refresh(obj)
        return obj

    async def update(self, db_obj: DatabaseModelT, updates: dict[str, Any]) -> DatabaseModelT:
        """Apply dictionary updates to db_obj and persist."""
        for key, value in updates.items():
            setattr(db_obj, key, value)
        self.session.add(db_obj)
        await self.session.commit()
        await self.session.refresh(db_obj)
        return db_obj

    async def delete(self, db_obj: DatabaseModelT) -> None:
        """Delete the object from the DB."""
        await self.session.delete(db_obj)
        await self.session.commit()

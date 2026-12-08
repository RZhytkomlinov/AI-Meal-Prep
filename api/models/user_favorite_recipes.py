from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base, utcnow

if TYPE_CHECKING:
    from models.user import User


class UserFavoriteRecipes(Base):
    """Join table to recipes, which live in AI Search / Blob rather than SQL -
    hence a string recipe id instead of a foreign key."""

    __tablename__ = "user_favorite_recipes"

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    recipe_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    saved_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=utcnow())

    user: Mapped[User] = relationship(back_populates="favorite_recipes")

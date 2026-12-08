from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from models.allergy import Allergy
    from models.recipe_document import RecipeDocument
    from models.user_favorite_recipes import UserFavoriteRecipes
    from models.user_preference import UserPreference


class User(Base, TimestampMixin):
    """An application user, keyed to an Entra ID subject.

    ``created_at`` used to be ``String(50)`` holding the token's ``iat``
    integer as text, which made every date comparison a string comparison.
    It is a real ``DATETIME`` with a server default now.
    """

    __tablename__ = "user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Entra ID subject claim: stable per user per application. The real identity.
    # unique=True already creates the supporting index; a second one is dead weight.
    sub: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Reserved for the organisation/tenant model. Nullable so single-tenant
    # keeps working unchanged; populating it is the only schema change needed
    # to go multi-tenant.
    tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    allergies: Mapped[list[Allergy]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )
    preferences: Mapped[list[UserPreference]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )
    favorite_recipes: Mapped[list[UserFavoriteRecipes]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )
    # Uploads get their own endpoint and can run to hundreds, so this one is
    # not eager: loading it on every authentication would be waste. lazy="raise"
    # turns an accidental lazy load into a loud error instead of a silent query.
    recipe_documents: Mapped[list[RecipeDocument]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="raise"
    )

    @property
    def allergy_labels(self) -> list[str]:
        """Hard dietary constraints, normalised, for the agent's guard node."""
        return [a.label for a in self.allergies]

    def __repr__(self) -> str:
        return f"<User id={self.id} sub={self.sub[:8]}...>"

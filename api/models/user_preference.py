from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base

if TYPE_CHECKING:
    from models.user import User


class UserPreference(Base):
    """Soft preferences as key/value rows.

    Was a single ``String(150)`` column on ``user`` while the agent state
    expected ``list[dict]``. Rows let preferences be added, weighted and
    learned from feedback without a migration each time.
    """

    __tablename__ = "user_preference"
    __table_args__ = (UniqueConstraint("user_id", "key", name="uq_user_preference_user_id_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # e.g. key="cuisine", value="mediterranean"; key="max_prep_minutes", value="30"
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[str] = mapped_column(String(255), nullable=False)
    # 0.0-1.0; how strongly to nudge. Soft constraints never block a plan.
    weight: Mapped[float] = mapped_column(nullable=False, default=1.0)

    user: Mapped[User] = relationship(back_populates="preferences")

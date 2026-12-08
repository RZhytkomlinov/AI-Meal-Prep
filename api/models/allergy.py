from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base

if TYPE_CHECKING:
    from models.user import User


class Allergy(Base):
    """One allergen per row.

    The previous table put ``unique=True`` on ``user_id``, which allowed each
    user exactly one allergy and had no foreign key at all. The uniqueness
    belongs on the pair.
    """

    __tablename__ = "allergy"
    __table_args__ = (UniqueConstraint("user_id", "label", name="uq_allergy_user_id_label"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Stored lower-cased; the agent's allergen taxonomy expands this to the
    # ingredient forms it can appear as.
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="avoid")

    user: Mapped[User] = relationship(back_populates="allergies")

    def __repr__(self) -> str:
        return f"<Allergy {self.label!r} user_id={self.user_id}>"

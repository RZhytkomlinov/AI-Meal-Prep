"""API-facing user schemas (Pydantic v2).

``class Config: orm_mode = True`` is a Pydantic v1 spelling; under v2 it is
silently ignored, so ``from_attributes`` is what actually allows building a
response straight from an ORM object.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class AllergyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    label: str
    severity: str


class PreferenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    value: str
    weight: float


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sub: str
    username: str | None = None
    email: str | None = None
    display_name: str | None = None
    created_at: datetime
    allergies: list[AllergyOut] = Field(default_factory=list)
    preferences: list[PreferenceOut] = Field(default_factory=list)


class AllergyIn(BaseModel):
    label: str = Field(min_length=1, max_length=64)
    severity: str = Field(default="avoid", pattern="^(avoid|intolerant|anaphylaxis)$")


class PreferenceIn(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, max_length=255)
    weight: float = Field(default=1.0, ge=0.0, le=1.0)

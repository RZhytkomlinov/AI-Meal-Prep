from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class UserFavoriteRecipeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: int
    recipe_id: str
    saved_at: datetime

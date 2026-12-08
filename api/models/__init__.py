"""Importing this package registers every model on ``Base.metadata``.

Alembic's env.py imports it, so a new model file only needs adding here to be
picked up by autogenerate.
"""

from models.allergy import Allergy
from models.base import Base
from models.recipe_document import IngestionStatus, RecipeDocument, Visibility
from models.user import User
from models.user_favorite_recipes import UserFavoriteRecipes
from models.user_preference import UserPreference

__all__ = [
    "Allergy",
    "Base",
    "IngestionStatus",
    "RecipeDocument",
    "User",
    "UserFavoriteRecipes",
    "UserPreference",
    "Visibility",
]

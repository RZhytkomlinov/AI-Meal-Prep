"""Importing this package registers every model on ``Base.metadata``.

Alembic's env.py imports it, so a new model file only needs adding here to be
picked up by autogenerate.
"""

from models.allergy import Allergy
from models.base import Base
from models.user import User
from models.user_favorite_recipes import UserFavoriteRecipes
from models.user_preference import UserPreference

__all__ = ["Allergy", "Base", "User", "UserFavoriteRecipes", "UserPreference"]

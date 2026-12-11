"""
Metadata extraction at index time.

Two passes, deliberately split by how much they can be trusted:

* **Allergens are deterministic.** ``rags.allergens`` decides them from the
  ingredient list with word-boundary matching. An allergen tag drives a
  security-style filter, so it must be reproducible and auditable - not a
  model's opinion that changes between runs.
* **Everything soft is the model's job.** Cuisine, diet tags, meal types and a
  calorie estimate are judgement calls with no correct answer, which is
  exactly what an LLM is good for.

Doing this once per upload rather than per query is the point: a filter on a
stored field costs nothing at search time, whereas asking the model "is this
vegan?" during retrieval costs a call per candidate chunk.
"""

from __future__ import annotations

from langchain_core.language_models import LanguageModelInput
from langchain_core.runnables import Runnable
from pydantic import BaseModel, Field, field_validator

from config.llm import ModelFactory
from config.logger import logger
from config.settings import Settings
from rags.allergens import CANONICAL_ALLERGENS, detect_allergens, normalise_allergen
from rags.chunking import ParsedRecipe

DIET_TAGS = (
    "vegan",
    "vegetarian",
    "pescatarian",
    "gluten-free",
    "dairy-free",
    "nut-free",
    "low-carb",
    "keto",
    "high-protein",
    "halal",
    "kosher",
)
MEAL_TYPES = ("breakfast", "lunch", "dinner", "snack", "dessert", "side", "drink")


class RecipeMetadata(BaseModel):
    """What the model is asked to infer. Every field is optional: a recipe
    that does not say should come back empty rather than invented."""

    title: str | None = Field(
        default=None, description="The recipe's name, cleaned up. Null if unclear."
    )
    cuisine: str | None = Field(
        default=None,
        description="One lowercase cuisine, e.g. italian, thai, mexican. Null if unclear.",
    )
    diet_tags: list[str] = Field(
        default_factory=list, description=f"Any that apply, from: {', '.join(DIET_TAGS)}"
    )
    meal_types: list[str] = Field(
        default_factory=list, description=f"Any that apply, from: {', '.join(MEAL_TYPES)}"
    )
    suspected_allergens: list[str] = Field(
        default_factory=list,
        description=(
            "Allergens you believe are present, from: "
            f"{', '.join(CANONICAL_ALLERGENS)}. Include one if an ingredient "
            "commonly contains it even when not named directly."
        ),
    )
    prep_minutes: int | None = Field(
        default=None, ge=0, le=2880, description="Total time in minutes. Null if not stated."
    )
    servings: int | None = Field(
        default=None, ge=1, le=100, description="Servings. Null if not stated."
    )
    calories_per_serving: int | None = Field(
        default=None, ge=0, le=5000, description="Rough estimate per serving, or null."
    )

    @field_validator("diet_tags", "meal_types", "suspected_allergens", mode="after")
    @classmethod
    def _clean_list(cls, value: list[str]) -> list[str]:
        return sorted({item.strip().lower() for item in value if item and item.strip()})

    @field_validator("cuisine", mode="after")
    @classmethod
    def _clean_cuisine(cls, value: str | None) -> str | None:
        return value.strip().lower() or None if value else None


_PROMPT = """You are tagging a recipe for a search index. Use only what the \
recipe says - do not invent details.

Recipe title: {title}

Ingredients:
{ingredients}

Method (truncated):
{steps}

Return structured metadata. Leave a field null or empty when the recipe does \
not support an answer. For diet_tags and meal_types use only the listed \
values."""


def _truncate(text: str, limit: int = 1500) -> str:
    """Keep the prompt bounded. The first part of a method is enough to judge
    cuisine and meal type, and a 40-page PDF must not become one giant call."""
    if len(text) <= limit:
        return text
    return text[:limit].rsplit("\n", 1)[0] + "\n[...]"


def deterministic_metadata(recipe: ParsedRecipe) -> RecipeMetadata:
    """Everything derivable without a model call.

    Also the fallback when extraction is disabled or the model is unavailable:
    an upload still gets allergen tags, which are the ones that matter.
    """
    return RecipeMetadata(
        title=recipe.title or None,
        prep_minutes=recipe.prep_minutes,
        servings=recipe.servings,
        suspected_allergens=detect_allergens(recipe.ingredients or recipe.full_text),
    )


class MetadataExtractor:
    """Recipe tagging bound to one ``Settings``.

    Built once in the application lifespan and reached through
    ``dependencies.model_deps.get_metadata_extractor``. The model comes from the
    shared ``ModelFactory`` on first use; tests pass a fake factory.
    """

    def __init__(self, settings: Settings, models: ModelFactory | None = None) -> None:
        self.settings = settings
        self.models = models or ModelFactory(settings)

    @property
    def llm(self) -> Runnable[LanguageModelInput, RecipeMetadata]:
        # temperature 0: tagging should be reproducible across runs for the
        # same input, so the same upload does not get different facets each time.
        return self.models.structured(RecipeMetadata, temperature=0)

    async def extract(self, recipe: ParsedRecipe) -> RecipeMetadata:
        """Deterministic allergens, model-inferred everything else.

        The two allergen sets are **unioned**, never intersected. Missing an
        allergen is the dangerous direction, so a suspicion from either source
        is kept; the cost of a false positive is one recipe filtered out of a
        search.
        """
        baseline = deterministic_metadata(recipe)

        if not self.settings.ingestion.extract_metadata:
            return baseline

        try:
            inferred: RecipeMetadata = await self.llm.ainvoke(
                _PROMPT.format(
                    title=recipe.title or "(unknown)",
                    ingredients="\n".join(recipe.ingredients) or "(none listed)",
                    steps=_truncate(recipe.steps or recipe.full_text),
                )
            )
        except Exception:
            # Tagging is an enhancement; losing it must not fail an upload.
            logger.exception(
                "Metadata extraction failed for %r; using deterministic tags", recipe.title
            )
            return baseline

        # Normalise whatever the model named onto canonical allergens, then union.
        model_allergens = {
            canonical
            for raw in inferred.suspected_allergens
            if (canonical := normalise_allergen(raw)) is not None
        }
        allergens = sorted(set(baseline.suspected_allergens) | model_allergens)

        return RecipeMetadata(
            title=inferred.title or baseline.title,
            cuisine=inferred.cuisine,
            # Keep only values from the closed vocabularies; a model will
            # occasionally invent a tag, and an unknown facet value is noise.
            diet_tags=[tag for tag in inferred.diet_tags if tag in DIET_TAGS],
            meal_types=[meal for meal in inferred.meal_types if meal in MEAL_TYPES],
            suspected_allergens=allergens,
            # Prefer what the recipe literally stated over the model's reading.
            prep_minutes=baseline.prep_minutes or inferred.prep_minutes,
            servings=baseline.servings or inferred.servings,
            calories_per_serving=inferred.calories_per_serving,
        )

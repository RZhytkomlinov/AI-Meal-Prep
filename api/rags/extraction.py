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

``MetadataExtractor`` holds its model and its settings. It replaces a
module-level ``extract_metadata`` that reached for an ``@lru_cache``d model
built from ``get_settings()`` - ambient state that a test could only work
around by monkeypatching a module global.
"""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, Field, field_validator

from config.logger import logger
from config.model_auth import AzureOpenAIAuth, azure_openai_auth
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


class ExtractionModel(Protocol):
    """The slice of a structured-output chat model actually used."""

    async def ainvoke(self, input: Any, /, *args: Any, **kwargs: Any) -> Any: ...


class MetadataExtractor:
    """Tags one recipe: deterministic allergens, model-inferred everything else.

    ``model`` is ``None`` when the LLM pass is switched off or could not be
    built, in which case every recipe still gets its deterministic tags. That
    state is explicit and injectable rather than discovered at the call site,
    which is the whole reason this is a class: the previous version reached for
    an ``@lru_cache``d model built from ambient settings, so a test could only
    avoid a live endpoint by monkeypatching a module global.
    """

    def __init__(
        self,
        model: ExtractionModel | None,
        settings: Settings,
        *,
        auth: AzureOpenAIAuth | None = None,
    ) -> None:
        self.model = model
        self.settings = settings
        self.auth = auth

    async def aclose(self) -> None:
        """Close the credentials behind the token provider, if there are any."""
        if self.auth is not None:
            await self.auth.aclose()

    @property
    def enabled(self) -> bool:
        return self.model is not None and self.settings.ingestion.extract_metadata

    async def extract(self, recipe: ParsedRecipe) -> RecipeMetadata:
        """Deterministic allergens, model-inferred everything else.

        The two allergen sets are **unioned**, never intersected. Missing an
        allergen is the dangerous direction, so a suspicion from either source
        is kept; the cost of a false positive is one recipe filtered out of a
        search.
        """
        baseline = deterministic_metadata(recipe)

        # Bound locally so the type narrows, and so a mid-flight settings
        # change cannot leave `model` None after the check.
        model = self.model
        if model is None or not self.settings.ingestion.extract_metadata:
            return baseline

        try:
            inferred: RecipeMetadata = await model.ainvoke(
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

        # Normalise whatever the model named onto canonical allergens, then
        # union.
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


def build_metadata_extractor(settings: Settings) -> MetadataExtractor:
    """Build the tagging model from settings, or an extractor without one.

    Called once from the application lifespan, never at import time. With
    ``INGEST_EXTRACT_METADATA=false`` no model is built at all, so a deployment
    that only wants deterministic tags needs no chat deployment to exist.
    """
    if not settings.ingestion.extract_metadata:
        logger.info("Metadata extraction disabled; deterministic tags only")
        return MetadataExtractor(None, settings)

    from langchain.chat_models import init_chat_model

    auth = azure_openai_auth(settings, settings.llm.chat_model)
    # temperature 0: tagging should be reproducible across runs for the same
    # input, so the same upload does not get different facets each time.
    model: Any = init_chat_model(
        settings.llm.chat_model, temperature=0, **auth.kwargs
    ).with_structured_output(RecipeMetadata)
    return MetadataExtractor(model, settings, auth=auth)


__all__ = [
    "DIET_TAGS",
    "MEAL_TYPES",
    "ExtractionModel",
    "MetadataExtractor",
    "RecipeMetadata",
    "build_metadata_extractor",
    "deterministic_metadata",
]

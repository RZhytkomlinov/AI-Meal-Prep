"""
Metadata extraction.

The split being protected: allergens are deterministic and must never depend
on the model, while cuisine and diet tags are the model's job.
"""

from __future__ import annotations

import pytest

from rags.chunking import ParsedRecipe
from rags.extraction import (
    DIET_TAGS,
    MEAL_TYPES,
    MetadataExtractor,
    RecipeMetadata,
    deterministic_metadata,
)


@pytest.fixture
def carbonara() -> ParsedRecipe:
    return ParsedRecipe(
        title="Spaghetti Carbonara",
        ingredients=["400g spaghetti", "150g guanciale", "4 egg yolks", "60g pecorino"],
        steps="Boil the pasta. Render the guanciale.",
        prep_minutes=20,
        servings=4,
    )


def test_deterministic_metadata_tags_allergens_without_a_model(carbonara):
    metadata = deterministic_metadata(carbonara)
    assert metadata.suspected_allergens == ["egg", "gluten", "milk", "pork"]
    assert metadata.prep_minutes == 20
    assert metadata.servings == 4
    assert metadata.title == "Spaghetti Carbonara"


def test_deterministic_metadata_leaves_soft_fields_empty(carbonara):
    """Cuisine and diet tags are judgement calls; guessing them without a
    model would be inventing data."""
    metadata = deterministic_metadata(carbonara)
    assert metadata.cuisine is None
    assert metadata.diet_tags == []
    assert metadata.meal_types == []


async def test_extraction_disabled_still_tags_allergens(carbonara, settings):
    """Allergen tagging must survive the LLM pass being switched off."""
    extractor = MetadataExtractor(None, settings)

    metadata = await extractor.extract(carbonara)
    assert metadata.suspected_allergens == ["egg", "gluten", "milk", "pork"]
    assert metadata.cuisine is None


async def test_the_toggle_suppresses_a_model_that_is_present(monkeypatch, carbonara, settings):
    """INGEST_EXTRACT_METADATA=false must stop the call even when a model was
    built, so the switch works without a restart."""

    class ExplodingExtractor:
        async def ainvoke(self, _prompt: str) -> RecipeMetadata:
            raise AssertionError("the model must not be called when tagging is off")

    monkeypatch.setattr(settings.ingestion, "extract_metadata", False)
    extractor = MetadataExtractor(ExplodingExtractor(), settings)
    assert extractor.enabled is False

    metadata = await extractor.extract(carbonara)
    assert metadata.suspected_allergens == ["egg", "gluten", "milk", "pork"]


async def test_allergens_are_unioned_not_replaced(carbonara, settings):
    """Missing an allergen is the dangerous direction, so a suspicion from
    either source is kept."""

    class FakeExtractor:
        async def ainvoke(self, _prompt: str) -> RecipeMetadata:
            # The model spots something the taxonomy does not, and omits
            # several the taxonomy did find.
            return RecipeMetadata(
                title="Carbonara",
                cuisine="italian",
                diet_tags=[],
                meal_types=["dinner"],
                suspected_allergens=["sulphite"],
            )

    extractor = MetadataExtractor(FakeExtractor(), settings)

    metadata = await extractor.extract(carbonara)
    # Deterministic findings are all still present, plus the model's.
    assert set(metadata.suspected_allergens) >= {"egg", "gluten", "milk", "pork", "sulphite"}
    assert metadata.cuisine == "italian"
    assert metadata.meal_types == ["dinner"]


async def test_model_allergen_names_are_normalised(carbonara, settings):
    class FakeExtractor:
        async def ainvoke(self, _prompt: str) -> RecipeMetadata:
            return RecipeMetadata(suspected_allergens=["dairy", "Nuts"])

    extractor = MetadataExtractor(FakeExtractor(), settings)

    metadata = await extractor.extract(carbonara)
    assert "milk" in metadata.suspected_allergens
    assert "tree nut" in metadata.suspected_allergens
    assert "dairy" not in metadata.suspected_allergens


async def test_invented_tags_are_discarded(carbonara, settings):
    """A model will occasionally invent a facet value, and an unknown facet is
    noise in the index."""

    class FakeExtractor:
        async def ainvoke(self, _prompt: str) -> RecipeMetadata:
            return RecipeMetadata(
                diet_tags=["vegan", "paleo-adjacent"],
                meal_types=["dinner", "second breakfast"],
            )

    extractor = MetadataExtractor(FakeExtractor(), settings)

    metadata = await extractor.extract(carbonara)
    assert metadata.diet_tags == ["vegan"]
    assert metadata.meal_types == ["dinner"]
    assert all(tag in DIET_TAGS for tag in metadata.diet_tags)
    assert all(meal in MEAL_TYPES for meal in metadata.meal_types)


async def test_a_failing_model_does_not_fail_the_upload(carbonara, settings):
    """Tagging is an enhancement. Losing it must not lose the document."""

    class ExplodingExtractor:
        async def ainvoke(self, _prompt: str) -> RecipeMetadata:
            raise RuntimeError("model unavailable")

    extractor = MetadataExtractor(ExplodingExtractor(), settings)

    metadata = await extractor.extract(carbonara)
    assert metadata.suspected_allergens == ["egg", "gluten", "milk", "pork"]


async def test_stated_values_beat_the_models_reading(carbonara, settings):
    class FakeExtractor:
        async def ainvoke(self, _prompt: str) -> RecipeMetadata:
            return RecipeMetadata(prep_minutes=90, servings=12)

    extractor = MetadataExtractor(FakeExtractor(), settings)

    metadata = await extractor.extract(carbonara)
    # The recipe says 20 minutes and 4 servings.
    assert metadata.prep_minutes == 20
    assert metadata.servings == 4


def test_metadata_validators_normalise_lists():
    metadata = RecipeMetadata(
        diet_tags=[" Vegan ", "vegan", ""],
        meal_types=["DINNER"],
        cuisine="  Italian  ",
    )
    assert metadata.diet_tags == ["vegan"]
    assert metadata.meal_types == ["dinner"]
    assert metadata.cuisine == "italian"


def test_metadata_rejects_absurd_numbers():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RecipeMetadata(prep_minutes=-5)
    with pytest.raises(ValidationError):
        RecipeMetadata(servings=0)

"""Recipe upload and search schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from rags.extraction import DIET_TAGS, MEAL_TYPES

VisibilityLiteral = Literal["private", "public"]


class RecipeDocumentOut(BaseModel):
    """The record of one upload. This is what a client polls after uploading,
    since indexing finishes after the request returns."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    visibility: str
    # "ocr" is its own state rather than a longer "processing": reading a
    # photo takes tens of seconds, and a client that can name the stage can
    # say "reading your photo" instead of leaving a spinner to imply a hang.
    status: Literal["pending", "processing", "ocr", "indexed", "failed", "empty"]
    title: str | None = None
    recipe_count: int = 0
    chunk_count: int = 0
    size_bytes: int = 0
    # 0 for every upload that had a text layer, which is most of them. A
    # non-zero value is the only way a client can tell that this recipe's text
    # was read off pixels, and `ocr_confidence` is how well.
    ocr_pages: int = 0
    # None when no OCR ran, and also when the service returned no per-word
    # confidences: "nothing to report" is not the same as "unreadable".
    ocr_confidence: float | None = None
    attempts: int = 0
    error: str | None = None
    created_at: datetime
    indexed_at: datetime | None = None


class UploadAccepted(BaseModel):
    """202 response. The file is stored and queued, not yet searchable."""

    document: RecipeDocumentOut
    message: str = "Upload accepted. Poll the document for indexing status."


class RecipeCitation(BaseModel):
    document_id: str
    title: str
    filename: str | None = None
    owner_display_name: str | None = None


class RecipeSearchHit(BaseModel):
    document_id: str
    title: str
    content: str
    section: str
    score: float
    reranker_score: float | None = None
    cuisine: str | None = None
    diet_tags: list[str] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)
    prep_minutes: int | None = None
    servings: int | None = None
    citation: RecipeCitation


class FacetValue(BaseModel):
    value: str | int
    count: int


class RecipeSearchResponse(BaseModel):
    query: str
    count: int
    total_chunks_matched: int | None = None
    used_semantic_ranker: bool = False
    results: list[RecipeSearchHit]
    facets: dict[str, list[FacetValue]] = Field(default_factory=dict)


class RecipeSearchRequest(BaseModel):
    """POST body for search, so filter lists do not have to be squeezed into
    repeated query parameters."""

    query: str = Field(min_length=1, max_length=400)
    top_k: int = Field(default=5, ge=1, le=25)
    include_public: bool = False
    cuisines: list[str] = Field(default_factory=list, max_length=10)
    # Validated against the closed vocabularies in rags.extraction by the
    # validator below, rather than a Literal, so the vocabulary lives in one
    # place instead of being duplicated in the schema.
    diet_tags: list[str] = Field(default_factory=list, max_length=12)
    meal_types: list[str] = Field(default_factory=list, max_length=8)
    exclude_allergens: list[str] = Field(default_factory=list, max_length=20)
    # When true, the user's own recorded allergies are added to
    # exclude_allergens server-side. Defaults on: a search that can surface a
    # recipe the user is allergic to is the wrong default.
    apply_my_allergies: bool = True
    max_prep_minutes: int | None = Field(default=None, ge=1, le=2880)
    sections: list[Literal["title", "ingredients", "steps", "notes", "full"]] = Field(
        default_factory=list
    )
    include_facets: bool = False

    @field_validator("diet_tags", mode="after")
    @classmethod
    def _known_diet_tags(cls, value: list[str]) -> list[str]:
        unknown = sorted({v.lower() for v in value} - set(DIET_TAGS))
        if unknown:
            raise ValueError(
                f"Unknown diet tag(s): {', '.join(unknown)}. Allowed: {', '.join(DIET_TAGS)}"
            )
        return [v.lower() for v in value]

    @field_validator("meal_types", mode="after")
    @classmethod
    def _known_meal_types(cls, value: list[str]) -> list[str]:
        unknown = sorted({v.lower() for v in value} - set(MEAL_TYPES))
        if unknown:
            raise ValueError(
                f"Unknown meal type(s): {', '.join(unknown)}. Allowed: {', '.join(MEAL_TYPES)}"
            )
        return [v.lower() for v in value]

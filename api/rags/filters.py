"""
OData filter construction for Azure AI Search.

Kept in its own module, free of any client, because these expressions are the
access control on recipe content: get one wrong and a user retrieves someone
else's private upload, or an allergen chunk reaches the model. Being pure
functions, they are unit-tested directly rather than only through a live
search service.

Escaping: an OData string literal escapes a single quote by doubling it. That
is the only injection vector in a filter built from values, and
``escape_odata`` is applied to every interpolated value without exception.
"""

from __future__ import annotations

from dataclasses import dataclass, field


def escape_odata(value: object) -> str:
    """Escape a value for use inside single quotes in an OData filter."""
    return str(value).replace("'", "''")


# search.in takes a delimited string, so a value containing the delimiter
# would silently become two terms. "|" is used because it cannot appear in a
# canonical allergen, diet tag, cuisine or UUID, and any stray one is dropped.
LIST_DELIMITER = "|"


def _quoted_list(values: list[str]) -> str:
    cleaned = [escape_odata(v).replace(LIST_DELIMITER, "") for v in values if str(v).strip()]
    return LIST_DELIMITER.join(cleaned)


@dataclass(slots=True)
class RecipeFilters:
    """Everything a caller may narrow a recipe search by.

    ``owner_user_id`` and ``include_public`` are the security trim and are set
    from the authenticated principal, never from user input.
    """

    owner_user_id: str | None = None
    include_public: bool = False
    # When set, only these visibilities are allowed. Used by the public browse
    # endpoint to guarantee it can never return private content.
    visibility: str | None = None

    cuisines: list[str] = field(default_factory=list)
    diet_tags: list[str] = field(default_factory=list)
    meal_types: list[str] = field(default_factory=list)
    # Canonical allergen names to exclude. The important one.
    exclude_allergens: list[str] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)
    max_prep_minutes: int | None = None
    max_calories: int | None = None
    document_ids: list[str] = field(default_factory=list)


def build_filter(filters: RecipeFilters) -> str | None:
    """Compose the filter clauses with AND. Returns None when unconstrained.

    An unconstrained filter is only correct for an administrative query, so
    callers that must be scoped pass an owner or a visibility and the result
    is never None for them.
    """
    clauses: list[str] = []

    # --- access scope -------------------------------------------------------
    if filters.visibility:
        clauses.append(f"visibility eq '{escape_odata(filters.visibility)}'")
    elif filters.owner_user_id and filters.include_public:
        # Mine, plus anything shared publicly.
        owner = escape_odata(filters.owner_user_id)
        clauses.append(f"(owner_user_id eq '{owner}' or visibility eq 'public')")
    elif filters.owner_user_id:
        clauses.append(f"owner_user_id eq '{escape_odata(filters.owner_user_id)}'")

    # --- collection membership ---------------------------------------------
    # search.in is cheaper than a chain of 'or' and has no term limit worth
    # worrying about here.
    # The cleaned list is checked, not the input: a list of blank strings
    # would otherwise emit search.in(field, '', '|'), which matches nothing
    # and silently turns the search into "no results".
    if diet_tags := _quoted_list(filters.diet_tags):
        clauses.append(f"diet_tags/any(t: search.in(t, '{diet_tags}', '|'))")
    if meal_types := _quoted_list(filters.meal_types):
        clauses.append(f"meal_types/any(m: search.in(m, '{meal_types}', '|'))")
    if cuisines := _quoted_list(filters.cuisines):
        clauses.append(f"search.in(cuisine, '{cuisines}', '|')")
    if sections := _quoted_list(filters.sections):
        clauses.append(f"search.in(section, '{sections}', '|')")
    if document_ids := _quoted_list(filters.document_ids):
        clauses.append(f"search.in(document_id, '{document_ids}', '|')")

    # --- allergen exclusion -------------------------------------------------
    if excluded := _quoted_list(filters.exclude_allergens):
        # "not any allergen of this document is in the excluded set". Excluding
        # server-side means an unsafe chunk is never returned at all, rather
        # than being filtered after the model has already seen it.
        clauses.append(f"not allergens/any(a: search.in(a, '{excluded}', '|'))")

    # --- numeric ------------------------------------------------------------
    if filters.max_prep_minutes is not None:
        # Documents with no stated prep time are kept: absence is not evidence
        # that a recipe is slow, and dropping them would hide most uploads.
        clauses.append(f"(prep_minutes le {int(filters.max_prep_minutes)} or prep_minutes eq null)")
    if filters.max_calories is not None:
        clauses.append(
            f"(calories_per_serving le {int(filters.max_calories)} or calories_per_serving eq null)"
        )

    return " and ".join(clauses) if clauses else None

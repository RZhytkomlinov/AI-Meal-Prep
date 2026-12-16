"""
OData filter construction.

These expressions are the access control on recipe content, so they are
asserted as strings rather than only exercised against a live service.
"""

from __future__ import annotations

import pytest

from rags.filters import RecipeFilters, build_filter, escape_odata


def test_owner_only_scope():
    assert build_filter(RecipeFilters(owner_user_id="42")) == "owner_user_id eq '42'"


def test_owner_plus_public_scope():
    assert build_filter(RecipeFilters(owner_user_id="42", include_public=True)) == (
        "(owner_user_id eq '42' or visibility eq 'public')"
    )


def test_pinned_visibility_wins_over_owner():
    """The public browse endpoint pins visibility so it cannot be made to
    return private content by its arguments."""
    result = build_filter(RecipeFilters(visibility="public", owner_user_id="42"))
    assert result == "visibility eq 'public'"
    assert "owner_user_id" not in result


def test_no_constraints_returns_none():
    assert build_filter(RecipeFilters()) is None


def test_allergen_exclusion_is_a_negated_any():
    result = build_filter(RecipeFilters(exclude_allergens=["peanut", "milk"]))
    assert result == "not allergens/any(a: search.in(a, 'peanut|milk', '|'))"


def _built(filters: RecipeFilters) -> str:
    result = build_filter(filters)
    assert result is not None
    return result


def test_collection_filters():
    assert "diet_tags/any(t: search.in(t, 'vegan', '|'))" in _built(
        RecipeFilters(diet_tags=["vegan"])
    )
    assert "meal_types/any(m: search.in(m, 'dinner', '|'))" in _built(
        RecipeFilters(meal_types=["dinner"])
    )
    assert "search.in(cuisine, 'thai|italian', '|')" in _built(
        RecipeFilters(cuisines=["thai", "italian"])
    )


def test_numeric_filters_keep_documents_with_no_value():
    """Absence of a stated prep time is not evidence that a recipe is slow;
    dropping those would hide most uploads."""
    result = build_filter(RecipeFilters(max_prep_minutes=30))
    assert result == "(prep_minutes le 30 or prep_minutes eq null)"


def test_clauses_are_combined_with_and():
    result = _built(
        RecipeFilters(
            owner_user_id="7",
            include_public=True,
            diet_tags=["vegan"],
            exclude_allergens=["tree nut"],
            max_prep_minutes=45,
        )
    )
    assert result.count(" and ") == 3
    assert result.startswith("(owner_user_id eq '7' or visibility eq 'public')")


# --- injection -------------------------------------------------------------


def test_escape_doubles_single_quotes():
    assert escape_odata("o'brien") == "o''brien"
    assert escape_odata(42) == "42"


def test_a_quote_in_a_user_id_cannot_terminate_the_filter():
    """Without escaping this would widen the scope to all public content."""
    result = build_filter(RecipeFilters(owner_user_id="1' or visibility eq 'public"))
    assert result == "owner_user_id eq '1'' or visibility eq ''public'"


def test_the_list_delimiter_is_stripped_from_values():
    """A value containing the delimiter would silently become two terms."""
    result = build_filter(RecipeFilters(diet_tags=["veg|an"]))
    assert result == "diet_tags/any(t: search.in(t, 'vegan', '|'))"


def test_blank_values_are_dropped():
    assert build_filter(RecipeFilters(cuisines=["", "  "])) is None


@pytest.mark.parametrize("value", ["drop'); --", "x' or 1 eq 1 or '", "a''b"])
def test_arbitrary_values_stay_inside_their_literal(value):
    result = build_filter(RecipeFilters(owner_user_id=value))
    # Every quote in the interpolated value is doubled, so the literal cannot
    # be closed early.
    assert result is not None
    body = result[len("owner_user_id eq '") : -1]
    assert body == value.replace("'", "''")

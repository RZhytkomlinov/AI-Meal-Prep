"""
Node behaviour: ingredient extraction, the grocery review path and clarify.

These are the nodes that were either broken or absent. None of them calls a
model here - extraction and pantry subtraction are deterministic, and the
review step is pure state handling.
"""

from __future__ import annotations

from agent.graph_schemas import GroceryItem, GroceryList
from agent.nodes.grocery import finalize_node, review_grocery_list_node
from agent.nodes.ingredients import (
    extract_ingredients_node,
    normalise_name,
)

PLAN = {
    "days": [
        {
            "day": "Monday",
            "dinner": {
                "name": "Carbonara",
                "ingredients": [
                    {"name": "spaghetti", "quantity": 400, "unit": "g"},
                    {"name": "pecorino", "quantity": 60, "unit": "g"},
                    {"name": "eggs", "quantity": 4},
                ],
            },
        },
        {
            "day": "Tuesday",
            "dinner": {
                "name": "Cacio e pepe",
                "ingredients": [
                    {"name": "spaghetti", "quantity": 200, "unit": "g"},
                    {"name": "pecorino", "quantity": 100, "unit": "g"},
                ],
            },
        },
    ]
}


# --- ingredient extraction -------------------------------------------------


def test_extraction_populates_pending_ingredients():
    """The grocery node used to read a key nothing ever wrote, so the
    shopping list was always empty."""
    result = extract_ingredients_node({"week_plan": PLAN, "pantry": {"items": []}})
    assert result["pending_ingredients"]
    names = {item["name"] for item in result["pending_ingredients"]}
    assert names == {"spaghetti", "pecorino", "eggs"}


def test_extraction_sums_across_the_week():
    result = extract_ingredients_node({"week_plan": PLAN, "pantry": {"items": []}})
    by_name = {item["name"]: item for item in result["pending_ingredients"]}
    assert by_name["spaghetti"]["quantity"] == 600
    assert by_name["pecorino"]["quantity"] == 160


def test_extraction_records_which_meals_need_each_item():
    result = extract_ingredients_node({"week_plan": PLAN, "pantry": {"items": []}})
    by_name = {item["name"]: item for item in result["pending_ingredients"]}
    assert by_name["eggs"]["used_in"] == ["Monday dinner"]
    assert by_name["spaghetti"]["used_in"] == ["Monday dinner", "Tuesday dinner"]


def test_extraction_subtracts_the_pantry():
    result = extract_ingredients_node(
        {"week_plan": PLAN, "pantry": {"items": [{"name": "Eggs"}, {"name": "spaghetti"}]}}
    )
    names = {item["name"] for item in result["pending_ingredients"]}
    assert names == {"pecorino"}
    assert result["grocery_list"]["already_in_pantry"] == ["eggs", "spaghetti"]


def test_pantry_items_may_be_plain_strings():
    result = extract_ingredients_node({"week_plan": PLAN, "pantry": {"items": ["eggs"]}})
    names = {item["name"] for item in result["pending_ingredients"]}
    assert "eggs" not in names


def test_extraction_carries_citations():
    plan = {
        "days": [
            {
                "day": "Monday",
                "dinner": {"name": "A", "ingredients": [], "source_recipe_id": "doc-1"},
            }
        ]
    }
    result = extract_ingredients_node({"week_plan": plan, "pantry": {}})
    assert result["citations"] == ["doc-1"]


def test_extraction_on_a_missing_or_invalid_plan():
    assert extract_ingredients_node({})["pending_ingredients"] == []
    assert extract_ingredients_node({"week_plan": {"days": "junk"}})["pending_ingredients"] == []


def test_normalise_name_strips_preparation_words():
    assert normalise_name("fresh chopped tomatoes") == "tomato"
    assert normalise_name("boneless skinless chicken breast") == "chicken breast"
    assert normalise_name("Extra Virgin Olive Oil") == "olive oil"


def test_a_vaguer_pantry_entry_does_not_cover_a_specific_ingredient():
    """Having generic "oil" must not mark "sesame oil" as in stock - marking
    something in stock when it is not is what strands the user mid-recipe."""
    plan = {
        "days": [
            {
                "day": "Monday",
                "dinner": {"name": "A", "ingredients": [{"name": "sesame oil"}]},
            }
        ]
    }
    result = extract_ingredients_node({"week_plan": plan, "pantry": {"items": ["oil"]}})
    assert [item["name"] for item in result["pending_ingredients"]] == ["sesame oil"]


def test_a_more_specific_pantry_entry_does_cover_a_generic_ingredient():
    plan = {"days": [{"day": "Monday", "dinner": {"name": "A", "ingredients": [{"name": "oil"}]}}]}
    result = extract_ingredients_node({"week_plan": plan, "pantry": {"items": ["olive oil"]}})
    assert result["pending_ingredients"] == []


# --- grocery review --------------------------------------------------------


def _review(decision, monkeypatch, state=None):
    """Run the review node with interrupt() stubbed to return a decision."""
    monkeypatch.setattr("agent.nodes.grocery.interrupt", lambda _payload: decision)
    base = {
        "grocery_list": GroceryList.priced(
            [GroceryItem(name="spaghetti", estimated_price=1.2)]
        ).model_dump(),
        "estimated_cost": 1.2,
    }
    base.update(state or {})
    return review_grocery_list_node(base)


def test_approval_is_recorded(monkeypatch):
    result = _review({"action": "approve"}, monkeypatch)
    assert result["grocery_review_status"] == "approved"


def test_edits_are_saved_not_discarded(monkeypatch):
    """The old "edited" branch routed back to build_grocery_list, which
    rebuilt the list from the plan and threw the edits away."""
    edited = GroceryList(
        items=[
            GroceryItem(name="spaghetti", estimated_price=1.2),
            GroceryItem(name="parmesan", estimated_price=3.5),
        ]
    ).model_dump()

    result = _review({"action": "edit", "edited_list": edited}, monkeypatch)

    assert result["grocery_review_status"] == "edited"
    names = [item["name"] for item in result["grocery_list"]["items"]]
    assert names == ["spaghetti", "parmesan"]


def test_the_total_is_recomputed_from_the_edited_list(monkeypatch):
    """A user removing an item should not still be quoted the old total."""
    edited = GroceryList(items=[GroceryItem(name="rice", estimated_price=2.0)]).model_dump()
    result = _review({"action": "edit", "edited_list": edited}, monkeypatch)
    assert result["estimated_cost"] == 2.0


def test_an_edit_with_no_list_falls_back_to_approval(monkeypatch):
    result = _review({"action": "edit"}, monkeypatch)
    assert result["grocery_review_status"] == "approved"


def test_an_invalid_edited_list_keeps_the_original(monkeypatch):
    result = _review({"action": "edit", "edited_list": {"items": "junk"}}, monkeypatch)
    assert result["grocery_review_status"] == "approved"


def test_a_non_dict_resume_value_is_treated_as_approval(monkeypatch):
    result = _review("yes please", monkeypatch)
    assert result["grocery_review_status"] == "approved"


def test_finalize_preserves_the_review_status():
    assert finalize_node({"grocery_review_status": "edited"})["grocery_review_status"] == "edited"
    assert finalize_node({})["grocery_review_status"] == "approved"

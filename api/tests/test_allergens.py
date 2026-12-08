"""
Allergen matching.

This is the most safety-relevant logic in the project, so the cases are
written as data: every false positive the substring approach produced, and
every false negative it missed.
"""

from __future__ import annotations

import pytest

from rags.allergens import (
    CANONICAL_ALLERGENS,
    detect_allergens,
    find_violations,
    ingredient_contains,
    normalise_allergen,
)

# Ingredients that must NOT be flagged. Every one of these is a false positive
# produced by `if allergy in ingredient`.
FALSE_POSITIVES = [
    ("coconut milk", "tree nut"),
    ("coconut milk", "milk"),
    ("coconut cream", "milk"),
    ("nutmeg", "tree nut"),
    ("butternut squash", "tree nut"),
    ("water chestnut", "tree nut"),
    ("peanut butter", "tree nut"),
    ("peanut butter", "milk"),
    ("cocoa butter", "milk"),
    ("shea butter", "milk"),
    ("almond milk", "milk"),
    ("oat milk", "milk"),
    ("soy milk", "milk"),
    ("cream of tartar", "milk"),
    ("eggplant", "egg"),
    ("rice flour", "gluten"),
    ("almond flour", "gluten"),
    ("buckwheat flour", "gluten"),
    ("rice noodles", "gluten"),
    ("tamari", "gluten"),
    ("oyster mushrooms", "shellfish"),
    ("red wine vinegar", "alcohol"),
    ("turkey bacon", "pork"),
]

# Ingredients that MUST be flagged. These are the dangerous misses.
FALSE_NEGATIVES = [
    ("satay sauce", "peanut"),
    ("groundnut oil", "peanut"),
    ("arachis oil", "peanut"),
    ("ghee", "milk"),
    ("paneer", "milk"),
    ("casein", "milk"),
    ("whey protein", "milk"),
    ("buttermilk", "milk"),
    ("mayonnaise", "egg"),
    ("meringue", "egg"),
    ("aioli", "egg"),
    ("worcestershire sauce", "fish"),
    ("anchovy fillets", "fish"),
    ("fish sauce", "fish"),
    ("tahini", "sesame"),
    ("hummus", "sesame"),
    ("halva", "sesame"),
    ("prosciutto", "pork"),
    ("guanciale", "pork"),
    ("chorizo", "pork"),
    ("marzipan", "tree nut"),
    ("frangipane", "tree nut"),
    ("panko breadcrumbs", "gluten"),
    ("semolina", "gluten"),
    ("couscous", "gluten"),
    ("miso paste", "soy"),
    ("edamame", "soy"),
    ("calamari", "shellfish"),
    ("langoustine", "shellfish"),
]

# "X-free" declarations name the allergen in order to deny it.
FREE_FROM = [
    ("gluten-free bread", "gluten"),
    ("gluten free pasta", "gluten"),
    ("dairy-free spread", "milk"),
    ("nut-free chocolate spread", "tree nut"),
    ("free from gluten crackers", "gluten"),
    ("non-alcoholic beer", "alcohol"),
    ("vegan cheese", "milk"),
    ("vegan mayonnaise", "egg"),
]


@pytest.mark.parametrize(("ingredient", "allergen"), FALSE_POSITIVES)
def test_does_not_flag_unrelated_ingredients(ingredient, allergen):
    assert ingredient_contains(allergen, ingredient) is False


@pytest.mark.parametrize(("ingredient", "allergen"), FALSE_NEGATIVES)
def test_flags_derived_and_hidden_forms(ingredient, allergen):
    assert ingredient_contains(allergen, ingredient) is True


@pytest.mark.parametrize(("ingredient", "allergen"), FREE_FROM)
def test_free_from_declarations_are_not_matches(ingredient, allergen):
    assert ingredient_contains(allergen, ingredient) is False


def test_vegan_does_not_clear_plant_allergens():
    """Vegan means no animal products. It says nothing about gluten or nuts."""
    line = "vegan brownie with wheat flour, almonds and soy lecithin"
    assert ingredient_contains("milk", line) is False
    assert ingredient_contains("egg", line) is False
    assert ingredient_contains("gluten", line) is True
    assert ingredient_contains("tree nut", line) is True
    assert ingredient_contains("soy", line) is True


def test_matching_is_case_insensitive():
    assert ingredient_contains("peanut", "PEANUT Butter") is True
    assert ingredient_contains("milk", "Cheddar Cheese") is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Nuts", "tree nut"),
        ("nut", "tree nut"),
        ("dairy", "milk"),
        ("Lactose", "milk"),
        ("Peanuts", "peanut"),
        ("coeliac", "gluten"),
        ("celiac", "gluten"),
        ("wheat", "gluten"),
        ("SOYA", "soy"),
        ("shrimp", "shellfish"),
        ("crustaceans", "shellfish"),
        ("milk", "milk"),
    ],
)
def test_normalise_maps_user_input_to_canonical(raw, expected):
    assert normalise_allergen(raw) == expected


def test_normalise_returns_none_for_unknown_terms():
    """None rather than a guess: the caller keeps the raw string as an opaque
    term instead of silently dropping the constraint."""
    assert normalise_allergen("unicorn") is None
    assert normalise_allergen("   ") is None


def test_detect_allergens_on_a_real_ingredient_list():
    carbonara = [
        "400g spaghetti",
        "150g guanciale, diced",
        "4 egg yolks",
        "60g pecorino romano, grated",
        "black pepper",
    ]
    assert detect_allergens(carbonara) == ["egg", "gluten", "milk", "pork"]


def test_detect_allergens_evaluates_each_line_independently():
    """One line's "vegan" or "gluten-free" must not clear the whole recipe."""
    assert detect_allergens(["400g spaghetti", "vegan cheese", "tofu"]) == ["gluten", "soy"]
    assert detect_allergens(["gluten-free pasta", "parmesan", "2 eggs"]) == ["egg", "milk"]


def test_detect_allergens_accepts_a_string():
    assert detect_allergens("2 eggs\n100g butter") == ["egg", "milk"]


def test_detect_allergens_on_empty_input():
    assert detect_allergens([]) == []
    assert detect_allergens("") == []


def test_find_violations_reports_the_offending_lines():
    """The guard needs the specific lines so it can give the generator usable
    feedback rather than "try again"."""
    violations = find_violations(
        ["dairy", "nuts"],
        ["400g spaghetti", "60g pecorino romano", "black pepper"],
    )
    assert violations == {"milk": ["60g pecorino romano"]}


def test_find_violations_empty_when_clean():
    assert find_violations(["peanut"], ["rice", "chicken breast"]) == {}


def test_find_violations_keeps_unknown_allergies_as_literal_terms():
    """An allergy we have no taxonomy for still has to be honoured."""
    violations = find_violations(["jackfruit"], ["200g jackfruit", "rice"])
    assert violations == {"jackfruit": ["200g jackfruit"]}


def test_canonical_list_is_not_empty_and_is_lowercase():
    assert CANONICAL_ALLERGENS
    assert all(name == name.lower() for name in CANONICAL_ALLERGENS)

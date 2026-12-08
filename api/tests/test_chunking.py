"""
Recipe-aware chunking.

The behaviour being protected: an ingredient list stays in one piece, and
every chunk carries the recipe title so it is retrievable as part of that
recipe rather than as anonymous pantry text.
"""

from __future__ import annotations

from rags.chunking import chunk_file, chunk_recipe, parse_recipe, split_documents

MARKDOWN = """# Spaghetti Carbonara

Serves 4. Ready in 20 minutes.

## Ingredients
- 400g spaghetti
- 150g guanciale
- 4 egg yolks
- 60g pecorino romano

## Method
Boil the pasta until al dente.
Render the guanciale until crisp.

## Notes
Never add cream.

# Thai Green Curry

## Ingredients
- 3 tbsp green curry paste
- 400ml coconut milk

## Method
Fry the paste, add the coconut milk, simmer 15 minutes.
"""


def test_splits_a_file_into_one_block_per_recipe():
    """A collection indexed as one document would make every query match the
    whole file."""
    assert len(split_documents(MARKDOWN)) == 2


def test_splits_on_setext_headings_and_horizontal_rules():
    text = (
        "Pancakes\n========\nIngredients:\n200g flour\n2 eggs\n"
        "\n***\n\nWaffles\n=======\nIngredients:\n200g flour\n1 egg\n"
    )
    titles = [parse_recipe(block).title for block in split_documents(text)]
    assert titles == ["Pancakes", "Waffles"]


def test_parses_sections_from_headings():
    recipe = parse_recipe(split_documents(MARKDOWN)[0])
    assert recipe.title == "Spaghetti Carbonara"
    assert recipe.ingredients == [
        "400g spaghetti",
        "150g guanciale",
        "4 egg yolks",
        "60g pecorino romano",
    ]
    assert "al dente" in recipe.steps
    assert "Never add cream" in recipe.notes


def test_extracts_time_and_servings_from_prose():
    recipe = parse_recipe(split_documents(MARKDOWN)[0])
    assert recipe.prep_minutes == 20
    assert recipe.servings == 4


def test_infers_ingredients_when_there_are_no_headings():
    """Many uploads are a bare list. Shape is the only signal available."""
    recipe = parse_recipe(
        "Lemon Chicken\n"
        "2 chicken breasts\n"
        "1 lemon\n"
        "3 cloves garlic\n"
        "2 tbsp olive oil\n"
        "Roast at 200C for 35 minutes until golden.\n"
    )
    assert recipe.title == "Lemon Chicken"
    assert len(recipe.ingredients) == 4
    assert "Roast at 200C" in recipe.steps


def test_ingredient_list_is_not_split_across_chunks():
    """The whole reason this module exists."""
    recipe = parse_recipe(split_documents(MARKDOWN)[0])
    chunks = chunk_recipe(recipe)
    ingredient_chunks = [c for c in chunks if c.section == "ingredients"]
    assert len(ingredient_chunks) == 1
    for line in recipe.ingredients:
        assert line in ingredient_chunks[0].text


def test_every_chunk_carries_the_recipe_title():
    """A chunk reading "200g flour, 2 eggs" with no title embeds as generic
    pantry text."""
    recipe = parse_recipe(split_documents(MARKDOWN)[0])
    for chunk in chunk_recipe(recipe):
        assert recipe.title in chunk.text


def test_a_title_only_chunk_exists():
    """So a bare "carbonara" query hits something short and exact instead of
    competing with long bodies."""
    recipe = parse_recipe(split_documents(MARKDOWN)[0])
    chunks = chunk_recipe(recipe)
    assert chunks[0].section == "title"
    assert chunks[0].text == recipe.title


def test_chunk_indexes_are_sequential():
    recipe = parse_recipe(split_documents(MARKDOWN)[0])
    chunks = chunk_recipe(recipe)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


def test_a_long_method_is_split_but_an_unparsed_file_is_not_lost():
    recipe = parse_recipe("Mystery\n" + ("prose that never looks like a list. " * 200))
    chunks = chunk_recipe(recipe, chunk_size=300)
    assert len(chunks) > 1


def test_a_one_line_file_still_produces_a_chunk():
    chunks = chunk_recipe(parse_recipe("Just toast"))
    assert len(chunks) == 1
    assert chunks[0].section == "full"


def test_chunk_file_returns_recipes_with_their_chunks():
    results = chunk_file(MARKDOWN)
    assert len(results) == 2
    titles = [recipe.title for recipe, _ in results]
    assert titles == ["Spaghetti Carbonara", "Thai Green Curry"]
    for _, chunks in results:
        assert chunks


def test_fallback_title_is_used_when_nothing_looks_like_one():
    results = chunk_file("- 2 eggs\n- 100g flour\n- 200ml milk\n", fallback_title="my upload")
    assert results
    assert results[0][0].title == "my upload"

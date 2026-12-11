"""
Allergen taxonomy: canonical allergen names and the ingredient words that
imply them.

Why this exists
---------------
The agent's guard currently does ``if allergy in ingredient`` on raw strings.
That is wrong in both directions:

* **False positives.** "nut" matches coconut, nutmeg and butternut, none of
  which are tree nuts.
* **False negatives.** "peanut" misses satay, groundnut and arachis oil.
  "milk" misses butter, ghee, paneer and casein. These are the dangerous ones.

Matching is therefore word-boundary based against an explicit alias list per
allergen, with negative terms to kill the known false positives. Used at index
time to tag documents (so a search can exclude an allergen before the model
sees a chunk) and, in the next phase, by the guard node that blocks a plan.

This list is deliberately conservative: it covers the 14 allergens that EU
regulation 1169/2011 requires to be declared, plus a few common requests. It
is not medical advice and it is not exhaustive - a user with a severe allergy
must still read the recipe. That caveat belongs in the UI.
"""

from __future__ import annotations

import re
from functools import cache

# canonical name -> (aliases that imply it, terms that must NOT be treated as it)
_TAXONOMY: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "peanut": (
        (
            "peanut",
            "peanuts",
            "peanut butter",
            "groundnut",
            "groundnuts",
            "arachis",
            "satay",
            "sate sauce",
            "monkey nut",
        ),
        (),
    ),
    "tree nut": (
        (
            "almond",
            "almonds",
            "hazelnut",
            "hazelnuts",
            "walnut",
            "walnuts",
            "cashew",
            "cashews",
            "pecan",
            "pecans",
            "pistachio",
            "pistachios",
            "macadamia",
            "brazil nut",
            "pine nut",
            "pine nuts",
            "praline",
            "marzipan",
            "frangipane",
            "nutella",
            "amaretto",
            "almond flour",
            "almond milk",
            "nut butter",
            "mixed nuts",
            "chestnut",
        ),
        # Botanically not tree nuts, and the usual substring casualties.
        ("coconut", "nutmeg", "butternut", "water chestnut", "peanut"),
    ),
    "milk": (
        (
            "milk",
            "butter",
            "buttermilk",
            "cream",
            "creme fraiche",
            "cheese",
            "yoghurt",
            "yogurt",
            "ghee",
            "paneer",
            "ricotta",
            "mozzarella",
            "parmesan",
            "pecorino",
            "mascarpone",
            "custard",
            "casein",
            "caseinate",
            "whey",
            "lactose",
            "condensed milk",
            "evaporated milk",
            "curd",
            "kefir",
            "quark",
            "halloumi",
            "feta",
            "brie",
            "cheddar",
            "creme anglaise",
            "dulce de leche",
        ),
        (
            "coconut milk",
            "almond milk",
            "soy milk",
            "soya milk",
            "oat milk",
            "rice milk",
            "cashew milk",
            "milk thistle",
            "peanut butter",
            "nut butter",
            "cocoa butter",
            "shea butter",
            "apple butter",
            "coconut cream",
            "cream of tartar",
        ),
    ),
    "egg": (
        (
            "egg",
            "eggs",
            "egg white",
            "egg yolk",
            "albumen",
            "albumin",
            "mayonnaise",
            "mayo",
            "meringue",
            "aioli",
            "hollandaise",
            "frittata",
            "omelette",
            "omelet",
            "custard",
            "egg noodle",
        ),
        ("eggplant", "egg plant"),
    ),
    "gluten": (
        (
            "wheat",
            "flour",
            "bread",
            "breadcrumb",
            "breadcrumbs",
            "pasta",
            "spaghetti",
            "macaroni",
            "penne",
            "tagliatelle",
            "noodle",
            "noodles",
            "barley",
            "rye",
            "spelt",
            "semolina",
            "couscous",
            "bulgur",
            "farro",
            "seitan",
            "malt",
            "cracker",
            "crackers",
            "pastry",
            "filo",
            "puff pastry",
            "croutons",
            "panko",
            "orzo",
            "lasagne",
            "lasagna",
            "tortilla",
            "pita",
            "naan",
            "beer",
            "soy sauce",
            "digestive biscuit",
            "biscuit",
            "cake",
            "brioche",
        ),
        (
            "rice flour",
            "almond flour",
            "corn flour",
            "cornflour",
            "coconut flour",
            "chickpea flour",
            "gluten free",
            "gluten-free",
            "buckwheat",
            "rice noodle",
            "rice noodles",
            "glass noodle",
            "tamari",
            "corn tortilla",
            "potato flour",
        ),
    ),
    "soy": (
        (
            "soy",
            "soya",
            "soybean",
            "soy bean",
            "soy sauce",
            "tofu",
            "tempeh",
            "edamame",
            "miso",
            "tamari",
            "soy lecithin",
            "textured vegetable protein",
            "tvp",
            "hoisin",
        ),
        (),
    ),
    "fish": (
        (
            "fish",
            "salmon",
            "tuna",
            "cod",
            "haddock",
            "anchovy",
            "anchovies",
            "sardine",
            "sardines",
            "mackerel",
            "trout",
            "sea bass",
            "halibut",
            "fish sauce",
            "worcestershire",
            "nam pla",
            "bonito",
            "surimi",
            "caviar",
            "roe",
            "pollock",
            "tilapia",
            "snapper",
        ),
        ("shellfish", "fish-free"),
    ),
    "shellfish": (
        (
            "shellfish",
            "prawn",
            "prawns",
            "shrimp",
            "crab",
            "lobster",
            "crayfish",
            "langoustine",
            "scampi",
            "krill",
            "mussel",
            "mussels",
            "clam",
            "clams",
            "oyster",
            "oysters",
            "scallop",
            "scallops",
            "squid",
            "calamari",
            "octopus",
            "cockle",
            "whelk",
            "snail",
            "escargot",
            "crustacean",
            "mollusc",
            "mollusk",
        ),
        ("oyster mushroom", "oyster sauce substitute"),
    ),
    "sesame": (
        ("sesame", "tahini", "tahina", "hummus", "houmous", "halva", "gomashio", "za'atar"),
        (),
    ),
    "mustard": (("mustard", "dijon", "wholegrain mustard", "mustard seed"), ()),
    "celery": (("celery", "celeriac", "celery salt", "celery seed"), ()),
    "lupin": (("lupin", "lupine", "lupin flour"), ()),
    "sulphite": (
        ("sulphite", "sulfite", "sulphur dioxide", "sulfur dioxide", "e220", "e221"),
        (),
    ),
    "coconut": (
        ("coconut", "coconut milk", "coconut cream", "coconut oil", "desiccated coconut"),
        (),
    ),
    "pork": (
        (
            "pork",
            "bacon",
            "ham",
            "prosciutto",
            "pancetta",
            "guanciale",
            "chorizo",
            "lard",
            "gammon",
            "salami",
            "pepperoni",
            "sausage",
            "speck",
            "jamon",
            "pulled pork",
        ),
        ("turkey bacon", "beef sausage", "chicken sausage", "vegan sausage"),
    ),
    "beef": (
        ("beef", "steak", "mince", "ground beef", "brisket", "veal", "oxtail", "bresaola"),
        ("beef-free",),
    ),
    "alcohol": (
        (
            "wine",
            "beer",
            "brandy",
            "rum",
            "vodka",
            "whisky",
            "whiskey",
            "sherry",
            "vermouth",
            "marsala",
            "kirsch",
            "cognac",
            "liqueur",
            "bourbon",
            "sake",
            "alcohol",
        ),
        # Vinegars are not alcoholic despite the name.
        (
            "wine vinegar",
            "rice wine vinegar",
            "red wine vinegar",
            "white wine vinegar",
            "cider vinegar",
        ),
    ),
}

CANONICAL_ALLERGENS: tuple[str, ...] = tuple(_TAXONOMY)

# Free-text an allergy might be recorded as -> canonical name.
_USER_INPUT_ALIASES: dict[str, str] = {
    "nut": "tree nut",
    "nuts": "tree nut",
    "tree nuts": "tree nut",
    "treenut": "tree nut",
    "peanuts": "peanut",
    "dairy": "milk",
    "lactose": "milk",
    "milk protein": "milk",
    "cheese": "milk",
    "eggs": "egg",
    "wheat": "gluten",
    "coeliac": "gluten",
    "celiac": "gluten",
    "soya": "soy",
    "soybean": "soy",
    "crustacean": "shellfish",
    "crustaceans": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "seafood": "shellfish",
    "sulfites": "sulphite",
    "sulphites": "sulphite",
    "sesame seeds": "sesame",
    "pig": "pork",
}


def normalise_allergen(raw: str) -> str | None:
    """Map a user-entered allergy onto a canonical name.

    Returns ``None`` for something we have no taxonomy for; the caller should
    keep the raw string as an opaque term rather than silently dropping it.
    """
    cleaned = re.sub(r"[^a-z\s-]", "", raw.strip().lower()).strip()
    if not cleaned:
        return None
    if cleaned in _TAXONOMY:
        return cleaned
    if cleaned in _USER_INPUT_ALIASES:
        return _USER_INPUT_ALIASES[cleaned]
    singular = cleaned[:-1] if cleaned.endswith("s") else cleaned
    if singular in _TAXONOMY:
        return singular
    return _USER_INPUT_ALIASES.get(singular)


# "Free-from" declarations. A line saying "gluten-free bread" or
# "non-alcoholic beer" names the allergen precisely in order to deny it, so a
# plain alias match reads it backwards. Checked before anything else.
_FREE_FROM_TERMS: dict[str, tuple[str, ...]] = {
    "milk": ("dairy", "milk", "lactose"),
    "gluten": ("gluten", "wheat"),
    "tree nut": ("nut", "nuts", "tree nut"),
    "peanut": ("peanut",),
    "egg": ("egg",),
    "soy": ("soy", "soya"),
    "fish": ("fish",),
    "shellfish": ("shellfish", "seafood"),
    "sesame": ("sesame",),
    "coconut": ("coconut",),
    "pork": ("pork",),
    "beef": ("beef",),
    "alcohol": ("alcohol",),
    "sulphite": ("sulphite", "sulfite"),
    "mustard": ("mustard",),
    "celery": ("celery",),
    "lupin": ("lupin",),
}


# "vegan" implies the absence of animal-derived allergens only. It says
# nothing about gluten, nuts, soy or sesame, so it must not suppress those.
_VEGAN_EXCLUDES = frozenset({"milk", "egg", "fish", "shellfish", "pork", "beef"})


@cache
def _free_from_pattern(allergen: str) -> re.Pattern[str]:
    terms = _FREE_FROM_TERMS.get(allergen, (allergen,))
    alternation = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    return re.compile(
        # "dairy-free", "free from gluten", "no added sesame", "non-alcoholic"
        rf"(?:(?:{alternation})[\s-]*free)"
        rf"|(?:free[\s-]*(?:of|from)[\s-]*(?:{alternation}))"
        rf"|(?:no[\s-]+(?:added[\s-]+)?(?:{alternation})\b)"
        rf"|(?:non[\s-]*(?:{alternation})ic)"
        + (r"|(?:\bvegan\b)" if allergen in _VEGAN_EXCLUDES else ""),
        re.IGNORECASE,
    )


@cache
def _patterns(allergen: str) -> tuple[re.Pattern[str], re.Pattern[str] | None]:
    """Compile word-boundary alternations for an allergen's aliases.

    Longest alias first so "peanut butter" is considered before "butter".
    """
    aliases, negatives = _TAXONOMY[allergen]
    positive = re.compile(
        r"(?<![a-z])(?:"
        + "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
        + r")(?![a-z])",
        re.IGNORECASE,
    )
    # A negative term also swallows the positive aliases that qualify it, so
    # "buckwheat" clears the whole of "buckwheat flour" and "buckwheat
    # noodles" rather than leaving a bare "flour" behind for the positive
    # pattern to match. Only adjacent words are consumed: a comma or a
    # conjunction ends the run, so "buckwheat, wheat flour" still reports
    # gluten.
    positive_src = "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
    negative = (
        re.compile(
            r"(?:"
            + "|".join(re.escape(n) for n in sorted(negatives, key=len, reverse=True))
            + r")"
            + rf"(?:[\s-]+(?:{positive_src})(?![a-z]))*",
            re.IGNORECASE,
        )
        if negatives
        else None
    )
    return positive, negative


def ingredient_contains(allergen: str, ingredient: str) -> bool:
    """Whether one ingredient line implies one canonical allergen.

    Negative terms are removed from the text before the positive match, so
    "coconut milk" is not milk and "almond flour" is not gluten.
    """
    # "gluten-free bread" is a denial of gluten, not a declaration of it.
    if _free_from_pattern(allergen).search(ingredient):
        return False

    if allergen not in _TAXONOMY:
        # Unknown term: fall back to a word-boundary match on the raw string
        # rather than a substring, which is what caused the false positives.
        return bool(re.search(rf"(?<![a-z]){re.escape(allergen)}(?![a-z])", ingredient, re.I))

    positive, negative = _patterns(allergen)
    text = ingredient
    if negative is not None:
        text = negative.sub(" ", text)
    return bool(positive.search(text))


def detect_allergens(ingredients: list[str] | str) -> list[str]:
    """Canonical allergens present in an ingredient list or block of text.

    Deterministic on purpose. Running this at index time means a search can
    exclude an allergen with a server-side filter, so an unsafe chunk never
    reaches the model at all.
    """
    lines = ingredients if isinstance(ingredients, list) else ingredients.splitlines()
    lines = [line for line in lines if line.strip()]
    if not lines:
        return []

    # Evaluated per line, not against the joined text: otherwise one line
    # reading "vegan cheese" would suppress the gluten in another line's
    # spaghetti, and a "gluten-free" note would clear the whole recipe.
    found = {
        allergen for allergen in _TAXONOMY for line in lines if ingredient_contains(allergen, line)
    }
    return sorted(found)


def find_violations(allergies: list[str], ingredients: list[str] | str) -> dict[str, list[str]]:
    """Map each violated allergy to the ingredient lines that violate it.

    Returning the offending lines (not just a boolean) lets the guard node
    give the generator specific feedback instead of "try again".
    """
    lines = ingredients if isinstance(ingredients, list) else ingredients.splitlines()
    violations: dict[str, list[str]] = {}

    for raw in allergies:
        canonical = normalise_allergen(raw) or raw.strip().lower()
        if not canonical:
            continue
        offending = [
            line.strip() for line in lines if line.strip() and ingredient_contains(canonical, line)
        ]
        if offending:
            violations[canonical] = offending

    return violations

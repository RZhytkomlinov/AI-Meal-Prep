"""
Recipe-aware chunking.

The first version used ``RecursiveCharacterTextSplitter(chunk_size=800)``
directly on the whole file. That is the wrong unit for recipes, in two ways:

1. **It cuts ingredient lists in half.** An ingredient list is the single most
   important span in a recipe - it is what the allergen filter and
   "what can I make with X" queries hit - and a character window will split it
   mid-list, so neither half retrieves well.
2. **It loses the title.** A chunk reading "200g flour, 2 eggs, pinch of salt"
   with nothing else embeds as generic pantry text. Which recipe it belongs to
   is the most useful retrieval signal available, and it was being discarded.

So: split a file into recipes, split each recipe into its natural sections,
and prepend the recipe title to every chunk before embedding. Long method
sections still get a character splitter, because at that point character
windows are a reasonable unit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from langchain_text_splitters import RecursiveCharacterTextSplitter

Section = str  # one of rags.index_schema.SECTIONS

# --- heading detection -----------------------------------------------------

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_SETEXT_UNDERLINE = re.compile(r"^(={3,}|-{3,})$")
_RECIPE_SEPARATOR = re.compile(r"^\s*(\*{3,}|-{3,}|_{3,})\s*$")

_INGREDIENT_HEADINGS = (
    "ingredient",
    "you will need",
    "you'll need",
    "shopping list",
    "what you need",
    "for the",
    "components",
)
_STEP_HEADINGS = (
    "method",
    "instruction",
    "direction",
    "step",
    "preparation",
    "how to make",
    "procedure",
)
_NOTE_HEADINGS = (
    "note",
    "tip",
    "variation",
    "serving suggestion",
    "storage",
    "nutrition",
    "substitution",
)

# A line that looks like an ingredient: leading quantity, fraction, bullet, or
# a measurement word. Used when a file has no headings at all.
_QUANTITY_START = re.compile(
    r"^\s*(?:[-*•‣◦]\s*)?"
    r"(?:\d+[\d/.,¼-¾\s]*|[¼-¾]|a |an |one |two |three |half )",
    re.IGNORECASE,
)
_UNITS = re.compile(
    r"\b(g|kg|mg|oz|lb|lbs|ml|l|cl|dl|tsp|tbsp|tblsp|cup|cups|clove|cloves|"
    r"slice|slices|pinch|dash|can|cans|tin|tins|handful|sprig|sprigs|stick|"
    r"sticks|bunch|packet|gram|grams|ounce|ounces|pound|pounds|litre|liter|"
    r"millilitre|milliliter|teaspoon|tablespoon)\b",
    re.IGNORECASE,
)
_TIME = re.compile(r"\b(\d+)\s*(min|mins|minute|minutes|hour|hours|hr|hrs)\b", re.IGNORECASE)
_SERVINGS = re.compile(r"\b(?:serves|servings|yield[s]?|makes)\b[:\s]*(\d+)", re.IGNORECASE)


@dataclass(slots=True)
class RecipeChunk:
    text: str
    section: Section
    chunk_index: int


@dataclass(slots=True)
class ParsedRecipe:
    title: str
    ingredients: list[str] = field(default_factory=list)
    steps: str = ""
    notes: str = ""
    prep_minutes: int | None = None
    servings: int | None = None
    # Everything that did not land in a recognised section.
    preamble: str = ""

    @property
    def full_text(self) -> str:
        parts = [self.title]
        if self.ingredients:
            parts.append("Ingredients:\n" + "\n".join(self.ingredients))
        if self.steps:
            parts.append("Method:\n" + self.steps)
        if self.notes:
            parts.append("Notes:\n" + self.notes)
        if self.preamble:
            parts.append(self.preamble)
        return "\n\n".join(p for p in parts if p.strip())


def _classify_heading(text: str) -> Section | None:
    """Map a heading to a section, or None if it is a recipe title."""
    lowered = text.lower().strip().rstrip(":")
    if any(lowered.startswith(h) or h in lowered for h in _INGREDIENT_HEADINGS):
        return "ingredients"
    if any(lowered.startswith(h) or h in lowered for h in _STEP_HEADINGS):
        return "steps"
    if any(lowered.startswith(h) or h in lowered for h in _NOTE_HEADINGS):
        return "notes"
    return None


def _is_heading(line: str, next_line: str | None) -> tuple[bool, str, int]:
    """Return (is_heading, text, level). Level 1-2 starts a new recipe."""
    stripped = line.strip()
    if not stripped:
        return False, "", 0

    match = _MD_HEADING.match(stripped)
    if match:
        return True, match.group(2).strip(), len(match.group(1))

    # Setext: a line underlined with === or ---
    if next_line is not None and _SETEXT_UNDERLINE.match(next_line.strip()):
        return True, stripped, 1 if next_line.strip().startswith("=") else 2

    # A short ALL-CAPS or Title-Case-with-colon line, e.g. "INGREDIENTS" or
    # "Method:". Length-capped so a shouted sentence is not a heading.
    if len(stripped) <= 60:
        if stripped.isupper() and any(c.isalpha() for c in stripped):
            return True, stripped.title(), 3
        if stripped.endswith(":") and len(stripped.split()) <= 5:
            return True, stripped.rstrip(":"), 3

    return False, "", 0


def _looks_like_ingredient(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 160:
        return False
    return bool(_QUANTITY_START.match(stripped)) or bool(_UNITS.search(stripped))


def split_documents(text: str) -> list[str]:
    """Split a file into one block per recipe.

    A file is often a collection, separated either by top-level headings or by
    a horizontal rule. Indexing the collection as one document would make
    every query match the whole file.
    """
    lines = text.splitlines()
    blocks: list[list[str]] = [[]]

    for i, line in enumerate(lines):
        next_line = lines[i + 1] if i + 1 < len(lines) else None

        if _RECIPE_SEPARATOR.match(line) and not (
            next_line is not None and _SETEXT_UNDERLINE.match(line.strip())
        ):
            # A rule that is not a setext underline for the previous line.
            if i == 0 or not lines[i - 1].strip():
                blocks.append([])
                continue

        is_heading, heading_text, level = _is_heading(line, next_line)
        if is_heading and level <= 2 and _classify_heading(heading_text) is None:
            # A new recipe title - but only start a block if the current one
            # already has content, so a leading title does not create an
            # empty block.
            if any(entry.strip() for entry in blocks[-1]):
                blocks.append([])

        blocks[-1].append(line)

    return ["\n".join(block).strip() for block in blocks if "\n".join(block).strip()]


def parse_recipe(block: str, fallback_title: str = "Untitled recipe") -> ParsedRecipe:
    """Pull a recipe's sections out of one text block."""
    lines = block.splitlines()
    title = ""
    current: Section | None = None
    buckets: dict[Section, list[str]] = {"ingredients": [], "steps": [], "notes": []}
    preamble: list[str] = []
    skip_next = False

    for i, line in enumerate(lines):
        if skip_next:
            skip_next = False
            continue
        next_line = lines[i + 1] if i + 1 < len(lines) else None

        is_heading, heading_text, level = _is_heading(line, next_line)
        if is_heading:
            if next_line is not None and _SETEXT_UNDERLINE.match(next_line.strip()):
                skip_next = True
            section = _classify_heading(heading_text)
            if section is None and level <= 2 and not title:
                title = heading_text
                current = None
            elif section is not None:
                current = section
            else:
                # An unclassified sub-heading inside a section stays with it.
                if current:
                    buckets[current].append(heading_text)
                else:
                    preamble.append(heading_text)
            continue

        if not line.strip():
            if current:
                buckets[current].append("")
            continue

        if current:
            buckets[current].append(line.rstrip())
        elif not title and not _looks_like_ingredient(line):
            # First substantial line with no heading becomes the title - but
            # only if it is not itself an ingredient. A file that is a bare
            # list would otherwise be titled "- 2 eggs", and that title is
            # what lands in the search index and in every chunk prefix.
            title = line.strip()
        else:
            preamble.append(line.rstrip())

    # No headings: fall back to shape. Lines that look like quantities are the
    # ingredient list; prose is the method.
    if not buckets["ingredients"] and not buckets["steps"]:
        body = [ln for ln in lines if ln.strip() and ln.strip() != title]
        ingredient_lines = [ln for ln in body if _looks_like_ingredient(ln)]
        other_lines = [ln for ln in body if not _looks_like_ingredient(ln)]
        # Only trust the heuristic when it found a real list.
        if len(ingredient_lines) >= 3:
            buckets["ingredients"] = ingredient_lines
            buckets["steps"] = other_lines
            preamble = []

    ingredients = [
        re.sub(r"^\s*[-*•]\s*", "", ln).strip() for ln in buckets["ingredients"] if ln.strip()
    ]
    steps = "\n".join(buckets["steps"]).strip()
    notes = "\n".join(buckets["notes"]).strip()
    whole = block

    time_match = _TIME.search(whole)
    servings_match = _SERVINGS.search(whole)

    return ParsedRecipe(
        title=(title or fallback_title).strip(),
        ingredients=ingredients,
        steps=steps,
        notes=notes,
        prep_minutes=int(time_match.group(1)) if time_match else None,
        servings=int(servings_match.group(1)) if servings_match else None,
        preamble="\n".join(preamble).strip(),
    )


def chunk_recipe(
    recipe: ParsedRecipe, *, chunk_size: int = 900, chunk_overlap: int = 120
) -> list[RecipeChunk]:
    """Build the chunks to embed for one recipe.

    Every chunk is prefixed with the recipe title, which is what makes an
    ingredient list retrievable as part of *this* recipe rather than as
    anonymous pantry text.
    """
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )
    chunks: list[RecipeChunk] = []

    def add(text: str, section: Section) -> None:
        body = text.strip()
        if not body:
            return
        prefixed = f"{recipe.title}\n\n{body}" if section != "title" else body
        chunks.append(RecipeChunk(text=prefixed, section=section, chunk_index=len(chunks)))

    # A title-only chunk, so a bare "carbonara" query hits something short and
    # exact rather than competing with long bodies.
    add(recipe.title, "title")

    # The ingredient list is kept whole where it fits: splitting it is what we
    # are trying to avoid.
    if recipe.ingredients:
        block = "Ingredients:\n" + "\n".join(recipe.ingredients)
        if len(block) <= chunk_size * 2:
            add(block, "ingredients")
        else:
            for piece in splitter.split_text(block):
                add(piece, "ingredients")

    for piece in splitter.split_text(recipe.steps) if recipe.steps else []:
        add(piece, "steps")

    for piece in splitter.split_text(recipe.notes) if recipe.notes else []:
        add(piece, "notes")

    if recipe.preamble:
        for piece in splitter.split_text(recipe.preamble):
            add(piece, "notes")

    # Nothing parsed into a section (a one-line file, say): index it whole so
    # the upload is still searchable.
    if len(chunks) <= 1:
        chunks = []
        for piece in splitter.split_text(recipe.full_text) or [recipe.title]:
            chunks.append(RecipeChunk(text=piece, section="full", chunk_index=len(chunks)))

    return chunks


def chunk_file(
    text: str,
    *,
    fallback_title: str = "Untitled recipe",
    chunk_size: int = 900,
    chunk_overlap: int = 120,
) -> list[tuple[ParsedRecipe, list[RecipeChunk]]]:
    """Full pipeline for one file: recipes, then chunks per recipe."""
    results = []
    for block in split_documents(text):
        recipe = parse_recipe(block, fallback_title=fallback_title)
        chunks = chunk_recipe(recipe, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        if chunks:
            results.append((recipe, chunks))
    return results

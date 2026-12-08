"""Pure helpers from the retrieval layer: filename safety and OData escaping.

Both are security boundaries, so they are unit-tested rather than left to an
integration run against live AI Search.
"""

from __future__ import annotations

import pytest

from rags.indexer import safe_blob_name
from rags.retriever import _escape


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("pasta.md", "pasta.md"),
        ("my recipe.txt", "my_recipe.txt"),
        ("grandma's stew.md", "grandma_s_stew.md"),
        ("café.md", "caf_.md"),
    ],
)
def test_safe_blob_name_keeps_only_allowed_characters(raw, expected):
    assert safe_blob_name(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "../../etc/passwd",
        "..\\..\\windows\\system32\\config",
        "/absolute/path/recipe.md",
        "subdir/recipe.md",
    ],
)
def test_safe_blob_name_strips_path_components(raw):
    """An upload must not be able to escape the user's blob prefix."""
    result = safe_blob_name(raw)
    assert "/" not in result
    assert "\\" not in result
    assert not result.startswith("..")


def test_safe_blob_name_never_returns_empty():
    assert safe_blob_name("///") == "upload"


def test_escape_doubles_single_quotes():
    """OData string literals escape a quote by doubling it. Without this, a
    crafted value could terminate the filter and widen the search scope."""
    assert _escape("o'brien") == "o''brien"
    assert _escape("1' or visibility eq 'public") == "1'' or visibility eq ''public"


def test_escape_accepts_non_strings():
    assert _escape(42) == "42"

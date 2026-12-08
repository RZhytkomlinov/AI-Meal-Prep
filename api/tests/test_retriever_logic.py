"""
Retriever logic that needs no search service: deduplication and allergen
normalisation.
"""

from __future__ import annotations

from rags.retriever import RecipeRetriever, _canonical


def _document(document_id: str, section: str, content: str, score: float, reranker=None):
    document = {
        "document_id": document_id,
        "id": f"{document_id}_{section}",
        "section": section,
        "title": f"Recipe {document_id}",
        "content": content,
        "@search.score": score,
    }
    if reranker is not None:
        document["@search.reranker_score"] = reranker
    return document


def test_collapse_returns_one_hit_per_recipe():
    """The index holds several chunks per recipe, so a plain top-k returns the
    same dish four times instead of four dishes."""
    documents = [
        _document("a", "title", "Recipe a", 5.0),
        _document("a", "ingredients", "400g pasta", 4.0),
        _document("a", "steps", "boil it", 3.0),
        _document("b", "title", "Recipe b", 2.0),
    ]
    hits = RecipeRetriever._collapse(documents, top_k=5)
    assert [hit.document_id for hit in hits] == ["a", "b"]


def test_collapse_keeps_the_best_chunk_and_attaches_the_rest():
    documents = [
        _document("a", "steps", "lower scoring", 1.0),
        _document("a", "ingredients", "higher scoring", 9.0),
    ]
    hits = RecipeRetriever._collapse(documents, top_k=5)
    assert hits[0].content == "higher scoring"
    assert hits[0].section == "ingredients"
    assert "lower scoring" in hits[0].extra_chunks


def test_collapse_respects_top_k():
    documents = [_document(str(i), "title", "x", float(10 - i)) for i in range(8)]
    assert len(RecipeRetriever._collapse(documents, top_k=3)) == 3


def test_collapse_orders_by_reranker_score_when_present():
    """When the service reranked, that is the ordering to honour - the raw
    BM25 score is no longer the ranking signal."""
    documents = [
        _document("a", "title", "x", 9.0, reranker=0.1),
        _document("b", "title", "y", 1.0, reranker=3.9),
    ]
    hits = RecipeRetriever._collapse(documents, top_k=5)
    assert [hit.document_id for hit in hits] == ["b", "a"]


def test_collapse_caps_extra_chunks():
    documents = [_document("a", "steps", f"chunk {i}", 10.0 - i) for i in range(8)]
    hits = RecipeRetriever._collapse(documents, top_k=5)
    assert len(hits[0].extra_chunks) <= 3


def test_collapse_handles_an_empty_result():
    assert RecipeRetriever._collapse([], top_k=5) == []


def test_collapse_falls_back_to_id_when_document_id_is_absent():
    hits = RecipeRetriever._collapse(
        [{"id": "lone", "content": "x", "@search.score": 1.0}], top_k=5
    )
    assert hits[0].document_id == "lone"


def test_citation_prefers_the_filename():
    hits = RecipeRetriever._collapse(
        [{**_document("a", "title", "x", 1.0), "filename": "carbonara.md"}], top_k=1
    )
    assert hits[0].citation() == "Recipe a (carbonara.md)"


# --- allergen normalisation ------------------------------------------------


def test_canonical_maps_user_terms():
    assert _canonical(["Nuts", "dairy"]) == ["milk", "tree nut"]


def test_canonical_keeps_unknown_terms_rather_than_dropping_them():
    """Dropping an unrecognised allergy would quietly widen the search, which
    is the wrong direction for a safety filter."""
    assert _canonical(["jackfruit"]) == ["jackfruit"]


def test_canonical_deduplicates():
    assert _canonical(["nuts", "tree nut", "NUTS"]) == ["tree nut"]


def test_canonical_on_empty_input():
    assert _canonical(None) == []
    assert _canonical([]) == []
    assert _canonical(["", "  "]) == []

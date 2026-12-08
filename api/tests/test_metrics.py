"""Retrieval metrics."""

from __future__ import annotations

import pytest

from evals.metrics import (
    QueryScore,
    RunSummary,
    hit_at_k,
    markdown_table,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)


def test_recall_at_k():
    assert recall_at_k(["a", "b", "c"], {"a", "b"}, 3) == 1.0
    assert recall_at_k(["a", "x", "y"], {"a", "b"}, 3) == 0.5
    assert recall_at_k(["x"], {"a"}, 3) == 0.0


def test_recall_with_no_relevant_documents_is_zero_not_an_error():
    assert recall_at_k(["a"], set(), 3) == 0.0


def test_precision_at_k():
    assert precision_at_k(["a", "x", "y", "z"], {"a"}, 4) == 0.25
    assert precision_at_k(["a"], {"a"}, 0) == 0.0


def test_hit_at_k():
    assert hit_at_k(["x", "a"], {"a"}, 2) == 1.0
    assert hit_at_k(["x", "a"], {"a"}, 1) == 0.0


@pytest.mark.parametrize(
    ("retrieved", "expected"),
    [(["a"], 1.0), (["x", "a"], 0.5), (["x", "y", "a"], 1 / 3), (["x"], 0.0)],
)
def test_reciprocal_rank(retrieved, expected):
    assert reciprocal_rank(retrieved, {"a"}) == pytest.approx(expected)


def test_ndcg_is_rank_sensitive_where_recall_is_not():
    """The reason nDCG is reported alongside recall: moving the answer from
    last place to first changes nDCG and leaves recall untouched."""
    first = QueryScore.score("q", "q", ["a", "x", "y", "z", "w"], {"a"})
    last = QueryScore.score("q", "q", ["x", "y", "z", "w", "a"], {"a"})
    assert first.ndcg_at_5 > last.ndcg_at_5
    assert first.recall_at_5 == last.recall_at_5


def test_ndcg_perfect_ranking_is_one():
    assert ndcg_at_k(["a", "b"], {"a", "b"}, 5) == pytest.approx(1.0)


def test_ndcg_with_no_relevant_documents():
    assert ndcg_at_k(["a"], set(), 5) == 0.0


def test_query_score_reports_what_was_missed():
    score = QueryScore.score("q1", "pasta", ["x"], {"a", "b"})
    assert score.missed == {"a", "b"}


def test_run_summary_averages_and_renders():
    scores = [
        QueryScore.score("q1", "a", ["a"], {"a"}),
        QueryScore.score("q2", "b", ["x"], {"b"}),
    ]
    summary = RunSummary(mode="hybrid", scores=scores)
    assert summary.count == 2
    assert summary.mean("mrr") == pytest.approx(0.5)

    table = markdown_table([summary])
    assert "| mode |" in table
    assert "hybrid" in table


def test_run_summary_on_no_scores():
    summary = RunSummary(mode="empty")
    assert summary.mean("mrr") == 0.0
    assert summary.worst() == []


def test_worst_surfaces_the_failures_first():
    scores = [
        QueryScore.score("good", "a", ["a"], {"a"}),
        QueryScore.score("bad", "b", ["x"], {"b"}),
    ]
    summary = RunSummary(mode="hybrid", scores=scores)
    assert [score.query_id for score in summary.worst(1)] == ["bad"]


def test_markdown_table_with_no_summaries():
    assert markdown_table([]) == "(no results)"

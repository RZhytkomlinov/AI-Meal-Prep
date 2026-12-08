"""
Retrieval metrics. Pure functions over ranked id lists, so they are unit
tested without any search service.

Relevance is binary here (a recipe either answers the query or it does not),
which is the honest model for this corpus - there is no graded judgement to
draw on. nDCG is still useful because it is rank-sensitive: moving the right
answer from position 5 to position 1 changes nDCG but not recall.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


def recall_at_k(retrieved: list[str], relevant: set[str], k: int) -> float:
    """Fraction of the relevant set that appears in the top k."""
    if not relevant:
        return 0.0
    return len(set(retrieved[:k]) & relevant) / len(relevant)


def precision_at_k(retrieved: list[str], relevant: set[str], k: int) -> float:
    if k <= 0:
        return 0.0
    return len(set(retrieved[:k]) & relevant) / k


def hit_at_k(retrieved: list[str], relevant: set[str], k: int) -> float:
    """1.0 if anything relevant made the top k. The "did it work at all" metric."""
    return 1.0 if set(retrieved[:k]) & relevant else 0.0


def reciprocal_rank(retrieved: list[str], relevant: set[str]) -> float:
    """1/rank of the first relevant result, 0 if none. Averaged, this is MRR."""
    for position, document_id in enumerate(retrieved, start=1):
        if document_id in relevant:
            return 1.0 / position
    return 0.0


def ndcg_at_k(retrieved: list[str], relevant: set[str], k: int) -> float:
    """Binary-relevance nDCG@k."""
    if not relevant:
        return 0.0
    dcg = sum(
        1.0 / math.log2(position + 1)
        for position, document_id in enumerate(retrieved[:k], start=1)
        if document_id in relevant
    )
    # Ideal: every relevant document packed into the top positions.
    ideal = sum(1.0 / math.log2(position + 1) for position in range(1, min(len(relevant), k) + 1))
    return dcg / ideal if ideal else 0.0


@dataclass(slots=True)
class QueryScore:
    query_id: str
    query: str
    retrieved: list[str]
    relevant: set[str]
    recall_at_3: float = 0.0
    recall_at_5: float = 0.0
    recall_at_10: float = 0.0
    precision_at_5: float = 0.0
    hit_at_1: float = 0.0
    hit_at_5: float = 0.0
    mrr: float = 0.0
    ndcg_at_5: float = 0.0
    ndcg_at_10: float = 0.0

    @classmethod
    def score(
        cls, query_id: str, query: str, retrieved: list[str], relevant: set[str]
    ) -> QueryScore:
        return cls(
            query_id=query_id,
            query=query,
            retrieved=retrieved,
            relevant=relevant,
            recall_at_3=recall_at_k(retrieved, relevant, 3),
            recall_at_5=recall_at_k(retrieved, relevant, 5),
            recall_at_10=recall_at_k(retrieved, relevant, 10),
            precision_at_5=precision_at_k(retrieved, relevant, 5),
            hit_at_1=hit_at_k(retrieved, relevant, 1),
            hit_at_5=hit_at_k(retrieved, relevant, 5),
            mrr=reciprocal_rank(retrieved, relevant),
            ndcg_at_5=ndcg_at_k(retrieved, relevant, 5),
            ndcg_at_10=ndcg_at_k(retrieved, relevant, 10),
        )

    @property
    def missed(self) -> set[str]:
        return self.relevant - set(self.retrieved[:10])


METRIC_FIELDS = (
    "hit_at_1",
    "hit_at_5",
    "recall_at_3",
    "recall_at_5",
    "recall_at_10",
    "precision_at_5",
    "mrr",
    "ndcg_at_5",
    "ndcg_at_10",
)


@dataclass(slots=True)
class RunSummary:
    mode: str
    scores: list[QueryScore] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.scores)

    def mean(self, metric: str) -> float:
        if not self.scores:
            return 0.0
        return sum(getattr(score, metric) for score in self.scores) / len(self.scores)

    def as_row(self) -> dict[str, float | str | int]:
        row: dict[str, float | str | int] = {"mode": self.mode, "queries": self.count}
        row.update({metric: round(self.mean(metric), 4) for metric in METRIC_FIELDS})
        return row

    def worst(self, n: int = 5) -> list[QueryScore]:
        """The queries to actually look at after a run."""
        return sorted(self.scores, key=lambda score: (score.mrr, score.recall_at_5))[:n]


def markdown_table(summaries: list[RunSummary]) -> str:
    """Render the comparison for pasting into the README."""
    if not summaries:
        return "(no results)"

    headers = ["mode", "queries", *METRIC_FIELDS]
    lines = [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
    ]
    for summary in summaries:
        row = summary.as_row()
        lines.append("| " + " | ".join(str(row[header]) for header in headers) + " |")
    return "\n".join(lines)

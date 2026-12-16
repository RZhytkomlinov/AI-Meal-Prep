"""
Retrieval evaluation.

Measures the thing Phase 1 claims to have improved, rather than asserting it.
Four modes over the same corpus and the same 40 questions:

* ``keyword``  - BM25 only. The baseline.
* ``vector``   - embeddings only. Should win on vocabulary gaps
                 (eggplant/aubergine) and lose on exact titles.
* ``hybrid``   - both, fused by the service. What the API uses.
* ``semantic`` - hybrid plus the L2 reranker. Needs the Basic tier or higher.

Usage::

    # one-off: create the index and load the corpus under a separate owner id
    python -m evals.run_retrieval_eval --ingest

    # measure
    python -m evals.run_retrieval_eval
    python -m evals.run_retrieval_eval --modes hybrid,semantic --out evals/results.md

The corpus is indexed under ``EVAL_OWNER_ID``, and every query filters on that
owner, so evaluation data and real uploads never mix.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from azure.core.credentials import AzureKeyCredential
from azure.search.documents.aio import SearchClient
from azure.search.documents.models import QueryType, VectorizedQuery

from config.logger import get_logger
from config.settings import Settings, get_settings
from evals.metrics import QueryScore, RunSummary, markdown_table
from rags.embeddings import Embedder, build_embedder
from rags.filters import RecipeFilters, build_filter
from rags.retriever import DEFAULT_SELECT, RecipeRetriever

logger = get_logger("evals")

EVAL_OWNER_ID = "eval-corpus"
CORPUS_DIR = Path(__file__).parent / "corpus"
QUESTIONS_PATH = Path(__file__).parent / "questions.json"
ALL_MODES = ("keyword", "vector", "hybrid", "semantic")
FETCH = 40


def _search_client(settings: Settings) -> SearchClient:
    if not settings.search.endpoint:
        raise SystemExit("SEARCH_ENDPOINT is not set")
    if settings.search.uses_key:
        credential: Any = AzureKeyCredential(settings.search.key)
    else:
        from azure.identity.aio import DefaultAzureCredential

        credential = DefaultAzureCredential()
    return SearchClient(
        endpoint=settings.search.endpoint,
        index_name=settings.search.index_name,
        credential=credential,
    )


def load_questions() -> tuple[list[dict], list[dict]]:
    data = json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
    return data["questions"], data.get("filter_cases", [])


# --- ingestion -------------------------------------------------------------


async def ingest_corpus(settings: Settings) -> int:
    """Index every corpus file, using its slug as the document id.

    Using the slug rather than a UUID is what lets a result be compared
    directly against the gold labels.
    """
    from azure.storage.blob.aio import BlobServiceClient

    from rags.extraction import build_metadata_extractor
    from rags.indexer import RecipeIndexer

    files = sorted(CORPUS_DIR.glob("*.md"))
    if not files:
        raise SystemExit(f"No corpus files in {CORPUS_DIR}. Run: python -m evals.build_corpus")

    if settings.blob.uses_connection_string:
        blob_service = BlobServiceClient.from_connection_string(settings.blob.connection_string)
    elif settings.blob.account_url:
        from azure.identity.aio import DefaultAzureCredential

        blob_service = BlobServiceClient(
            settings.blob.account_url, credential=DefaultAzureCredential()
        )
    else:
        raise SystemExit("Set BLOB_ACCOUNT_URL or BLOB_CONNECTION_STRING")

    container = blob_service.get_container_client(settings.blob.container)
    search = _search_client(settings)
    indexer = RecipeIndexer(
        search,
        container,
        settings,
        embedder=build_embedder(settings),
        extractor=build_metadata_extractor(settings),
    )

    indexed = 0
    try:
        for path in files:
            slug = path.stem
            content = path.read_bytes()
            blob_path = f"{EVAL_OWNER_ID}/{slug}.md"
            await indexer.upload_blob(blob_path, content, "text/markdown")
            result = await indexer.index_document(
                document_id=slug,
                user_id=EVAL_OWNER_ID,
                display_name="Evaluation corpus",
                filename=f"{slug}.md",
                source_blob=blob_path,
                visibility="private",
                content=content,
            )
            indexed += 1
            logger.info("%-28s %d chunk(s)", slug, result.chunk_count)
    finally:
        await search.close()
        await blob_service.close()

    print(f"Indexed {indexed} corpus documents as owner {EVAL_OWNER_ID!r}.")
    print("Search indexing is not instant; wait a few seconds before measuring.")
    return indexed


# --- querying --------------------------------------------------------------


async def _run_query(
    search: SearchClient,
    settings: Settings,
    query: str,
    mode: str,
    *,
    odata: str,
    embedder: Embedder,
) -> list[str]:
    """One query in one mode. Returns document ids, best first, deduplicated."""
    kwargs: dict[str, Any] = {
        "filter": odata,
        "select": DEFAULT_SELECT,
        "top": FETCH,
    }

    if mode in {"vector", "hybrid", "semantic"}:
        vector = await embedder.embed_query(query)
        kwargs["vector_queries"] = [
            VectorizedQuery(vector=vector, k_nearest_neighbors=FETCH, fields="content_vector")
        ]

    # Vector-only means no text leg at all, which is what isolates the
    # embedding's contribution from BM25's.
    kwargs["search_text"] = None if mode == "vector" else query

    if mode == "semantic":
        kwargs["query_type"] = QueryType.SEMANTIC
        kwargs["semantic_configuration_name"] = settings.search.semantic_config_name
    elif mode in {"keyword", "hybrid"}:
        kwargs["scoring_profile"] = settings.search.scoring_profile_name

    results = await search.search(**kwargs)

    ordered: list[str] = []
    seen: set[str] = set()
    async for document in results:
        document_id = str(document.get("document_id") or document.get("id"))
        if document_id not in seen:
            seen.add(document_id)
            ordered.append(document_id)
    return ordered


async def evaluate_mode(
    search: SearchClient,
    settings: Settings,
    questions: list[dict],
    mode: str,
    *,
    embedder: Embedder,
) -> RunSummary:
    odata = build_filter(RecipeFilters(owner_user_id=EVAL_OWNER_ID)) or ""
    summary = RunSummary(mode=mode)

    for question in questions:
        try:
            retrieved = await _run_query(
                search, settings, question["query"], mode, odata=odata, embedder=embedder
            )
        except Exception as exc:
            if mode == "semantic":
                raise SystemExit(
                    "Semantic mode failed. The semantic ranker needs the Basic "
                    f"tier or higher with the feature enabled. ({exc})"
                ) from exc
            raise
        summary.scores.append(
            QueryScore.score(
                question["id"], question["query"], retrieved, set(question["relevant"])
            )
        )

    return summary


async def evaluate_filters(
    search: SearchClient, settings: Settings, cases: list[dict], *, embedder: Embedder
) -> tuple[int, list[str]]:
    """Check the allergen filter does and does not exclude what it should.

    These are pass/fail, not scored: an allergen leak is not a relevance
    regression, it is a safety bug.
    """
    retriever = RecipeRetriever(search, settings, embedder=embedder)
    failures: list[str] = []

    for case in cases:
        outcome = await retriever.user_recipes(
            EVAL_OWNER_ID,
            case["query"],
            top_k=25,
            exclude_allergens=case.get("exclude_allergens", []),
        )
        returned = {hit.document_id for hit in outcome.hits}

        leaked = returned & set(case.get("must_not_return", []))
        if leaked:
            failures.append(
                f"{case['id']}: excluded {case['exclude_allergens']} but returned "
                f"{sorted(leaked)} - {case['probes']}"
            )

        missing = set(case.get("must_return", [])) - returned
        if missing:
            failures.append(f"{case['id']}: wrongly excluded {sorted(missing)} - {case['probes']}")

    return len(cases), failures


# --- entry point -----------------------------------------------------------


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()

    if args.ingest:
        await ingest_corpus(settings)
        if not args.measure:
            return 0

    questions, filter_cases = load_questions()
    modes = [mode.strip() for mode in args.modes.split(",") if mode.strip()]
    unknown = set(modes) - set(ALL_MODES)
    if unknown:
        raise SystemExit(f"Unknown mode(s): {', '.join(sorted(unknown))}")

    search = _search_client(settings)
    embedder = build_embedder(settings)
    summaries: list[RunSummary] = []
    report: list[str] = []

    try:
        for mode in modes:
            summary = await evaluate_mode(search, settings, questions, mode, embedder=embedder)
            summaries.append(summary)
            print(
                f"  {mode:9} MRR {summary.mean('mrr'):.3f}  recall@5 {summary.mean('recall_at_5'):.3f}"
            )

        total_cases, failures = await evaluate_filters(
            search, settings, filter_cases, embedder=embedder
        )
    finally:
        await search.close()

    report.append("# Retrieval evaluation\n")
    report.append(
        f"{len(questions)} questions over {len(list(CORPUS_DIR.glob('*.md')))} recipes.\n"
    )
    report.append(markdown_table(summaries))

    report.append("\n## Allergen filter cases\n")
    if failures:
        report.append(f"**{len(failures)} of {total_cases} failed:**\n")
        report.extend(f"- {failure}" for failure in failures)
    else:
        report.append(f"All {total_cases} passed.")

    best = max(summaries, key=lambda s: s.mean("mrr")) if summaries else None
    if best is not None:
        report.append(f"\n## Worst queries ({best.mode})\n")
        for score in best.worst(5):
            missed = ", ".join(sorted(score.missed)) or "-"
            report.append(
                f"- `{score.query_id}` {score.query!r}: MRR {score.mrr:.2f}, missed: {missed}"
            )

    text = "\n".join(report)
    print()
    print(text)

    if args.out:
        # Blocking write, deliberately: this is a one-shot CLI report, not
        # request-path IO, and a thread hop would only add noise.
        Path(args.out).write_text(text + "\n", encoding="utf-8")  # noqa: ASYNC240
        print(f"\nWritten to {args.out}")

    # Non-zero exit on an allergen leak, so this can gate CI.
    return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ingest", action="store_true", help="Index the corpus before measuring")
    parser.add_argument(
        "--measure",
        action="store_true",
        default=None,
        help="With --ingest, also measure (default: measure unless --ingest is the only flag)",
    )
    parser.add_argument(
        "--modes",
        default="keyword,vector,hybrid",
        help=f"Comma-separated, from: {', '.join(ALL_MODES)}",
    )
    parser.add_argument("--out", help="Write the markdown report to this path")
    args = parser.parse_args()
    if args.measure is None:
        args.measure = not args.ingest
    raise SystemExit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()

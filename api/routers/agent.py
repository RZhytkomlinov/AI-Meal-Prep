"""
Meal-planning agent endpoints.

``/agent/run`` and ``/agent/resume`` answer with one JSON document.
``/agent/stream`` runs the same graph over Server-Sent Events, so the UI can
show which node is working and stream tokens instead of waiting out a
multi-step run behind a spinner.

Three invariants this layer enforces, none of which it can delegate to the
graph:

* **Hard constraints come from the database.** Allergies are read from SQL
  inside the handler and written into the initial state. A client cannot talk
  the planner out of an allergy by omitting it from the request body.
* **A blocked run returns no plan.** When the guard fails closed the response
  carries a reason and no ``week_plan``, so a client that ignores the status
  field still cannot render an unsafe plan.
* **The retrieval scope is set here, once.** ``include_public_recipes`` decides
  whether the planner may read other users' public uploads, and it is written
  into the initial state rather than exposed as a tool argument. Public recipes
  are untrusted text that reaches the model as retrieved context, so widening
  the scope is the user's decision and the model cannot revisit it mid-run.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Command
from sse_starlette.sse import EventSourceResponse

from agent.persistence import recall
from agent.state import MealPlanState
from dependencies.auth_deps import get_current_user
from dependencies.db_deps import get_agent_store, get_graph
from dependencies.rate_limit_deps import (
    enforce_expensive_rate_limit,
    get_expensive_rate_limit_charge,
)
from dependencies.recipe_deps import get_recipe_retriever
from dependencies.safety_deps import get_content_safety, screen_user_text
from dependencies.service_deps import get_agent_context_repo
from models.user import User
from observability.logger import logger
from observability.request_metadata import UNSET, current_request_id
from observability.tracing import callback_handler, trace_metadata
from rags.retriever import RecipeRetriever
from safety import ContentSafety
from schemas.agent import PendingReview, ResumeRequest, RunRequest, RunResponse
from services.cosmos_service import AgentContextRepository

router = APIRouter(prefix="/agent", tags=["agent"])

# Node names worth telling a client about, in the order they normally occur.
PROGRESS_LABELS = {
    "classify_intent": "Understanding the request",
    "clarify": "Asking a question",
    "generate_plan": "Building the week",
    "swap_meal": "Swapping the meal",
    "evaluate_plan": "Checking against your allergies",
    "blocked": "Could not produce a safe plan",
    "extract_ingredients": "Working out what to buy",
    "build_grocery_list": "Pricing the shopping list",
    "review_grocery_list": "Waiting for your approval",
    "finalize": "Done",
}


def _thread_id(user: User, session_id: str) -> str:
    """Checkpoint key, namespaced by user.

    The user id is part of the key so one user cannot resume another's paused
    run by guessing a session id.
    """
    return f"{user.id}:{session_id}"


def _run_config(
    user: User, session_id: str, retriever: RecipeRetriever, safety: ContentSafety
) -> RunnableConfig:
    config: RunnableConfig = {
        "configurable": {
            "thread_id": _thread_id(user, session_id),
            "user_id": str(user.id),
            # Passed through config rather than state: state is checkpointed,
            # and a live search client is not serialisable. The same goes for
            # Content Safety, which the recipe-search tool uses to shield
            # retrieved text before it reaches the model's context.
            "retriever": retriever,
            "safety": safety,
        },
        # Each node is one model call at most; this bounds a runaway loop.
        "recursion_limit": 25,
    }

    # LLM tracing, when Langfuse is configured. This is the only place a run
    # config is built, so all three entry points - run, resume and stream -
    # are covered by adding it here. The handler is per-run rather than a
    # module-level singleton because `last_trace_id` on a shared handler is
    # not safe across concurrent requests.
    handler = callback_handler()
    if handler is not None:
        config["callbacks"] = [handler]
        # `sub` is the Entra subject: the identity that survives a database
        # rebuild, unlike the SQL row id, and the one an allergen incident
        # would be traced back through.
        request_id = current_request_id()
        config["metadata"] = trace_metadata(
            user_id=user.sub,
            session_id=_thread_id(user, session_id),
            # The join to Application Insights. UNSET is the "-" placeholder a
            # line gets outside a request, which is not worth storing.
            request_id="" if request_id == UNSET else request_id,
        )

    return config


def _log_trace(config: RunnableConfig) -> None:
    """Put Langfuse's trace id into this request's own log line.

    This is the join, and it only works in this direction. Langfuse v4's API
    returns no observation metadata, so the request id attached there is
    readable in the UI but not queryable - searching Langfuse for an id out of
    a log line is not something to build on. Carrying Langfuse's own trace id
    into a structured log is: the line already holds ``request_id``, so the two
    ids sit together and the jump is a lookup rather than a search.

    ``last_trace_id`` is only safe to read because the handler is built per run
    in ``_run_config``; on a shared handler it would race between requests.
    """
    callbacks = config.get("callbacks")
    # `_run_config` always sets a list; the key is typed to allow a
    # BaseCallbackManager too, which is not iterable.
    if not isinstance(callbacks, list):
        return
    for handler in callbacks:
        trace_id = getattr(handler, "last_trace_id", None)
        if trace_id:
            logger.info("Agent run traced", extra={"langfuse_trace_id": trace_id})


async def _initial_state(
    user: User, payload: RunRequest, context_repo: AgentContextRepository, store: BaseStore
) -> MealPlanState:
    context = await context_repo.load(str(user.id))

    memory: list[dict[str, Any]] = context.get("long_term_memory") or []
    memory = [*memory, *await recall(store, str(user.id))]

    return {
        "user_id": str(user.id),
        "request_text": payload.request_text,
        # From the database, never the request body.
        "allergies": user.allergy_labels,
        # From the request body, never the model. Fixed for the whole run.
        "include_public_recipes": payload.include_public_recipes,
        "preferences": [
            {"key": p.key, "value": p.value, "weight": p.weight} for p in user.preferences
        ],
        "pantry": context.get("pantry") or {"items": []},
        "long_term_memory": memory,
        "week_plan": (context.get("current_week_plan") or {}).get("plan") or {},
        "retries": 0,
        "clarifications": 0,
        "blocked": False,
    }


def _interrupt_payload(result: dict[str, Any]) -> dict[str, Any] | None:
    interrupts = result.get("__interrupt__")
    if not interrupts:
        return None
    value = interrupts[0].value
    return value if isinstance(value, dict) else {"type": "unknown", "value": value}


def _to_response(session_id: str, result: dict[str, Any]) -> RunResponse:
    pending = _interrupt_payload(result)
    attempts = int(result.get("retries", 0) or 0)

    if pending is not None:
        kind = pending.get("type")
        return RunResponse(
            status=("awaiting_clarification" if kind == "clarification" else "awaiting_review"),
            session_id=session_id,
            pending=PendingReview(
                type=str(kind or "unknown"),
                grocery_list=pending.get("grocery_list"),
                estimated_cost=pending.get("estimated_cost"),
                question=pending.get("question"),
            ),
            attempts=attempts,
        )

    if result.get("blocked"):
        # No plan in the payload, deliberately.
        return RunResponse(
            status="blocked",
            session_id=session_id,
            blocked_reason=str(result.get("blocked_reason") or "No safe plan could be produced."),
            attempts=attempts,
        )

    return RunResponse(
        status="complete",
        session_id=session_id,
        week_plan=result.get("week_plan") or None,
        grocery_list=result.get("grocery_list") or None,
        estimated_cost=result.get("estimated_cost"),
        citations=list(result.get("citations") or []),
        attempts=attempts,
    )


async def _persist(
    user: User, result: dict[str, Any], context_repo: AgentContextRepository
) -> None:
    """Save a completed run. A blocked run saves nothing."""
    if result.get("blocked"):
        return
    try:
        if plan := result.get("week_plan"):
            await context_repo.save_week_plan(str(user.id), plan)
        if grocery := result.get("grocery_list"):
            await context_repo.save_grocery_list(str(user.id), grocery)
    except Exception:
        logger.exception("Could not persist the run for user %s", user.id)


@router.post(
    "/run",
    response_model=RunResponse,
    # A run is the expensive half: several LLM calls, and a retry of the
    # generate node on every guard rejection. `/resume` deliberately does not
    # carry this - see the note on it below.
    dependencies=[Depends(enforce_expensive_rate_limit)],
    summary="Start a planning run",
)
async def run_agent(
    payload: RunRequest,
    user: User = Depends(get_current_user),
    context_repo: AgentContextRepository = Depends(get_agent_context_repo),
    retriever: RecipeRetriever = Depends(get_recipe_retriever),
    graph: CompiledStateGraph = Depends(get_graph),
    store: BaseStore = Depends(get_agent_store),
    safety: ContentSafety = Depends(get_content_safety),
) -> RunResponse:
    # Before `_initial_state`, which reads allergies and the store: a refused
    # request should cost no database work, and the 400 does not depend on it.
    await screen_user_text(safety, payload.request_text, what="a planning request")

    state = await _initial_state(user, payload, context_repo, store)
    config = _run_config(user, payload.session_id, retriever, safety)

    try:
        result = await graph.ainvoke(state, config=config)
    except Exception:
        logger.exception("Planning run failed for user %s", user.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="The planning run failed"
        ) from None
    finally:
        _log_trace(config)

    await _persist(user, result, context_repo)
    return _to_response(payload.session_id, result)


# No expensive-allowance dependency on the decorator, because this one route
# serves two halves of the run that cost nothing like each other, and the body
# says which. A grocery decision continues a run already paid for and
# regenerates nothing; a clarification answer re-enters the generate node and
# spends LLM tokens, the same as /run. Rationing both would refuse somebody the
# step that *finishes* work they have already spent tokens on, leaving a
# checkpointed plan they cannot collect; rationing neither would leave a
# generating path capped only by the general 120-a-minute allowance. So the
# handler charges itself below, once it knows which it has.
@router.post("/resume", response_model=RunResponse, summary="Resume a suspended run")
async def resume_agent(
    payload: ResumeRequest,
    user: User = Depends(get_current_user),
    context_repo: AgentContextRepository = Depends(get_agent_context_repo),
    retriever: RecipeRetriever = Depends(get_recipe_retriever),
    graph: CompiledStateGraph = Depends(get_graph),
    charge_expensive: Callable[[], None] = Depends(get_expensive_rate_limit_charge),
    safety: ContentSafety = Depends(get_content_safety),
) -> RunResponse:
    """Continue after a grocery review or a clarifying question."""
    try:
        resume_value = payload.resume_value()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    # Raises 429, with the same headers and message a route dependency would.
    # After resume_value(), so a request that names neither kind is a 422 and
    # costs nothing; before ainvoke, which is what actually spends.
    if payload.clarification is not None:
        charge_expensive()
        # A clarification answer is free text going straight into the prompt -
        # the same channel as the original request, and the obvious second
        # place to try an injection once the first is screened. A grocery
        # decision is not screened: it is an enum and a dict of quantities the
        # user edited, validated by `GroceryDecision`, and never free text.
        await screen_user_text(safety, payload.clarification.answer, what="a clarification")

    config = _run_config(user, payload.session_id, retriever, safety)

    try:
        result = await graph.ainvoke(Command(resume=resume_value), config=config)
    except Exception:
        logger.exception("Resume failed for user %s", user.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Could not resume the run"
        ) from None
    finally:
        _log_trace(config)

    await _persist(user, result, context_repo)
    return _to_response(payload.session_id, result)


@router.post(
    "/stream",
    # Same work as `/run`, plus a held-open connection while it spends.
    dependencies=[Depends(enforce_expensive_rate_limit)],
    summary="Start a planning run, streamed over SSE",
)
async def stream_agent(
    payload: RunRequest,
    user: User = Depends(get_current_user),
    context_repo: AgentContextRepository = Depends(get_agent_context_repo),
    retriever: RecipeRetriever = Depends(get_recipe_retriever),
    graph: CompiledStateGraph = Depends(get_graph),
    store: BaseStore = Depends(get_agent_store),
    safety: ContentSafety = Depends(get_content_safety),
) -> EventSourceResponse:
    """Server-Sent Events: node progress, then model tokens, then the result.

    A full week takes several model calls and can run past a client's patience.
    Streaming turns that into visible progress rather than a stalled request.
    """
    # Screened before the stream opens, so a refusal is an ordinary 400 with a
    # body rather than an SSE `error` event the client has to parse.
    await screen_user_text(safety, payload.request_text, what="a planning request")

    state = await _initial_state(user, payload, context_repo, store)
    config = _run_config(user, payload.session_id, retriever, safety)

    async def events() -> AsyncIterator[dict[str, str]]:
        final: dict[str, Any] = {}
        try:
            async for mode, chunk in graph.astream(
                state, config=config, stream_mode=["updates", "messages"]
            ):
                if mode == "updates" and isinstance(chunk, dict):
                    for node, update in chunk.items():
                        if isinstance(update, dict):
                            final.update(update)
                        yield {
                            "event": "progress",
                            "data": json.dumps(
                                {
                                    "node": node,
                                    "label": PROGRESS_LABELS.get(node, node),
                                }
                            ),
                        }
                elif mode == "messages":
                    # (message_chunk, metadata)
                    message = chunk[0] if isinstance(chunk, tuple) else chunk
                    text = getattr(message, "content", "")
                    if isinstance(text, str) and text:
                        yield {"event": "token", "data": json.dumps({"text": text})}
        except Exception:
            logger.exception("Streamed run failed for user %s", user.id)
            yield {
                "event": "error",
                "data": json.dumps({"detail": "The planning run failed"}),
            }
            return
        finally:
            _log_trace(config)

        snapshot = await graph.aget_state(config)
        result = dict(snapshot.values or final)
        if snapshot.interrupts:
            result["__interrupt__"] = list(snapshot.interrupts)

        await _persist(user, result, context_repo)
        yield {
            "event": "result",
            "data": _to_response(payload.session_id, result).model_dump_json(),
        }

    return EventSourceResponse(events())

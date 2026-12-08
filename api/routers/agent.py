"""
Meal-planning agent endpoints.

Fixes over the first version, which could not import at all: it pulled
``get_current_user`` from ``dependencies.auth`` and ``get_cosmos_db`` from
``dependencies.db`` (neither module exists), then treated the ORM user as a
dict (``user["allergies"]``). It also handed a Pydantic model straight to
``Command(resume=...)`` while the node calls ``.get()`` on it.

The graph's own logic still has open issues (see the FIXMEs in
``agent/nodes``); this layer is correct and the behaviour behind it is the
next phase's work.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from langgraph.types import Command

from agent.graph import graph
from config.logger import logger
from dependencies.auth_deps import get_current_user
from dependencies.service_deps import get_agent_context_repo
from models.user import User
from schemas.agent import ResumeRequest, RunRequest
from services.cosmos_service import AgentContextRepository

router = APIRouter(prefix="/agent", tags=["agent"])


def _thread_id(user: User, session_id: str) -> str:
    """Checkpoint key. The user id is included so one user can never resume
    another user's paused run by guessing a session id."""
    return f"{user.id}:{session_id}"


def _interrupt_payload(result: dict) -> dict | None:
    """A paused graph reports itself through ``__interrupt__``."""
    interrupts = result.get("__interrupt__")
    if not interrupts:
        return None
    return interrupts[0].value


@router.post("/run", summary="Start a planning run")
async def run_agent(
    payload: RunRequest,
    user: User = Depends(get_current_user),
    context_repo: AgentContextRepository = Depends(get_agent_context_repo),
) -> dict:
    context = await context_repo.load(str(user.id))

    initial_state = {
        "user_id": str(user.id),
        "request_text": payload.request_text,
        # Hard constraints come from the database, never from the request body:
        # a client must not be able to talk the planner out of an allergy.
        "allergies": user.allergy_labels,
        "preferences": [
            {"key": p.key, "value": p.value, "weight": p.weight} for p in user.preferences
        ],
        "pantry": context["pantry"],
        "long_term_memory": context["long_term_memory"],
        "retries": 0,
    }

    config = {"configurable": {"thread_id": _thread_id(user, payload.session_id)}}
    result = await graph.ainvoke(initial_state, config=config)

    pending = _interrupt_payload(result)
    if pending is not None:
        return {"status": "awaiting_review", "payload": pending}

    logger.info("Planning run complete for user %s", user.id)
    return {"status": "complete", "result": result}


@router.post("/resume", summary="Resume a run awaiting review")
async def resume_agent(
    payload: ResumeRequest,
    user: User = Depends(get_current_user),
) -> dict:
    """Called once the user approves or edits the grocery list.

    ``model_dump()`` matters: the review node reads the decision with
    ``.get()``, so passing the Pydantic model through would raise.
    """
    config = {"configurable": {"thread_id": _thread_id(user, payload.session_id)}}
    result = await graph.ainvoke(Command(resume=payload.decision.model_dump()), config=config)

    pending = _interrupt_payload(result)
    if pending is not None:
        return {"status": "awaiting_review", "payload": pending}
    return {"status": "complete", "result": result}

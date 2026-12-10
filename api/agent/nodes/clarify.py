"""
The clarification step.

``route_by_intent`` used to send an ambiguous request straight to ``END``,
which returned an empty result and no question - the user saw nothing happen.
This node asks, suspends, and resumes with the answer folded into the request.

``MAX_CLARIFICATIONS`` stops two parties asking each other questions
indefinitely: after the limit the request is answered as best it can be rather
than asked about again.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.types import interrupt
from pydantic import BaseModel, Field

from agent.llm import lazy_chat_model
from agent.state import MealPlanState
from config.logger import logger
from config.settings import Settings

MAX_CLARIFICATIONS = 2


class ClarifyingQuestion(BaseModel):
    question: str = Field(
        description=(
            "One short question that would let you act on the request. Ask "
            "about the single most important missing piece, not several."
        )
    )


_PROMPT = """The user's meal-planning request is ambiguous. Ask one short \
question that would let you act on it.

Their request: {request_text}

What you already know about them:
  Allergies: {allergies}
  Preferences: {preferences}

Do not ask about anything listed above - you already have it."""


def make_clarify_node(settings: Settings, llm: Callable[[], Any] | None = None):
    """The clarify node, bound to ``settings``. ``llm`` is a test seam."""
    question_llm = llm or lazy_chat_model(
        settings,
        temperature=settings.llm.router_temperature,
        structured_output=ClarifyingQuestion,
    )

    async def clarify_node(state: MealPlanState) -> dict:
        """Ask the user one question, then resume with their answer.

        The interrupt hands control back to the API, which returns the question
        to the client; ``Command(resume=...)`` brings the answer back here.
        """
        asked = state.get("clarifications", 0)

        try:
            result: ClarifyingQuestion = await question_llm().ainvoke(
                _PROMPT.format(
                    request_text=state.get("request_text", ""),
                    allergies=", ".join(state.get("allergies", [])) or "none",
                    preferences=state.get("preferences", []),
                )
            )
            question = result.question
        except Exception:
            logger.exception("Could not generate a clarifying question")
            question = (
                "Could you say a bit more about what you are after - how many days, "
                "and any cuisines or ingredients you want included?"
            )

        answer = interrupt({"type": "clarification", "question": question})

        # The answer arrives as whatever the API resumed with.
        if isinstance(answer, dict):
            text = str(answer.get("answer") or answer.get("text") or "").strip()
        else:
            text = str(answer or "").strip()

        if not text:
            return {
                "clarifying_question": question,
                "clarifications": asked + 1,
                "blocked": True,
                "blocked_reason": "No answer was given to the clarifying question.",
            }

        logger.info("Clarification received, re-classifying the request")
        return {
            "clarifying_question": question,
            "clarifications": asked + 1,
            # Appended rather than replacing, so the original request is not lost.
            "request_text": f"{state.get('request_text', '')}\n\nClarification: {text}",
        }

    return clarify_node

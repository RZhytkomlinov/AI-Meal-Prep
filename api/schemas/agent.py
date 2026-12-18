"""Agent request and response schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RunRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)
    request_text: str = Field(min_length=1, max_length=2000)
    # Opt out of streaming for a simple client that wants one JSON response.
    stream: bool = False
    # Widen recipe search to other users' public uploads. The user's call, not
    # the model's: public recipes are untrusted text that reaches the model as
    # retrieved context, so the scope is set here and fixed for the run.
    include_public_recipes: bool = False


class GroceryDecision(BaseModel):
    """What the user did with the proposed grocery list."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["approve", "edit"]
    # Required when action is "edit". Trusted and saved as-is; the previous
    # version rebuilt the list from the plan and discarded these edits.
    edited_list: dict[str, Any] | None = None


class ClarificationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1, max_length=2000)


class ResumeRequest(BaseModel):
    """Resume a suspended run.

    Exactly one of ``decision`` or ``clarification`` must be present: a run is
    suspended either on the grocery review or on a clarifying question, and
    resuming with the wrong kind of answer would be silently ignored.
    """

    session_id: str = Field(min_length=1, max_length=128)
    decision: GroceryDecision | None = None
    clarification: ClarificationAnswer | None = None

    def resume_value(self) -> dict[str, Any]:
        if self.decision is not None:
            return self.decision.model_dump()
        if self.clarification is not None:
            return self.clarification.model_dump()
        raise ValueError("Provide either 'decision' or 'clarification'")


class PendingReview(BaseModel):
    type: str
    grocery_list: dict[str, Any] | None = None
    estimated_cost: float | None = None
    question: str | None = None


class RunResponse(BaseModel):
    status: Literal["complete", "awaiting_review", "awaiting_clarification", "blocked"]
    session_id: str
    week_plan: dict[str, Any] | None = None
    grocery_list: dict[str, Any] | None = None
    estimated_cost: float | None = None
    # Document ids of the user's own recipes the plan drew on.
    citations: list[str] = Field(default_factory=list)
    pending: PendingReview | None = None
    # Set only when status is "blocked": why no safe plan could be produced.
    blocked_reason: str | None = None
    attempts: int = 0

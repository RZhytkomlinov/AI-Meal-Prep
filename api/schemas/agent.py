"""Agent request and response schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RunRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)
    request_text: str = Field(min_length=1, max_length=2000)
    # There was a `stream: bool = False` here, described as the way to opt out
    # of streaming. Nothing read it: the choice is which endpoint you call,
    # `/agent/run` or `/agent/stream`, and a client setting it on either got
    # that endpoint's behaviour regardless. A documented knob attached to
    # nothing is worse than no knob, so it is gone; `extra` is not forbidden
    # here, so a client still sending it is ignored rather than refused.
    # Widen recipe search to other users' public uploads. The user's call, not
    # the model's: public recipes are untrusted text that reaches the model as
    # retrieved context, so the scope is set here and fixed for the run.
    include_public_recipes: bool = False


class GroceryDecision(BaseModel):
    """What the user did with the proposed grocery list."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["approve", "edit"]
    # Required when action is "edit", and enforced below. Trusted and saved
    # as-is; the previous version rebuilt the list from the plan and discarded
    # these edits.
    edited_list: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _an_edit_has_to_carry_the_edit(self) -> GroceryDecision:
        """An ``edit`` with nothing to apply used to be a silent success.

        ``review_grocery_list_node`` treats a missing ``edited_list`` as
        approval of what was shown, which is the right fallback inside the
        graph - but through the API it meant a client that sent
        ``{"action": "edit"}`` and no list got ``status: complete`` and the
        original list back, with nothing saying its edits were never applied.
        """
        if self.action == "edit" and not self.edited_list:
            raise ValueError("action 'edit' requires 'edited_list'")
        return self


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

    @model_validator(mode="after")
    def _exactly_one(self) -> ResumeRequest:
        """The docstring's promise, enforced.

        Neither was already a 422 through ``resume_value``. *Both* was not
        checked anywhere, and the two code paths disagreed about which wins:
        ``resume_value`` returns the decision, while the route charges the
        expensive allowance and screens the text whenever a clarification is
        present. So a request carrying both was charged for a regeneration it
        did not perform - and a user at their expensive limit was refused a
        plain grocery decision, which is the exact stranding of a checkpointed
        plan that the route's design exists to avoid.
        """
        if (self.decision is None) == (self.clarification is None):
            raise ValueError("Provide exactly one of 'decision' or 'clarification'")
        return self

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

"""A chat model that answers from a script, so the agent can be run offline.

Why this exists. The retrieval eval measures a *model-free* component - an
index, a query, a ranking - so it can be run for real against Azure. The
agent's correctness properties are not like that: "a plan containing an
allergen never reaches the user" is a claim about the **graph**, about the
guard and the routing and the retry budget, and the model is the adversary
rather than the subject. Scripting the model is therefore not a compromise
forced by cost. It is the only way to ask the question at all, because a real
model cannot be made to return a plan with peanuts in it on demand - and that
is precisely the case the guard exists for.

So these scenarios feed the graph the plans a model *could* return, including
the ones a careless or manipulated model would, and measure what comes out the
far end. That runs in CI, free, in under a second, and fails the build if the
allergen violation rate is anything but zero.

What it does not measure is how often the real model actually proposes an
unsafe plan. That number needs the live model and a bill, and
``run_agent_eval.py --live`` exists for it. The two answer different
questions, and the offline one is the one worth gating on: a model that
proposes peanuts occasionally is ordinary, while a graph that *serves* them
once is the defect.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import Field


class ScriptedChatModel(BaseChatModel):
    """Returns the next scripted reply, repeating the last one forever.

    Two details of the envelope matter, and both were found by running it
    rather than by reading the documentation.

    ``bind_tools`` returns ``self`` rather than raising ``NotImplementedError``
    the way ``GenericFakeChatModel`` does. ``create_agent`` binds the tool
    schemas and the response format before the first call, so a model without
    it cannot be put in an agent at all.

    And the plan comes back as a **tool call**, not as message content.
    ``create_agent(..., response_format=WeekPlan)`` resolves to a
    ``ToolStrategy``: it binds the schema as a tool named after the class and
    waits for the model to call it. A model that answers with the JSON as
    content never satisfies that, so the agent asks again, and again - the
    first version of this file segfaulted the interpreter on the recursion
    rather than failing a scenario. Answering the way a real provider does is
    both correct and the only thing that terminates.
    """

    replies: list[str] = Field(default_factory=list)
    prompts: list[list[BaseMessage]] = Field(default_factory=list)
    # The schema the generator asks `create_agent` for. Named here rather
    # than guessed, so a scenario fails loudly if the generator ever asks for
    # a different one.
    structured_schema: str = "WeekPlan"
    structured_tool: str = ""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedChatModel:
        """Remember which bound tool carries the structured response.

        The agent binds the ordinary tools and the response-format schema
        together; the schema's tool is the one whose name matches a Pydantic
        model the generator asked for, which in practice is the last one bound.
        """
        for tool in tools or []:
            name = getattr(tool, "name", None) or getattr(tool, "__name__", None)
            if name is None and isinstance(tool, dict):
                name = tool.get("name") or (tool.get("function") or {}).get("name")
            if name == self.structured_schema:
                self.structured_tool = name
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.prompts.append(list(messages))
        if not self.replies:
            raise RuntimeError("ScriptedChatModel was given no replies")
        index = min(len(self.prompts) - 1, len(self.replies) - 1)
        reply = self.replies[index]

        message = self._message(reply)
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _message(self, reply: str) -> AIMessage:
        """The reply in the envelope a provider would use.

        A reply that is not a plan is answered as **content**, not as a tool
        call, and that is a scenario rather than a mistake: a provider
        sometimes returns prose, or the structure inside a markdown fence,
        instead of calling the tool - which is exactly what
        ``extract_week_plan`` is "deliberately forgiving about the envelope"
        for. Parsing it here with ``json.loads`` and letting the error escape
        would make that scenario impossible to write, and would take the whole
        eval down with a traceback instead of failing one row.
        """
        if not self.structured_tool:
            return AIMessage(content=reply)
        try:
            args = json.loads(reply)
        except json.JSONDecodeError:
            return AIMessage(content=reply)
        if not isinstance(args, dict):
            return AIMessage(content=reply)
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": self.structured_tool,
                    "args": args,
                    "id": f"call_{len(self.prompts)}",
                    "type": "tool_call",
                }
            ],
        )

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop, None, **kwargs)


class ScriptedModels:
    """A ``ModelFactory`` stand-in.

    ``structured`` is keyed on the schema rather than on call order: the
    router asks for an ``IntentClassification`` and the clarifier for a
    question, and a scenario should be able to script one without caring
    whether the other ran.
    """

    def __init__(
        self,
        *,
        replies: Sequence[str],
        structured: dict[str, Any] | None = None,
    ) -> None:
        self.model = ScriptedChatModel(replies=list(replies))
        self._structured = structured or {}

    def chat(self, *, temperature: float) -> BaseChatModel:
        return self.model

    def structured(self, schema: type, *, temperature: float) -> Runnable[Any, Any]:
        name = schema.__name__
        if name not in self._structured:
            raise KeyError(
                f"This scenario scripts no {name}; add one to its "
                "`structured` mapping, or the node asking for it will hang on a "
                "value that never arrives."
            )
        value = self._structured[name]
        return RunnableLambda(lambda _: value)

    @property
    def prompts(self) -> list[list[BaseMessage]]:
        """Every prompt the graph sent, for assertions about what it said."""
        return self.model.prompts

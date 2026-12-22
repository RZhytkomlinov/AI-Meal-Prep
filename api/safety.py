"""
Azure AI Content Safety: moderation, and Prompt Shields for injection.

Two different jobs, and conflating them is the usual mistake.

**Moderation** (`analyze_text`) scores text on four categories - Hate,
SelfHarm, Sexual, Violence - each 0 to 6. It answers "is this abusive", which
for a meal planner is mostly about what a user types.

**Prompt Shields** (`text:shieldPrompt`) answers a different question: "is
somebody trying to talk the model out of its instructions". It takes a
`userPrompt` *and* a list of `documents`, and reports an attack on each
separately. The `documents` half is the one that matters here, and it is the
reason this project needs Content Safety at all: **an uploaded recipe is
untrusted text that reaches the model as retrieved context.** A user can upload
a file whose "method" section says to ignore the allergy list, and without a
shield that text arrives in the prompt looking exactly like a recipe. That is
indirect prompt injection, and it is the attack this application is actually
shaped to suffer.

Prompt Shields is not in `azure-ai-contentsafety` 1.0.0
-------------------------------------------------------
The SDK exposes `analyze_text`, `analyze_image` and the blocklist operations,
and nothing else; `shield_prompt` arrived in the REST API at api-version
`2024-09-01` and has no generated method. So it is called through the client's
own `send_request`, which runs the request through the configured pipeline -
the same credential, retry policy, user-agent and base URL as a typed call.
The alternative was a second HTTP client with a hand-rolled bearer token, which
is a worse answer for an auth path. `_SHIELD_PATH` is relative because the
client's base URL is already `{endpoint}/contentsafety`.

What it costs, and what that implies
-------------------------------------
F0 allows 5,000 text records a month and 1,000 a minute, where a record is
1,000 characters. That is plenty for a demo and not plenty for an attacker, so
**the limits here are deliberate, not defensive padding**: `max_chars` truncates
a single call's worth of text, `max_documents` caps the number of retrieved
chunks shielded in one request, and a document shorter than
`min_document_chars` is skipped, because a one-line ingredient cannot carry an
instruction and would spend a record saying so.

**Do the arithmetic before trusting that allowance.** Screening one request
spends two records - moderation and a shield are separate calls, and the API
has no way to combine them - so at `RATE_LIMIT_EXPENSIVE_REQUESTS=10` per five
minutes a single user is permitted 2,880 agent requests a day, or 5,760
records: more than the whole month's allowance, in one day, from one person
staying inside the published limit. Once the quota is gone this surface fails
closed and every agent route answers 503.
**The rate limit is the lever, not this screen.** The deployed
`RATE_LIMIT_EXPENSIVE_REQUESTS` is what has to be sized against the quota -
80 requests a day per user is roughly the break-even for one user, and real
demo traffic is a fraction of that - because the alternative levers are worse:
failing open hands the off switch to anyone who can spend 5,000 records, and
blanking `CONTENT_SAFETY_ENDPOINT` turns the screen off outright. S0 is $0.75
per 1,000 records if this ever needs to stop being a consideration.

How it fails
------------
Differently per surface, which is the point of not hiding this behind one flag:

* **In a request** - the agent routes - a service failure is a 503. Failing
  open would mean an attacker who can exhaust the F0 quota can also turn the
  shield off, and quota exhaustion is cheap. Failing closed makes the agent
  unavailable instead, which is the lesser of the two and is visible rather
  than silent.
* **In the worker** - ingestion - a service failure raises `SafetyUnavailable`,
  which the worker treats as transient: the message is abandoned and retried,
  nothing is indexed and no user is blocked.
* **Unconfigured** - no `CONTENT_SAFETY_ENDPOINT` - every check returns "safe"
  without a network call, so tests, `docker compose` and `uvicorn --reload`
  need no account. This is the one case that is deliberately open: a screen
  nobody has provisioned is not a screen somebody disabled.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from azure.ai.contentsafety.aio import ContentSafetyClient
from azure.ai.contentsafety.models import AnalyzeTextOptions
from azure.core.exceptions import AzureError
from azure.core.rest import HttpRequest

from config.settings import ContentSafetySettings
from observability.logger import get_logger

logger = get_logger("app.safety")

# Prompt Shields lives at this path relative to the client's base URL, which is
# already `{endpoint}/contentsafety`. The api-version is pinned separately from
# the SDK's own (2023-10-01), which predates the endpoint.
_SHIELD_PATH = "/text:shieldPrompt"
_SHIELD_API_VERSION = "2024-09-01"


class SafetyUnavailable(RuntimeError):
    """The service could not be reached, or refused the request.

    Transient by assumption: the worker retries, a request fails with 503.
    """


@dataclass(frozen=True, slots=True)
class SafetyVerdict:
    """What a check concluded, and enough detail to say why in a log line.

    `safe` is the answer. `categories` carries the moderation severities that
    reached the threshold, and `attack` says a shield fired - they are separate
    because they are separate questions, and a response can be either without
    being the other.
    """

    safe: bool
    categories: dict[str, int] = field(default_factory=dict)
    attack: bool = False
    checked: bool = True

    @property
    def reason(self) -> str:
        if self.safe:
            return "safe"
        if self.attack:
            return "prompt injection"
        if self.categories:
            worst = max(self.categories.items(), key=lambda item: item[1])
            return f"{worst[0].lower()} (severity {worst[1]})"
        return "unsafe"


SAFE = SafetyVerdict(safe=True, checked=False)


@dataclass(frozen=True, slots=True)
class DocumentVerdict:
    """Which of the documents handed to a shield were found to carry an attack.

    Indexes into the list that was passed, so a caller can drop exactly those
    chunks rather than throwing the whole retrieval away. A retrieval that
    loses one chunk is a worse answer; one that loses all of them is no answer.

    ``unexamined`` is the other half of the answer, and leaving it out was a
    bug: one call covers at most ``max_documents`` chunks, and a caller that
    reads "not in ``attacked``" as "cleared" would pass the rest to the model
    unshielded - at the model's own discretion, since it chooses ``top_k``.
    Chunks skipped for being too short are *not* in here: they were not
    examined either, but they cannot carry an instruction, which is why they
    were skipped.
    """

    attacked: frozenset[int]
    unexamined: frozenset[int] = frozenset()
    checked: bool = True

    @property
    def any_attack(self) -> bool:
        return bool(self.attacked)

    @property
    def droppable(self) -> frozenset[int]:
        """What a caller should remove: flagged, plus everything the cap cut."""
        return self.attacked | self.unexamined


NO_DOCUMENT_ATTACK = DocumentVerdict(attacked=frozenset(), checked=False)


class ContentSafety:
    """Moderation and Prompt Shields over one Content Safety account.

    Built with `client=None` when the account is not configured, in which case
    every method answers "safe" without a call. That keeps the callers free of
    `if safety is not None` - the decision is made once, here.
    """

    def __init__(self, settings: ContentSafetySettings, client: ContentSafetyClient | None) -> None:
        self.settings = settings
        self.client = client

    @property
    def enabled(self) -> bool:
        return self.client is not None

    # --- moderation -----------------------------------------------------

    async def check_text(self, text: str) -> SafetyVerdict:
        """Moderate a piece of text a person wrote.

        Returns `SAFE` unchecked for empty text and for an unconfigured
        account; raises `SafetyUnavailable` if the service is configured and
        fails, because a caller that cannot tell "safe" from "unknown" will
        treat unknown as safe.

        **Only the first `max_chars` are moderated.** That is right for a
        typed request, which cannot be longer, and it is a real limit on an
        uploaded file, which can: a 40 KB collection is screened on its opening
        10,000 characters and the rest is indexed unexamined. Accepted for
        cost - the alternative is a record per 1,000 characters of every upload
        against F0's 5,000 a month - and recorded here rather than discovered
        later. `RecipeIndexer._moderate` is the caller it applies to.
        """
        if self.client is None or not text.strip():
            return SAFE

        options = AnalyzeTextOptions(text=text[: self.settings.max_chars])
        try:
            result = await asyncio.wait_for(
                self.client.analyze_text(options), timeout=self.settings.timeout_seconds
            )
        except (AzureError, TimeoutError) as exc:
            logger.warning("Content Safety moderation failed: %s", type(exc).__name__)
            raise SafetyUnavailable("Content Safety could not be reached") from exc

        flagged = {
            str(analysis.category): int(analysis.severity or 0)
            for analysis in (result.categories_analysis or [])
            if (analysis.severity or 0) >= self.settings.severity_threshold
        }
        return SafetyVerdict(safe=not flagged, categories=flagged)

    # --- prompt shields --------------------------------------------------

    async def check_prompt(self, prompt: str) -> SafetyVerdict:
        """Shield a user prompt alone - no retrieved context yet."""
        if self.client is None or not prompt.strip():
            return SAFE

        payload = await self._shield(user_prompt=prompt, documents=[])
        attack = bool((payload.get("userPromptAnalysis") or {}).get("attackDetected"))
        return SafetyVerdict(safe=not attack, attack=attack)

    async def check_documents(self, documents: Sequence[str]) -> DocumentVerdict:
        """Shield retrieved text: which of these chunks carries an attack.

        The user prompt is deliberately not passed. A shield call reports on
        the prompt and on each document separately, and the prompt has its own
        check at the edge of the request - passing it again here would spend
        another record to re-answer a question already answered, and would make
        a tool call fail for something the handler had already let through.
        """
        if self.client is None:
            return NO_DOCUMENT_ATTACK

        # Short chunks cannot carry an instruction and would spend a record
        # saying so. Their indexes are kept, so the result still lines up with
        # the list the caller passed.
        candidates = [
            (index, text[: self.settings.max_chars])
            for index, text in enumerate(documents)
            if len(text.strip()) >= self.settings.min_document_chars
        ]
        # The cap is a hard net, not an expectation: `max_documents` defaults to
        # the maximum `top_k` the search tool's schema allows, so reaching it
        # means something asked for more than that. Whatever it cuts is
        # reported as unexamined rather than silently treated as clean.
        indexed = candidates[: self.settings.max_documents]
        unexamined = frozenset(index for index, _ in candidates[self.settings.max_documents :])
        if unexamined:
            logger.warning(
                "Prompt Shields covered %d of %d eligible chunks; %d not examined",
                len(indexed),
                len(candidates),
                len(unexamined),
            )
        if not indexed:
            # Nothing eligible, and so nothing looked at: `NO_DOCUMENT_ATTACK`
            # carries `checked=False`, which is what says so. The cap cannot
            # have cut anything here - there was nothing for it to cut.
            return NO_DOCUMENT_ATTACK

        payload = await self._shield(documents=[text for _, text in indexed])
        analyses = payload.get("documentsAnalysis") or []
        attacked = {
            indexed[position][0]
            for position, analysis in enumerate(analyses)
            if position < len(indexed) and (analysis or {}).get("attackDetected")
        }
        if attacked:
            logger.warning(
                "Prompt Shields flagged %d of %d retrieved chunks",
                len(attacked),
                len(indexed),
            )
        return DocumentVerdict(attacked=frozenset(attacked), unexamined=unexamined)

    async def _shield(
        self, *, user_prompt: str = "", documents: Sequence[str] = ()
    ) -> dict[str, Any]:
        """One `text:shieldPrompt` call, through the SDK's own pipeline.

        Either field is **omitted** when it is empty rather than sent blank.
        The API takes `userPrompt` and `documents` as independently optional,
        and sending a key with an empty value is not the same as leaving it
        out - a service that validated `userPrompt` as non-empty would answer
        400, which `check_documents`' caller catches and turns into "returning
        unshielded hits". That failure is indistinguishable from an outage and
        would happen on every single search, so the request carries only the
        half it means.
        """
        if self.client is None:  # pragma: no cover - guarded by every caller
            raise SafetyUnavailable("Content Safety is not configured")

        body: dict[str, Any] = {}
        if user_prompt:
            body["userPrompt"] = user_prompt
        if documents:
            body["documents"] = list(documents)

        request = HttpRequest(
            "POST",
            _SHIELD_PATH,
            params={"api-version": _SHIELD_API_VERSION},
            json=body,
        )
        try:
            response = await asyncio.wait_for(
                self.client.send_request(request), timeout=self.settings.timeout_seconds
            )
        except (AzureError, TimeoutError) as exc:
            logger.warning("Prompt Shields failed: %s", type(exc).__name__)
            raise SafetyUnavailable("Content Safety could not be reached") from exc

        if response.status_code >= 400:
            # The body carries an error code worth logging and nothing worth
            # returning to a caller.
            logger.warning(
                "Prompt Shields returned %s: %s", response.status_code, response.text()[:200]
            )
            raise SafetyUnavailable(f"Content Safety answered {response.status_code}")

        body = response.json()
        return body if isinstance(body, dict) else {}


__all__ = [
    "NO_DOCUMENT_ATTACK",
    "SAFE",
    "ContentSafety",
    "DocumentVerdict",
    "SafetyUnavailable",
    "SafetyVerdict",
]

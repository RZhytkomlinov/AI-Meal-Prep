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
    """

    attacked: frozenset[int]
    checked: bool = True

    @property
    def any_attack(self) -> bool:
        return bool(self.attacked)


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
        indexed = [
            (index, text[: self.settings.max_chars])
            for index, text in enumerate(documents)
            if len(text.strip()) >= self.settings.min_document_chars
        ][: self.settings.max_documents]
        if not indexed:
            return NO_DOCUMENT_ATTACK

        payload = await self._shield(user_prompt="", documents=[text for _, text in indexed])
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
        return DocumentVerdict(attacked=frozenset(attacked))

    async def _shield(self, *, user_prompt: str, documents: Sequence[str]) -> dict[str, Any]:
        """One `text:shieldPrompt` call, through the SDK's own pipeline."""
        if self.client is None:  # pragma: no cover - guarded by every caller
            raise SafetyUnavailable("Content Safety is not configured")

        request = HttpRequest(
            "POST",
            _SHIELD_PATH,
            params={"api-version": _SHIELD_API_VERSION},
            json={"userPrompt": user_prompt, "documents": list(documents)},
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

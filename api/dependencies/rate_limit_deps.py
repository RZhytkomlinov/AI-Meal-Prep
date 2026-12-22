"""
The rate-limit dependencies, and the 429 they raise.

These declare ``get_token_claims`` rather than ``get_current_user``: the limit
needs a *validated* identity, which the claims already are, and not a database
row. Depending on the user instead would open a session and provision a row
for every request that is about to be refused, which is the opposite of what a
limit is for - and is the same mistake `get_token_claims` was split out to fix
for unauthenticated requests.

``main.py`` attaches the default allowance to every authenticated router, so
"which routes are limited" is one list in one place. The expensive allowance is
attached per route, where the cost is: ``/agent/run`` and ``/agent/stream`` in
``routers/agent.py``, and upload and retry in ``routers/rag.py``. Per route and
not per router, because ``/agent/resume`` belongs to the agent router and its
cost depends on which kind of resume it is - see
``get_expensive_rate_limit_charge`` below, which is how that route charges
itself. ``test_which_routes_are_expensive_is_pinned`` holds the whole set in
place, because a costly route added later with no dependency is silently
uncapped and nothing else would notice.

The two search routes are a deliberate exception: they do embed the query, so
they do spend, but a ``text-embedding-3-small`` call is three orders of
magnitude cheaper than a planning run and search is the one thing a demo does
repeatedly. They take the general allowance only.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, HTTPException, status

from config.settings import Settings
from dependencies.auth_deps import get_token_claims
from dependencies.db_deps import get_app_settings, get_external
from external_services import ExternalServices
from observability.logger import get_logger
from rate_limiting import RateLimitDecision, RateLimiter, RateLimitPolicy, principal_key

logger = get_logger("app.ratelimit")


def get_rate_limiter(external: ExternalServices = Depends(get_external)) -> RateLimiter:
    """The one limiter for this process, built in ``ExternalServices``.

    Per-process rather than per-request for the obvious reason: a counter
    rebuilt on every request counts to one.
    """
    return external.rate_limiter


def _enforce(
    *,
    policy: RateLimitPolicy,
    claims: dict[str, Any],
    limiter: RateLimiter,
    settings: Settings,
) -> None:
    if not settings.rate_limit.enabled:
        return

    decision = limiter.check(principal_key(claims), policy)
    if decision.allowed:
        return

    logger.warning(
        "Rate limit %s exceeded; %d requests per %.0fs",
        policy.name,
        policy.requests,
        policy.window_seconds,
        # The key itself is not logged. `request_id` and `user_id` are already
        # on every line through RequestMetadataFilter, and an Entra object id
        # in a log store is a durable identifier for a person.
        extra={"rate_limit_policy": policy.name},
    )
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=(
            f"Rate limit reached: {policy.requests} requests per "
            f"{policy.window_seconds:.0f} seconds. Try again in "
            f"{decision.retry_after_seconds} seconds."
        ),
        headers=_headers(decision),
    )


def _headers(decision: RateLimitDecision) -> dict[str, str]:
    """``Retry-After`` is the one a client actually acts on; the rest are the
    conventional informational trio, which costs nothing to send and saves a
    caller from discovering the limit by hitting it."""
    return {
        "Retry-After": str(decision.retry_after_seconds),
        "X-RateLimit-Limit": str(decision.policy.requests),
        "X-RateLimit-Remaining": str(decision.remaining),
        "X-RateLimit-Policy": decision.policy.name,
    }


def enforce_default_rate_limit(
    claims: dict[str, Any] = Depends(get_token_claims),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
) -> None:
    """The ordinary allowance: reading your uploads, searching, your profile."""
    _enforce(
        policy=RateLimitPolicy(
            name="default",
            requests=settings.rate_limit.default_requests,
            window_seconds=settings.rate_limit.default_window_seconds,
        ),
        claims=claims,
        limiter=limiter,
        settings=settings,
    )


def _expensive_policy(settings: Settings) -> RateLimitPolicy:
    return RateLimitPolicy(
        name="expensive",
        requests=settings.rate_limit.expensive_requests,
        window_seconds=settings.rate_limit.expensive_window_seconds,
    )


def enforce_expensive_rate_limit(
    claims: dict[str, Any] = Depends(get_token_claims),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
) -> None:
    """The small allowance, for the routes that spend money per call.

    Checked *in addition* to the default one, not instead of it: an agent run
    is also a request, and a caller who has exhausted the general allowance
    should not be able to reach the costly routes through a separate budget.
    """
    _enforce(
        policy=_expensive_policy(settings),
        claims=claims,
        limiter=limiter,
        settings=settings,
    )


def get_expensive_rate_limit_charge(
    claims: dict[str, Any] = Depends(get_token_claims),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
) -> Callable[[], None]:
    """The same allowance, for a route whose cost depends on its *body*.

    ``/agent/resume`` is the one: a grocery decision continues a run that has
    already been paid for and regenerates nothing, while a clarification answer
    re-enters the generate node and spends LLM tokens. Declaring
    ``enforce_expensive_rate_limit`` on the route would ration both, and
    refusing a grocery decision strands a checkpointed plan; declaring neither
    leaves a generating path capped only by the general allowance. So the route
    takes this and charges itself, once it knows which kind of resume it has.

    A callable rather than a flag, so the 429 is raised from the one place that
    builds it - the headers and the message stay identical to the ones a route
    dependency produces.
    """

    def charge() -> None:
        _enforce(
            policy=_expensive_policy(settings),
            claims=claims,
            limiter=limiter,
            settings=settings,
        )

    return charge

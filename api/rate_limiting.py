"""
Per-user rate limiting, keyed on the Entra object id.

Why the user and not the IP
---------------------------
Every route here costs real money - an agent run spends LLM tokens, an upload
spends embeddings and sometimes an OCR page - and every route is authenticated,
so there is a better key available than the address a packet came from. An IP
is both too coarse and too fine: a corporate NAT puts a thousand people behind
one address, and a phone changes address between the lift and the street. The
Entra `oid` is the tenant's own immutable identifier for a person, so a limit
written against it means what it says.

`oid` rather than `sub` because `sub` is pairwise: the same person signing in
through a second client application presents a different `sub` and would get a
second allowance. `sub` is the fallback for the token types that carry no
`oid`, and `get_token_claims` already refuses a token that has neither.

Why a dependency rather than middleware
---------------------------------------
Middleware runs before FastAPI resolves anything, so it has no authenticated
principal - only a bearer token it would have to validate itself, duplicating
`dependencies/auth_deps.py`, or an unverified `sub` claim that anyone could
forge. Keying a limit on a forgeable value is not a limit. So this is a
dependency that declares `get_token_claims`, which puts it after validation and
before the handler, and `main.py` attaches it per router so the policy is
readable in one place.

Why in-process, and what that costs
------------------------------------
The counters live in this process's memory. That is a deliberate, bounded
inaccuracy rather than an oversight: `api_max_replicas` is 2, so a determined
user can get at most twice the configured allowance, and the limit exists to
stop a runaway client or a curious reviewer burning the month's tokens - not to
meter a paid product. A shared counter would mean Redis (another resource,
another bill) or a Cosmos write on every request (RUs and latency on the hot
path, to protect against a hazard this project does not have).

What would change the answer: more than a handful of replicas, or a limit that
has to be exact because somebody is being billed against it. At that point the
`RateLimiter` interface below is the seam - it has one method - and a
Redis-backed implementation replaces it without touching a route.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any

from observability.logger import get_logger

logger = get_logger("app.ratelimit")


@dataclass(frozen=True, slots=True)
class RateLimitPolicy:
    """How many requests, over how long, under what name.

    The name is what appears in the log line and the 429 body, so a user who
    hits one can be told which allowance they hit when there is more than one.
    """

    name: str
    requests: int
    window_seconds: float

    @property
    def disabled(self) -> bool:
        return self.requests <= 0


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    policy: RateLimitPolicy
    remaining: int
    # Seconds until the oldest request in the window falls out of it, which is
    # the earliest moment a refused caller could succeed. Zero when allowed.
    retry_after: float

    @property
    def retry_after_seconds(self) -> int:
        """Rounded up, because `Retry-After: 0` invites an immediate retry that
        is certain to fail."""
        return max(1, int(self.retry_after + 0.999))


class RateLimiter:
    """A sliding window of request timestamps per (policy, key).

    A sliding window rather than a fixed one: a fixed window lets a caller send
    the whole allowance in the last second of one window and again in the first
    second of the next, which is twice the limit over two adjacent seconds and
    exactly the burst this is meant to prevent. Storing the timestamps costs one
    float per request in flight, bounded by `policy.requests`, which at these
    numbers is nothing.

    Not thread-safe, and does not need to be: it is touched only from the event
    loop, and every method below runs to completion without awaiting, so no
    other task can interleave.
    """

    def __init__(self, *, max_tracked_keys: int = 10_000) -> None:
        # An LRU, so a tenant with more users than this evicts the least
        # recently seen rather than growing without bound. Keys come from
        # validated tokens, so this is not an attacker-controlled dimension -
        # but "not currently attacker-controlled" is a poor reason to leave a
        # dictionary unbounded in a long-lived process.
        self._windows: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()
        self._max_tracked_keys = max_tracked_keys

    def check(
        self, key: str, policy: RateLimitPolicy, *, now: float | None = None
    ) -> RateLimitDecision:
        """Record this request against `key` and say whether it is allowed.

        `now` is injectable so the tests can advance time without sleeping.
        """
        if policy.disabled:
            return RateLimitDecision(
                allowed=True, policy=policy, remaining=policy.requests, retry_after=0.0
            )

        moment = time.monotonic() if now is None else now
        window = self._window_for(policy.name, key)

        cutoff = moment - policy.window_seconds
        while window and window[0] <= cutoff:
            window.popleft()

        if len(window) >= policy.requests:
            # Refused requests are deliberately NOT recorded. Counting them
            # would let a client that keeps hammering hold its own window open
            # for ever, so the harder it tried the longer it would wait - and
            # the retry-after it was given would be a lie.
            oldest = window[0]
            return RateLimitDecision(
                allowed=False,
                policy=policy,
                remaining=0,
                retry_after=max(0.0, oldest + policy.window_seconds - moment),
            )

        window.append(moment)
        return RateLimitDecision(
            allowed=True,
            policy=policy,
            remaining=policy.requests - len(window),
            retry_after=0.0,
        )

    def _window_for(self, policy_name: str, key: str) -> deque[float]:
        entry = (policy_name, key)
        window = self._windows.get(entry)
        if window is None:
            window = deque()
            self._windows[entry] = window
            if len(self._windows) > self._max_tracked_keys:
                evicted, _ = self._windows.popitem(last=False)
                # The key is not logged - it is an Entra object id, and a log
                # store is a durable place for one. What an operator needs is
                # the churn: which policy's table is full and how many entries
                # it is holding, so `RATE_LIMIT_MAX_TRACKED_KEYS` can be sized.
                logger.info(
                    "Rate-limit table full for policy %s; evicted the least recently "
                    "seen key, %d tracked",
                    evicted[0],
                    len(self._windows),
                )
        else:
            self._windows.move_to_end(entry)
        return window

    def forget(self, key: str) -> None:
        """Drop every policy's window for one key. For tests and for a
        deliberate reset; nothing in a request path calls it."""
        for entry in [entry for entry in self._windows if entry[1] == key]:
            del self._windows[entry]

    @property
    def tracked_keys(self) -> int:
        return len(self._windows)


def principal_key(claims: dict[str, Any]) -> str:
    """The identity a limit is written against.

    `oid` first: it is the tenant's immutable id for the person, shared across
    every application they sign in through. `sub` is pairwise per application,
    so keying on it would hand the same person a fresh allowance per client.
    """
    for claim in ("oid", "sub"):
        value = claims.get(claim)
        if isinstance(value, str) and value.strip():
            return value.strip()
    # Unreachable through `get_token_claims`, which requires `sub`. Raised
    # rather than defaulted, because a shared default key would silently pool
    # every such caller into one allowance.
    raise ValueError("Token carries neither oid nor sub; cannot rate-limit it")


__all__ = [
    "RateLimitDecision",
    "RateLimitPolicy",
    "RateLimiter",
    "principal_key",
]

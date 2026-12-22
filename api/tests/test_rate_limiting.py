"""
Per-user rate limiting.

The window arithmetic is the substance - a limiter that is off by one either
refuses a legitimate request or lets twice the allowance through - and after
that, two decisions worth holding in place with a test:

* the key is the Entra **object id**, not the IP and not the pairwise `sub`,
  so the same person cannot double their allowance by signing in through a
  second client application;
* a **refused** request is not recorded, or a client that keeps hammering
  holds its own window open for ever and the `Retry-After` it was handed is a
  lie.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from dependencies.auth_deps import get_token_claims
from dependencies.rate_limit_deps import (
    enforce_default_rate_limit,
    enforce_expensive_rate_limit,
    get_expensive_rate_limit_charge,
)
from main import create_app
from rate_limiting import RateLimiter, RateLimitPolicy, principal_key

POLICY = RateLimitPolicy(name="test", requests=3, window_seconds=60.0)


@pytest.fixture
def limiter() -> RateLimiter:
    return RateLimiter()


# --- the window -------------------------------------------------------------


def test_requests_up_to_the_limit_are_allowed(limiter):
    for attempt in range(POLICY.requests):
        decision = limiter.check("user-1", POLICY, now=100.0 + attempt)
        assert decision.allowed is True


def test_the_request_after_the_limit_is_refused(limiter):
    for attempt in range(POLICY.requests):
        limiter.check("user-1", POLICY, now=100.0 + attempt)

    assert limiter.check("user-1", POLICY, now=103.0).allowed is False


def test_remaining_counts_down_to_zero(limiter):
    assert limiter.check("user-1", POLICY, now=100.0).remaining == 2
    assert limiter.check("user-1", POLICY, now=100.0).remaining == 1
    assert limiter.check("user-1", POLICY, now=100.0).remaining == 0


def test_the_window_slides_rather_than_resetting(limiter):
    """A fixed window lets the whole allowance through in the last second of
    one window and again in the first second of the next - twice the limit over
    two adjacent seconds, which is the burst this exists to prevent."""
    for attempt in range(POLICY.requests):
        limiter.check("user-1", POLICY, now=100.0 + attempt)

    # Still inside the window of the oldest request: refused.
    assert limiter.check("user-1", POLICY, now=159.0).allowed is False
    # The oldest has now aged out, so exactly one slot is free.
    assert limiter.check("user-1", POLICY, now=160.5).allowed is True
    assert limiter.check("user-1", POLICY, now=160.6).allowed is False


def test_retry_after_names_when_the_oldest_request_ages_out(limiter):
    limiter.check("user-1", POLICY, now=100.0)
    limiter.check("user-1", POLICY, now=120.0)
    limiter.check("user-1", POLICY, now=140.0)

    decision = limiter.check("user-1", POLICY, now=150.0)

    # The oldest was at 100 and the window is 60s, so a slot frees at 160.
    assert decision.retry_after == pytest.approx(10.0)
    assert decision.retry_after_seconds == 10


def test_retry_after_is_never_zero(limiter):
    """`Retry-After: 0` invites an immediate retry that is certain to fail."""
    limiter.check("user-1", POLICY, now=100.0)
    limiter.check("user-1", POLICY, now=100.0)
    limiter.check("user-1", POLICY, now=100.0)

    decision = limiter.check("user-1", POLICY, now=159.999)

    assert decision.retry_after < 1.0
    assert decision.retry_after_seconds == 1


def test_a_refused_request_does_not_extend_the_window(limiter):
    """Counting refusals would mean the harder a client tried the longer it
    waited, and every Retry-After it was given would be wrong."""
    for attempt in range(POLICY.requests):
        limiter.check("user-1", POLICY, now=100.0 + attempt)

    for moment in (110.0, 120.0, 130.0, 140.0, 150.0):
        assert limiter.check("user-1", POLICY, now=moment).allowed is False

    # The three accepted requests were at 100, 101 and 102, so the first slot
    # frees at 160 regardless of how many refusals happened in between.
    assert limiter.check("user-1", POLICY, now=160.5).allowed is True


# --- who the allowance belongs to --------------------------------------------


def test_each_key_has_its_own_allowance(limiter):
    for attempt in range(POLICY.requests):
        limiter.check("user-1", POLICY, now=100.0 + attempt)

    assert limiter.check("user-1", POLICY, now=103.0).allowed is False
    assert limiter.check("user-2", POLICY, now=103.0).allowed is True


def test_each_policy_has_its_own_allowance(limiter):
    """The expensive policy is checked in addition to the default one, so they
    must not share a counter - a single agent run would otherwise consume a
    slot from both at once and the arithmetic would be meaningless."""
    other = RateLimitPolicy(name="other", requests=3, window_seconds=60.0)
    for attempt in range(POLICY.requests):
        limiter.check("user-1", POLICY, now=100.0 + attempt)

    assert limiter.check("user-1", POLICY, now=103.0).allowed is False
    assert limiter.check("user-1", other, now=103.0).allowed is True


def test_the_key_is_the_object_id():
    """`oid` is the tenant's immutable id for the person. `sub` is pairwise per
    application, so keying on it hands the same person a fresh allowance for
    every client they sign in through."""
    assert principal_key({"oid": "object-id", "sub": "pairwise-subject"}) == "object-id"


def test_the_subject_is_the_fallback():
    """Not every token type carries an `oid`."""
    assert principal_key({"sub": "pairwise-subject"}) == "pairwise-subject"


@pytest.mark.parametrize("claims", [{}, {"oid": ""}, {"oid": "   ", "sub": None}])
def test_a_token_with_no_identity_is_refused_rather_than_pooled(claims):
    """A shared default key would silently pool every such caller into one
    allowance, so the first of them would exhaust it for all the others.
    Unreachable through `get_token_claims`, which requires `sub`."""
    with pytest.raises(ValueError, match="neither oid nor sub"):
        principal_key(claims)


# --- being switched off -------------------------------------------------------


def test_a_zero_allowance_disables_the_policy(limiter):
    """Which is how one policy is turned off without touching the other."""
    off = RateLimitPolicy(name="off", requests=0, window_seconds=60.0)

    for _ in range(100):
        assert limiter.check("user-1", off, now=100.0).allowed is True


def test_a_disabled_policy_records_nothing(limiter):
    off = RateLimitPolicy(name="off", requests=0, window_seconds=60.0)
    limiter.check("user-1", off, now=100.0)

    assert limiter.tracked_keys == 0


# --- not growing for ever ------------------------------------------------------


def test_the_table_is_bounded():
    """A dictionary in a process that runs for weeks needs a ceiling, even
    where the keys come from validated tokens rather than from an attacker."""
    small = RateLimiter(max_tracked_keys=3)

    for index in range(10):
        small.check(f"user-{index}", POLICY, now=100.0)

    assert small.tracked_keys == 3


def test_the_least_recently_seen_key_is_the_one_evicted():
    small = RateLimiter(max_tracked_keys=2)
    small.check("old", POLICY, now=100.0)
    small.check("recent", POLICY, now=101.0)
    # Touching "old" again makes "recent" the stale one.
    small.check("old", POLICY, now=102.0)
    small.check("new", POLICY, now=103.0)

    # "old" kept its two recorded requests; "recent" was dropped and starts over.
    assert small.check("old", POLICY, now=104.0).remaining == 0
    assert small.check("recent", POLICY, now=104.0).remaining == 2


def test_an_evicted_key_is_only_given_a_fresh_allowance(limiter):
    """Eviction loses history, which is the cost of the bound. It cannot
    produce a wrong refusal - only a missed one - and that is the right
    direction for the mistake to fall."""
    small = RateLimiter(max_tracked_keys=1)
    for attempt in range(POLICY.requests):
        small.check("user-1", POLICY, now=100.0 + attempt)
    assert small.check("user-1", POLICY, now=103.0).allowed is False

    small.check("user-2", POLICY, now=104.0)

    assert small.check("user-1", POLICY, now=105.0).allowed is True


def test_forget_drops_every_policy_for_one_key(limiter):
    other = RateLimitPolicy(name="other", requests=1, window_seconds=60.0)
    limiter.check("user-1", POLICY, now=100.0)
    limiter.check("user-1", other, now=100.0)
    limiter.check("user-2", POLICY, now=100.0)

    limiter.forget("user-1")

    assert limiter.tracked_keys == 1


# --- through the HTTP layer ----------------------------------------------------
#
# The arithmetic above is the substance, but the wiring is what a user meets: a
# 429 with a Retry-After, raised after the token is validated and before the
# handler runs. These exercise the dependency as FastAPI resolves it, with a
# stub for token validation - the limit's job starts once a token is known
# good, and `tests/test_auth.py` is where "good" is established.


@pytest.fixture
def limited_app(settings, monkeypatch):
    """The real app, with the limiter on and a tiny allowance."""
    monkeypatch.setattr(settings.rate_limit, "enabled", True)
    monkeypatch.setattr(settings.rate_limit, "default_requests", 2)
    monkeypatch.setattr(settings.rate_limit, "default_window_seconds", 60.0)
    monkeypatch.setattr(settings.rate_limit, "expensive_requests", 1)
    monkeypatch.setattr(settings.rate_limit, "expensive_window_seconds", 300.0)

    app = create_app(settings)
    app.dependency_overrides[get_token_claims] = lambda: {"oid": "object-id", "sub": "s"}

    # Nothing behind the API is configured here, so a request the limiter lets
    # through fails on its database dependency. That is the point: these assert
    # on *where* the refusal happens, not on a handler's answer, so the server
    # error is let through as a 500 response rather than re-raised.
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_a_request_within_the_allowance_is_not_a_429(limited_app):
    """It fails for its own reasons - nothing is configured in tests - but it
    is not refused by the limiter."""
    assert limited_app.get("/recipes").status_code != 429


def test_the_request_past_the_allowance_is_a_429(limited_app):
    for _ in range(2):
        limited_app.get("/recipes")

    response = limited_app.get("/recipes")

    assert response.status_code == 429
    assert "Rate limit reached" in response.json()["detail"]


def test_a_429_carries_retry_after(limited_app):
    for _ in range(2):
        limited_app.get("/recipes")

    response = limited_app.get("/recipes")

    assert int(response.headers["Retry-After"]) >= 1
    assert response.headers["X-RateLimit-Limit"] == "2"
    assert response.headers["X-RateLimit-Remaining"] == "0"
    assert response.headers["X-RateLimit-Policy"] == "default"


@pytest.fixture
def generous_default_app(settings, monkeypatch):
    """One expensive slot, a general allowance nobody will reach. Separates
    "refused because the route is costly" from "refused because you have made
    a lot of requests", which the tight fixture above cannot."""
    monkeypatch.setattr(settings.rate_limit, "enabled", True)
    monkeypatch.setattr(settings.rate_limit, "default_requests", 1000)
    monkeypatch.setattr(settings.rate_limit, "expensive_requests", 1)

    app = create_app(settings)
    app.dependency_overrides[get_token_claims] = lambda: {"oid": "object-id"}
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_resume_is_not_charged_the_expensive_allowance(generous_default_app):
    """A resume carries the grocery list the user confirmed and regenerates
    nothing, so it must stay reachable after the expensive allowance is gone -
    otherwise a user is refused the step that finishes work they have already
    spent tokens on, and a checkpointed plan becomes uncollectable."""
    generous_default_app.post("/agent/run", json={"request": "a week of dinners"})
    spent = generous_default_app.post("/agent/run", json={"request": "more"})
    assert spent.status_code == 429

    resumed = generous_default_app.post(
        "/agent/resume",
        json={"session_id": "s", "decision": {"action": "approve"}},
    )

    assert resumed.status_code != 429


def test_the_expensive_allowance_is_smaller_and_separate(limited_app):
    """One agent run is permitted, and it spends a slot from the general
    allowance too - a caller who has exhausted that must not reach the costly
    routes through a budget of their own."""
    first = limited_app.post("/agent/run", json={"request": "a week of dinners"})
    second = limited_app.post("/agent/run", json={"request": "a week of dinners"})

    assert first.status_code != 429
    assert second.status_code == 429
    assert second.headers["X-RateLimit-Policy"] == "expensive"


def test_an_upload_carries_the_expensive_allowance(limited_app):
    """Every accepted upload costs embeddings and may cost an OCR page."""
    first = limited_app.post("/recipes/upload", files={"file": ("r.md", b"# Carbonara")})
    second = limited_app.post("/recipes/upload", files={"file": ("r.md", b"# Carbonara")})

    assert first.status_code != 429
    assert second.status_code == 429
    assert second.headers["X-RateLimit-Policy"] == "expensive"


def test_health_is_never_limited(limited_app):
    """It is the readiness probe. Container Apps drops a replica out of the
    load balancer on a failed probe, so limiting it would turn a burst of
    traffic into no traffic at all - and there is no user to key it on."""
    for _ in range(20):
        assert limited_app.get("/health/ready").status_code == 200
        assert limited_app.get("/health/live").status_code == 200


def test_the_limiter_is_off_by_default(settings):
    """Tests, docker compose and `uvicorn --reload` get no limit: a developer
    hammering their own API is not a threat, and a limit that fires during a
    demo is worse than no limit at all."""
    assert settings.rate_limit.enabled is False


def test_nothing_is_counted_while_it_is_off(settings):
    app = create_app(settings)
    app.dependency_overrides[get_token_claims] = lambda: {"oid": "object-id"}

    with TestClient(app, raise_server_exceptions=False) as client:
        for _ in range(50):
            assert client.get("/recipes").status_code != 429


def test_the_429_declares_the_length_it_actually_sends(limited_app):
    """`exceptions/handlers.py` rebuilds an HTTPException's response to add
    `request_id` to the body, carrying the original's headers over so
    `Retry-After` survives. `Content-Length` must NOT come with them: it
    describes FastAPI's shorter body, Starlette does not recompute one that was
    supplied, and h11 then refuses the extra bytes - so the body is dropped and
    the client is left waiting for a length that never arrives. The ASGI test
    client does not enforce the header, which is why this asserts on it
    directly rather than on a parse failure."""
    for _ in range(2):
        limited_app.get("/recipes")

    response = limited_app.get("/recipes")

    assert response.status_code == 429
    assert int(response.headers["content-length"]) == len(response.content)
    # And the header a client acts on still came across.
    assert "Retry-After" in response.headers


# --- which routes carry which allowance ----------------------------------------
#
# The split is the whole argument of this feature, and it is spread over two
# routers plus one handler that charges itself. Nothing else would notice a
# costly route added later with no dependency, or one that loses it in a merge.
#
# This reads FastAPI's own route objects, which is version-specific: a router
# included with `dependencies=[...]` keeps those on the wrapper rather than on
# the routes themselves. `test_the_route_walk_still_works` fails loudly if an
# upgrade moves them, so the assertions below cannot start passing vacuously.

EXPENSIVE_ROUTES = {
    ("POST", "/recipes/upload"),
    ("POST", "/recipes/{document_id}/retry"),
    ("POST", "/agent/run"),
    ("POST", "/agent/stream"),
}


def _walk(app):
    """(method, path, {dependency callables}) for every mounted route,
    including the ones attached at ``include_router`` time."""
    for included in app.routes:
        router = getattr(included, "original_router", None)
        if router is None:
            continue
        context = getattr(included, "include_context", None)
        attached = {
            depends.dependency for depends in (getattr(context, "dependencies", None) or [])
        }
        for route in router.routes:
            dependant = getattr(route, "dependant", None)
            if dependant is None:
                continue
            calls = {sub.call for sub in dependant.dependencies} | attached
            for method in sorted(route.methods or ()):
                yield method, route.path, calls


def _routes_declaring(app, dependency) -> set[tuple[str, str]]:
    return {(method, path) for method, path, calls in _walk(app) if dependency in calls}


def test_the_route_walk_still_works(settings):
    """The guard on the three tests below. If a FastAPI upgrade changes where
    route dependencies live, they would all pass against an empty set."""
    app = create_app(settings)
    found = {(method, path) for method, path, _ in _walk(app)}

    assert ("GET", "/health/live") in found
    assert ("POST", "/agent/run") in found
    assert any(calls for _, _, calls in _walk(app))


def test_which_routes_are_expensive_is_pinned(settings):
    """A new route that spends money and forgets the dependency is capped only
    by the general allowance - twelve times the spend. Add it here as well as
    to the decorator, or decide deliberately that it belongs on the general
    allowance, as the two search routes do: they embed the query, which costs,
    but a `text-embedding-3-small` call is three orders of magnitude cheaper
    than a planning run and searching is what a demo does repeatedly."""
    app = create_app(settings)

    assert _routes_declaring(app, enforce_expensive_rate_limit) == EXPENSIVE_ROUTES


def test_resume_charges_itself_rather_than_declaring_the_dependency(settings):
    """It is the one route whose cost depends on its body - a grocery decision
    regenerates nothing, a clarification answer re-enters the generate node -
    so it takes the charge callable and calls it only for the second."""
    app = create_app(settings)

    assert ("POST", "/agent/resume") not in _routes_declaring(app, enforce_expensive_rate_limit)
    assert ("POST", "/agent/resume") in _routes_declaring(app, get_expensive_rate_limit_charge)


def test_every_router_but_health_carries_the_general_allowance(settings):
    """`/health` is the readiness probe and has no user to key on; everything
    else is authenticated and must be accounted for."""
    app = create_app(settings)

    paths = {path for _, path in _routes_declaring(app, enforce_default_rate_limit)}

    assert not any(path.startswith("/health") for path in paths)
    for expected in ("/auth/me", "/recipes", "/users/me/allergies", "/agent/run"):
        assert expected in paths, f"{expected} is not rate-limited"


# --- charging from inside a handler --------------------------------------------


def test_the_charge_callable_raises_the_same_429(settings, monkeypatch):
    """`/agent/resume` cannot be driven end to end here - its own dependencies
    want a database - so the mechanism it uses is exercised on a route of its
    own. The point is that a handler-raised refusal is indistinguishable from
    a dependency-raised one: same status, same headers, same message."""
    monkeypatch.setattr(settings.rate_limit, "enabled", True)
    monkeypatch.setattr(settings.rate_limit, "expensive_requests", 1)

    app = create_app(settings)

    @app.post("/_charge")
    def charge_route(
        charge: Callable[[], None] = Depends(get_expensive_rate_limit_charge),
    ) -> dict[str, str]:
        charge()
        return {"status": "charged"}

    app.dependency_overrides[get_token_claims] = lambda: {"oid": "object-id"}

    with TestClient(app) as client:
        assert client.post("/_charge").json() == {"status": "charged"}

        refused = client.post("/_charge")

    assert refused.status_code == 429
    assert refused.headers["X-RateLimit-Policy"] == "expensive"
    assert int(refused.headers["Retry-After"]) >= 1
    assert int(refused.headers["content-length"]) == len(refused.content)


def test_nothing_is_charged_when_the_handler_does_not_ask(settings, monkeypatch):
    """Which is the whole reason the route takes a callable: a grocery-decision
    resume resolves this dependency and spends nothing."""
    monkeypatch.setattr(settings.rate_limit, "enabled", True)
    monkeypatch.setattr(settings.rate_limit, "expensive_requests", 1)

    app = create_app(settings)

    @app.post("/_no_charge")
    def no_charge_route(
        charge: Callable[[], None] = Depends(get_expensive_rate_limit_charge),
    ) -> dict[str, str]:
        return {"status": "free"}

    app.dependency_overrides[get_token_claims] = lambda: {"oid": "object-id"}

    with TestClient(app) as client:
        for _ in range(20):
            assert client.post("/_no_charge").status_code == 200

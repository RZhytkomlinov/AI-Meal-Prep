"""
Application wiring.

The first version of ``main.py`` mounted only the auth router, so every other
endpoint 404'd. ``test_expected_routes_are_mounted`` is the regression test
for exactly that.

The app boots with no Azure configuration at all: unconfigured services are
left unset and reported by ``/health/ready`` rather than crashing startup.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from main import create_app


@pytest.fixture
def client(settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def test_liveness_needs_no_dependencies(client):
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_readiness_reports_unconfigured_services(client):
    response = client.get("/health/ready")
    body = response.json()
    # Nothing is configured in tests, but nothing errored either.
    assert body["ready"] is True
    assert "sql" in body["checks"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/auth/me"),
        ("PUT", "/users/me/allergies"),
        ("PUT", "/users/me/preferences"),
        ("POST", "/recipes/upload"),
        ("GET", "/recipes"),
        ("GET", "/recipes/some-id"),
        ("POST", "/recipes/some-id/retry"),
        ("DELETE", "/recipes/some-id"),
        ("POST", "/recipes/search"),
        ("GET", "/recipes/public/search"),
        ("POST", "/agent/run"),
        ("POST", "/agent/resume"),
        ("POST", "/agent/stream"),
    ],
)
def test_expected_routes_are_mounted(client, method, path):
    """A mounted-but-unauthenticated route answers 401/403, never 404."""
    response = client.request(method, path)
    assert response.status_code != 404, f"{method} {path} is not mounted"
    assert response.status_code in (401, 403, 422)


def test_protected_route_rejects_missing_token(client):
    # 401, not 403: HTTPBearer used to answer a missing Authorization header
    # with 403, which was always the wrong code for "you did not authenticate".
    assert client.get("/auth/me").status_code == 401


def test_protected_route_rejects_malformed_token(client):
    response = client.get("/auth/me", headers={"Authorization": "Bearer nonsense"})
    assert response.status_code == 401


def test_openapi_schema_builds(client):
    """Catches response_model/schema mistakes across every route at once."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/agent/run" in paths
    assert "/recipes/upload" in paths
    assert "/recipes/search" in paths


def test_cors_allows_the_local_ui(client):
    response = client.options(
        "/health/live",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_the_two_headers_a_browser_is_meant_to_read_are_exposed(client):
    """Setting a header is not the same as letting a browser read it.

    `fetch` exposes only the CORS-safelisted response headers, and neither of
    these is one - so without `expose_headers` the deployed UI reads `null` for
    both, while curl and a same-origin test client see them perfectly. Both
    exist for a client to act on: `Retry-After` on a 429, and `X-Request-Id` on
    everything, which is the whole "quote this one string and we can find every
    log line for your request" story.
    """
    # A real request, not a preflight: `Access-Control-Expose-Headers` rides on
    # the actual response. Asserting it on the OPTIONS would have passed for
    # the wrong reason, or in this case failed for the right one.
    response = client.get("/health/live", headers={"Origin": "http://localhost:3000"})
    exposed = {
        value.strip().lower()
        for value in response.headers.get("access-control-expose-headers", "").split(",")
    }
    assert {"x-request-id", "retry-after"} <= exposed

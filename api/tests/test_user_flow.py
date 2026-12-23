"""User provisioning, allergies and preferences against a real database."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cruds.user import UserCRUD
from dependencies.auth_deps import get_current_user, get_token_claims
from dependencies.crud_deps import get_user_crud
from main import create_app
from models.allergy import Allergy
from models.user import User
from routers.user import MAX_ALLERGIES
from schemas.user import AllergyIn


def _allergies(*labels: str) -> list[AllergyIn]:
    """What the router hands the CRUD, with the default severity."""
    return [AllergyIn(label=label) for label in labels]


async def test_first_sign_in_creates_user(user_service):
    claims = {
        "sub": "subject-abc",
        "preferred_username": "a@example.com",
        "name": "A Person",
        "email": "a@example.com",
    }
    user = await user_service.get_or_create_user_from_sso(claims)

    assert user.id is not None
    assert user.sub == "subject-abc"
    assert user.username == "a@example.com"
    assert user.display_name == "A Person"
    # Set by the database, not parsed from the token's iat claim.
    assert user.created_at is not None


async def test_second_sign_in_reuses_the_same_row(user_service):
    claims = {"sub": "subject-abc", "preferred_username": "a@example.com"}
    first = await user_service.get_or_create_user_from_sso(claims)
    second = await user_service.get_or_create_user_from_sso(claims)
    assert first.id == second.id


async def test_token_without_sub_raises(user_service):
    with pytest.raises(ValueError, match="sub"):
        await user_service.get_or_create_user_from_sso({"preferred_username": "x"})


async def test_user_can_have_many_allergies(user_crud, user_service):
    """The old schema had unique=True on allergies.user_id, allowing exactly
    one allergy per user."""
    user = await user_service.get_or_create_user_from_sso({"sub": "s1"})
    user = await user_crud.set_allergies(user, _allergies("Peanut", "shellfish", "Soy"))

    assert sorted(user.allergy_labels) == ["peanut", "shellfish", "soy"]


async def test_set_allergies_normalises_and_deduplicates(user_crud, user_service):
    user = await user_service.get_or_create_user_from_sso({"sub": "s2"})
    user = await user_crud.set_allergies(user, _allergies("Peanut", " peanut ", "PEANUT"))
    assert user.allergy_labels == ["peanut"]


async def test_set_allergies_replaces_rather_than_appends(user_crud, user_service):
    user = await user_service.get_or_create_user_from_sso({"sub": "s3"})
    await user_crud.set_allergies(user, _allergies("peanut", "soy"))
    user = await user_crud.set_allergies(user, _allergies("dairy"))
    assert user.allergy_labels == ["dairy"]


async def test_duplicate_allergy_is_rejected_by_the_database(session, user_service):
    user = await user_service.get_or_create_user_from_sso({"sub": "s4"})
    session.add_all(
        [Allergy(user_id=user.id, label="peanut"), Allergy(user_id=user.id, label="peanut")]
    )
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_preferences_upsert_rather_than_duplicate(user_crud, user_service):
    user = await user_service.get_or_create_user_from_sso({"sub": "s5"})
    user = await user_crud.upsert_preference(user, "cuisine", "italian", 1.0)
    user = await user_crud.upsert_preference(user, "cuisine", "thai", 0.5)

    assert len(user.preferences) == 1
    assert user.preferences[0].value == "thai"
    assert user.preferences[0].weight == 0.5


async def test_deleting_a_user_cascades_to_allergies(session, user_crud, user_service):
    """Needs ON DELETE CASCADE plus delete-orphan; the old schema had neither."""
    user = await user_service.get_or_create_user_from_sso({"sub": "s6"})
    await user_crud.set_allergies(user, _allergies("peanut", "soy"))

    await user_crud.delete(user)

    remaining = (await session.execute(Allergy.__table__.select())).all()
    assert remaining == []


async def test_adding_one_allergy_to_a_list_does_not_collide(user_crud, user_service):
    """The edit the UI makes most often, and the one that used to 500.

    ``uq_allergy_user_id_label`` is on ``(user_id, label)``, and assigning a
    fresh list to ``user.allergies`` makes SQLAlchemy insert the new rows before
    deleting the orphaned ones - so a label present in both the old list and the
    new one was inserted while its own row still existed. Every replacement test
    before this one swapped a disjoint set, which is the one case that cannot
    collide.
    """
    user = await user_service.get_or_create_user_from_sso({"sub": "overlap"})
    await user_crud.set_allergies(user, _allergies("milk"))
    user = await user_crud.set_allergies(user, _allergies("milk", "egg"))

    assert sorted(user.allergy_labels) == ["egg", "milk"]


async def test_a_retained_allergy_keeps_its_severity(user_crud, user_service):
    """Severity used to be dropped twice over: the router passed only labels,
    and a replacement rebuilt every row at the column default."""
    user = await user_service.get_or_create_user_from_sso({"sub": "severity"})
    user = await user_crud.set_allergies(user, [AllergyIn(label="peanut", severity="anaphylaxis")])
    assert [(a.label, a.severity) for a in user.allergies] == [("peanut", "anaphylaxis")]

    # Adding a second allergy must not quietly downgrade the first.
    user = await user_crud.set_allergies(
        user,
        [AllergyIn(label="peanut", severity="anaphylaxis"), AllergyIn(label="egg")],
    )
    assert sorted((a.label, a.severity) for a in user.allergies) == [
        ("egg", "avoid"),
        ("peanut", "anaphylaxis"),
    ]


async def test_severity_can_be_changed_without_recreating_the_row(user_crud, user_service):
    user = await user_service.get_or_create_user_from_sso({"sub": "severity-change"})
    user = await user_crud.set_allergies(user, _allergies("soy"))
    row_id = user.allergies[0].id

    user = await user_crud.set_allergies(user, [AllergyIn(label="soy", severity="intolerant")])

    assert [(a.id, a.severity) for a in user.allergies] == [(row_id, "intolerant")]


async def test_a_concurrent_first_sign_in_returns_one_user(user_crud, user_service):
    """``sub`` is unique, so two first-ever requests for the same token raced.

    Simulated rather than threaded: the second caller finds the row already
    committed by the first, which is exactly what the loser of the race sees
    when it retries its read.
    """
    claims = {"sub": "racer", "preferred_username": "r@example.com"}
    first = await user_service.get_or_create_user_from_sso(claims)

    # The insert the loser attempts, against a subject that now exists.
    second = await user_crud.create_from_sub(
        {"sub": "racer", "username": "r@example.com", "email": None, "display_name": None}
    )

    assert second.id == first.id


async def test_create_from_sub_still_raises_on_an_unrelated_conflict(user_crud):
    """The rescue reads back by ``sub``. A conflict on anything else must not
    be swallowed, or a real constraint failure returns somebody else's row."""
    await user_crud.create({"sub": "taken", "username": "u@example.com"})

    with pytest.raises(IntegrityError):
        # No `sub` conflict to recover from: the row this would find does not
        # exist, so the error has to propagate.
        await user_crud.create_from_sub({"username": "u@example.com"})


def test_the_allergy_list_has_a_ceiling(settings):
    """Every label is copied into each search's OData filter and into the
    planner's prompt, so an unbounded list is a request that breaks the
    requests after it. Asserted through HTTP rather than on the annotation,
    because what matters is that the request is refused.
    """
    app = create_app(settings)
    # Both: the router carries the general rate-limit dependency, which
    # declares `get_token_claims` and so reaches the bearer scheme on its own.
    app.dependency_overrides[get_token_claims] = lambda: {"oid": "object-id", "sub": "capped"}
    app.dependency_overrides[get_current_user] = lambda: User(id=1, sub="capped")
    # FastAPI resolves every dependency before it validates the body, so the
    # CRUD is built even for a request that is about to be refused. The handler
    # never runs, so it never gets used.
    app.dependency_overrides[get_user_crud] = lambda: None

    with TestClient(app) as client:
        too_many = [{"label": f"allergen-{n}"} for n in range(MAX_ALLERGIES + 1)]
        refused = client.put("/users/me/allergies", json=too_many)

    assert refused.status_code == 422, refused.text


async def test_saving_allergies_through_the_route_returns_them(settings, session, user_service):
    """The endpoint itself, on the success path.

    Every other test here calls ``UserCRUD.set_allergies`` directly, and the
    only HTTP assertion about this route was that an over-long list is refused.
    The defect this route carried was "it answers 500", so a test that it
    answers 200 - through the router's handoff, the CRUD and
    ``response_model=UserOut`` - is the one that would have caught it. A later
    change that breaks the route rather than the CRUD passes everything else.
    """
    user = await user_service.get_or_create_user_from_sso({"sub": "via-http"})
    crud = UserCRUD(session)

    app = create_app(settings)
    app.dependency_overrides[get_token_claims] = lambda: {"oid": "object-id", "sub": "via-http"}
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_user_crud] = lambda: crud

    with TestClient(app) as client:
        created = client.put(
            "/users/me/allergies",
            json=[{"label": "Milk"}, {"label": "peanut", "severity": "anaphylaxis"}],
        )
        # The edit that used to 500: one label stays, one is added.
        amended = client.put(
            "/users/me/allergies",
            json=[{"label": "milk"}, {"label": "egg"}],
        )
        # The accepting side of the cap, which only its refusal was testing.
        at_the_cap = client.put(
            "/users/me/allergies",
            json=[{"label": f"allergen-{n}"} for n in range(MAX_ALLERGIES)],
        )

    assert created.status_code == 200, created.text
    assert sorted(a["label"] for a in created.json()["allergies"]) == ["milk", "peanut"]
    assert {a["label"]: a["severity"] for a in created.json()["allergies"]}["peanut"] == (
        "anaphylaxis"
    )

    assert amended.status_code == 200, amended.text
    assert sorted(a["label"] for a in amended.json()["allergies"]) == ["egg", "milk"]

    assert at_the_cap.status_code == 200, at_the_cap.text
    assert len(at_the_cap.json()["allergies"]) == MAX_ALLERGIES


async def test_clearing_the_allergy_list_removes_every_row(user_crud, user_service):
    """The symmetric half of the overlap case, and a path the UI offers: it
    reports "Saved: no allergies recorded." when the box is emptied. With the
    rewrite the empty list runs entirely through the removal loop."""
    user = await user_service.get_or_create_user_from_sso({"sub": "clearer"})
    await user_crud.set_allergies(user, _allergies("milk", "egg"))

    user = await user_crud.set_allergies(user, [])

    assert user.allergy_labels == []


async def test_the_race_recovery_keeps_the_session_s_other_work(user_crud, user_service, session):
    """The savepoint, asserted rather than described.

    ``create_from_sub`` used to recover with ``session.rollback()``, which
    discards the whole request-scoped session that every other CRUD in the
    request shares - so uncommitted work alongside it was lost on the one
    branch that only fires under a race, and the caller was still handed a user
    and saw nothing wrong.
    """
    first = await user_service.get_or_create_user_from_sso({"sub": "savepoint"})

    # Uncommitted work in the same session, of the kind another CRUD would have
    # pending when the race is lost.
    first.display_name = "edited but not committed"

    recovered = await user_crud.create_from_sub({"sub": "savepoint", "username": "s@example.com"})

    assert recovered.id == first.id

    # Asserted against the row, not the attribute. The hazard is a database
    # fact - the UPDATE being undone - and an object still in the identity map
    # holds the edited value either way. `begin_nested()` flushes pending state
    # *before* emitting the SAVEPOINT, which is what keeps it; a version that
    # flushed inside would leave the attribute looking right and never write it.
    await session.commit()
    session.expire_all()
    stored = (await session.execute(select(User).where(User.sub == "savepoint"))).scalars().one()

    assert stored.display_name == "edited but not committed"

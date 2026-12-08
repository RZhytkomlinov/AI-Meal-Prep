"""User provisioning, allergies and preferences against a real database."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from models.allergy import Allergy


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
    user = await user_crud.set_allergies(user, ["Peanut", "shellfish", "Soy"])

    assert sorted(user.allergy_labels) == ["peanut", "shellfish", "soy"]


async def test_set_allergies_normalises_and_deduplicates(user_crud, user_service):
    user = await user_service.get_or_create_user_from_sso({"sub": "s2"})
    user = await user_crud.set_allergies(user, ["Peanut", " peanut ", "PEANUT"])
    assert user.allergy_labels == ["peanut"]


async def test_set_allergies_replaces_rather_than_appends(user_crud, user_service):
    user = await user_service.get_or_create_user_from_sso({"sub": "s3"})
    await user_crud.set_allergies(user, ["peanut", "soy"])
    user = await user_crud.set_allergies(user, ["dairy"])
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
    await user_crud.set_allergies(user, ["peanut", "soy"])

    await user_crud.delete(user)

    remaining = (await session.execute(Allergy.__table__.select())).all()
    assert remaining == []

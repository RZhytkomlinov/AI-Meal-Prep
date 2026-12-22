"""The migration revision this code expects the database to be at.

Why a constant and not a lookup. Finding alembic's head at runtime means
reading ``alembic.ini`` and the ``versions/`` directory from inside the
container, which depends on the working directory and on files that exist only
because the Dockerfile copies the whole tree. A plain string needs none of
that, and comparing it against ``alembic_version`` is one cheap query.

The obvious hazard is that somebody adds a migration and forgets these lines,
so ``test_the_expected_revision_is_alembics_head`` reads the ``versions/``
directory and fails the build when they disagree. The fragile half runs in CI,
where a wrong answer costs a red tick; the deployed half is a comparison that
cannot itself be wrong.

``KNOWN_REVISIONS`` is what makes "behind" distinguishable from "ahead", and
the distinction is not pedantry. Migrations here are the admin's job and are
run *before* the image that needs them is deployed, so for the minutes between
the two every running replica is older than the database - and a rollback is
the same state, indefinitely. A database this image has a migration file for
is behind it: columns the code names are missing and every request touching
them is a 500, so traffic should be held back. A revision this image has never
heard of is ahead of it, which an additive migration survives perfectly well,
and refusing traffic for that would mean routine migrations caused outages.
"""

from __future__ import annotations

from typing import Final

EXPECTED_REVISION: Final[str] = "c3d4e5f6a7b8"

# Every revision in this image's `alembic/versions`, head included. Written
# out rather than globbed for the same reason as above: no filesystem, no
# working directory, no surprise in a container. The test keeps it honest.
KNOWN_REVISIONS: Final[frozenset[str]] = frozenset(
    {
        "fe8d2b678fce",
        "9d5e1c72a1d1",
        "9cbbdcb9ac64",
        "88953f9aec73",
        "a1b2c3d4e5f6",
        "b2c3d4e5f6a7",
        "c3d4e5f6a7b8",
    }
)

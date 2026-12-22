"""The migration revision this code expects the database to be at.

Why a constant and not a lookup. Finding alembic's head at runtime means
reading ``alembic.ini`` and the ``versions/`` directory from inside the
container, which depends on the working directory and on files that exist only
because the Dockerfile copies the whole tree. A plain string needs none of
that, and comparing it against ``alembic_version`` is one cheap query.

The obvious hazard is that somebody adds a migration and forgets this line, so
``test_the_expected_revision_is_alembics_head`` reads the ``versions/``
directory and fails the build when the two disagree. The fragile half runs in
CI, where a wrong answer costs a red tick; the deployed half is a comparison
that cannot itself be wrong.
"""

from __future__ import annotations

from typing import Final

EXPECTED_REVISION: Final[str] = "c3d4e5f6a7b8"

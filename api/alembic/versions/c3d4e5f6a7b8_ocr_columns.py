"""phase 5: record what OCR read

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-22

Photos and scanned PDFs are now read by Azure AI Document Intelligence, which
means two facts about a document that were not previously recordable: how many
pages were read (zero for every upload with a text layer, which is most of
them and the reason the bill is what it is) and how confident the service was
about the words it returned.

The confidence is the one worth having. OCR is the only stage in this pipeline
that can hand the allergen guard a *plausible but wrong* ingredient line, and a
mean confidence of 0.55 is the difference between a badly-written recipe and a
blurry photograph. Nullable rather than defaulted to zero: "no OCR ran" and
"OCR ran and read nothing confidently" are different facts, and a 0.0 would
conflate them.

A third column, ``ocr_cache_blob``, records where the OCR'd text was cached.
That is a deletion concern rather than a reporting one: the cache is keyed on
the file's content hash, and by the time a document is deleted its bytes are
gone, so the path has to have been written down while they existed. Without it
the transcription - the recipe's full text - outlives the blob, the chunks and
the row it belonged to.

Additive and reversible. ``ocr_pages`` carries a server default so the rows
already in the table take a value without a backfill; the other two are
nullable, which is the same thing for them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: str | Sequence[str] | None = "b2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "recipe_document",
        sa.Column("ocr_pages", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "recipe_document",
        sa.Column("ocr_confidence", sa.Float(), nullable=True),
    )
    op.add_column(
        "recipe_document",
        sa.Column("ocr_cache_blob", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("recipe_document", "ocr_cache_blob")
    op.drop_column("recipe_document", "ocr_confidence")
    op.drop_column("recipe_document", "ocr_pages")

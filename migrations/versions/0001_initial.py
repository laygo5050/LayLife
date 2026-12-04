"""Load the packaged initial schema.

Downgrade is refused so source records stay protected.
"""

from __future__ import annotations

import importlib.resources

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    script = (
        importlib.resources.files("laylife")
        .joinpath("sql", "initial.sql")
        .read_text(encoding="utf-8")
    )
    raw_connection = op.get_bind().connection.driver_connection
    with raw_connection.cursor() as cursor:
        cursor.execute(script, prepare=False)


def downgrade() -> None:
    raise RuntimeError(
        "Migration 0001 is forward-only to protect source records"
    )

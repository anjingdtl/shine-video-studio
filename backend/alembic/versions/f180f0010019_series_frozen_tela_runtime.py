"""Freeze the Tela H3 runtime into the production series that executes on it.

A Tela series is one plan: its shots must all run on the program, version,
weights and effective recipe the plan froze.  A rebind only reaches series
created after it, and a retake keeps the runtime its source task froze.
"""

import sqlalchemy as sa
from alembic import op

revision = "f180f0010019"
down_revision = "f180f0010018"
branch_labels = None
depends_on = None

TABLE = "production_series"
COLUMN = "frozen_tela_runtime"


def _columns():
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade():
    if op.get_context().as_sql:
        return
    if COLUMN in _columns():
        # A ledger built from the models already carries the column.
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=True))


def downgrade():
    if op.get_context().as_sql or COLUMN not in _columns():
        return
    op.drop_column(TABLE, COLUMN)

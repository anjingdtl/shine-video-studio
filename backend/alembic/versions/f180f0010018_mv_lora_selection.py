"""Sparse MV LoRA choices. Frozen requests live in the existing production facts JSON."""

import sqlalchemy as sa

from alembic import op

revision = "f180f0010018"
down_revision = "f180f0010017"
branch_labels = None
depends_on = None

_TABLES = ("mv_projects", "mv_segments")
_COLUMN = "lora_selection_json"


def _has_selection(inspector, table):
    return inspector.has_table(table) and any(col["name"] == _COLUMN for col in inspector.get_columns(table))


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for table in _TABLES:
        if inspector.has_table(table) and not _has_selection(inspector, table):
            op.add_column(table, sa.Column(_COLUMN, sa.JSON(none_as_null=True), nullable=True))


def downgrade():
    # Validate before any DDL. Never rebuild an MV parent table (cascading foreign keys).
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = [table for table in _TABLES if _has_selection(inspector, table)]
    for table in tables:
        if bind.execute(sa.text(f"SELECT 1 FROM {table} WHERE {_COLUMN} IS NOT NULL LIMIT 1")).first():
            raise RuntimeError("MV LoRA selections exist; refusing destructive downgrade.")
    if inspector.has_table("mv_render_jobs"):
        jobs = sa.table("mv_render_jobs", sa.column("production_facts_json", sa.JSON))
        for facts in bind.execute(sa.select(jobs.c.production_facts_json)).scalars():
            if isinstance(facts, dict) and facts.get("frozen_loras"):
                raise RuntimeError("MV frozen LoRA jobs exist; refusing incompatible downgrade.")
    for table in reversed(tables):
        op.execute(sa.text(f"ALTER TABLE {table} DROP COLUMN {_COLUMN}"))

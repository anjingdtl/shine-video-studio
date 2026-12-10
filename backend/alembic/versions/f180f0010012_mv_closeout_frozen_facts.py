"""MV Studio close-out: freeze request production facts and keep cut analysis as evidence.

Three additive nullable columns on the MV ledger, no new table and no new state machine:

- ``mv_render_jobs.production_facts_json`` - the raw segment/project settings a request
  was frozen from, so candidate validity is adjudicated against frozen facts instead of
  frame count alone.
- ``mv_render_jobs.seam_analysis_json`` - the advisory ``internal_cut`` cut measurement.
- ``mv_segments.selection_facts_sha256`` - the facts a historical take was explicitly
  re-adopted under.

Revision ID: f180f0010012
Revises: f180f0010011
Create Date: 2026-12-10
"""

import sqlalchemy as sa

from alembic import op

revision = "f180f0010012"
down_revision = "f180f0010011"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    if "mv_render_jobs" in tables:
        columns = {column["name"] for column in inspector.get_columns("mv_render_jobs")}
        with op.batch_alter_table("mv_render_jobs") as batch:
            if "production_facts_json" not in columns:
                batch.add_column(sa.Column("production_facts_json", sa.JSON(), nullable=True))
            if "seam_analysis_json" not in columns:
                batch.add_column(sa.Column("seam_analysis_json", sa.JSON(), nullable=True))

    if "mv_segments" in tables:
        columns = {column["name"] for column in inspector.get_columns("mv_segments")}
        with op.batch_alter_table("mv_segments") as batch:
            if "selection_facts_sha256" not in columns:
                batch.add_column(sa.Column("selection_facts_sha256", sa.String(64), nullable=True))


def downgrade():
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    if "mv_render_jobs" in tables:
        with op.batch_alter_table("mv_render_jobs") as batch:
            batch.drop_column("seam_analysis_json")
            batch.drop_column("production_facts_json")

    if "mv_segments" in tables:
        with op.batch_alter_table("mv_segments") as batch:
            batch.drop_column("selection_facts_sha256")

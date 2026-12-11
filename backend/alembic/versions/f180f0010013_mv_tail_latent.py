"""MV Studio: keep each take's final latent rows for held continuations.

Two additive nullable columns on the MV ledger, no new table and no new state machine:

- ``mv_render_jobs.tail_latent_path`` - where the take's final video latent rows were stored.
- ``mv_render_jobs.tail_latent_sha256`` - their digest, verified before a continuation reads them.

A ``latent_hold`` continuation holds the upstream take's own final latents. Re-encoding the
upstream's pixels instead came back about 4 luma darker at every join (2026-12-11), so the
latents themselves are kept. Takes rendered before this revision have none; a continuation of
such a take is refused by name and asks for the upstream to be rendered again.

Revision ID: f180f0010013
Revises: f180f0010012
Create Date: 2026-12-11
"""

import sqlalchemy as sa

from alembic import op

revision = "f180f0010013"
down_revision = "f180f0010012"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if "mv_render_jobs" not in set(inspector.get_table_names()):
        return
    columns = {column["name"] for column in inspector.get_columns("mv_render_jobs")}
    if "tail_latent_path" not in columns:
        op.add_column("mv_render_jobs", sa.Column("tail_latent_path", sa.String(500), nullable=True))
    if "tail_latent_sha256" not in columns:
        op.add_column("mv_render_jobs", sa.Column("tail_latent_sha256", sa.String(64), nullable=True))


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if "mv_render_jobs" not in set(inspector.get_table_names()):
        return
    columns = {column["name"] for column in inspector.get_columns("mv_render_jobs")}
    # Plain ALTER, never a table rebuild: ``mv_job_attempts`` cascades from this table, so
    # recreating it would delete that ledger's rows on the way back.
    if "tail_latent_sha256" in columns:
        op.drop_column("mv_render_jobs", "tail_latent_sha256")
    if "tail_latent_path" in columns:
        op.drop_column("mv_render_jobs", "tail_latent_path")

"""Seven-stage shots: keep each take's final latent rows for the shot that continues it.

Two additive nullable columns on the job ledger, the same pair ``mv_render_jobs`` gained in
``f180f0010013``:

- ``jobs.tail_latent_path`` - where the take's final video latent rows were stored.
- ``jobs.tail_latent_sha256`` - their digest, verified before a continuation reads them.

A shot that continues the previous one holds that take's own final latents; re-drawing its final
frame from a picture made every shot in a chain one step towards the model's idealised face.
Takes rendered before this revision have none; a continuation of such a take is refused by name
and asks for the shot to be rendered again.

Revision ID: f180f0010014
Revises: f180f0010013
Create Date: 2026-12-11
"""

import sqlalchemy as sa

from alembic import op

revision = "f180f0010014"
down_revision = "f180f0010013"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if "jobs" not in set(inspector.get_table_names()):
        return
    columns = {column["name"] for column in inspector.get_columns("jobs")}
    if "tail_latent_path" not in columns:
        op.add_column("jobs", sa.Column("tail_latent_path", sa.String(500), nullable=True))
    if "tail_latent_sha256" not in columns:
        op.add_column("jobs", sa.Column("tail_latent_sha256", sa.String(64), nullable=True))


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if "jobs" not in set(inspector.get_table_names()):
        return
    columns = {column["name"] for column in inspector.get_columns("jobs")}
    # Plain ALTER, never a table rebuild: ``job_attempts`` and ``qc_reports`` cascade from
    # ``jobs``, so recreating it would delete their rows on the way back (measured 2026-12-11).
    if "tail_latent_sha256" in columns:
        op.drop_column("jobs", "tail_latent_sha256")
    if "tail_latent_path" in columns:
        op.drop_column("jobs", "tail_latent_path")

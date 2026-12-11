"""MV Studio: one active batch per project, and the request a batch was frozen from.

Two additive facts on ``mv_production_runs``, no new table and no new state machine:

- ``request_sha256`` - the canonical identity of the request (timeline revision, master hash,
  scope, segment list, seed).  A retry naming the same idempotency key is answered with the
  same batch only while it describes the same request.
- ``uq_mv_run_active_project`` - a partial unique index on ``project_id`` for the statuses a
  batch can be active in, so "one project never runs two batches at once" is a database
  invariant rather than a read-then-write assumption.

A database that already holds two active batches for one project is left as it is and the
upgrade stops by name: those rows carry real submissions, and closing one of them from a
migration would invent a decision nobody made.

Revision ID: f180f0010015
Revises: f180f0010014
Create Date: 2026-12-11
"""

import sqlalchemy as sa

from alembic import op

revision = "f180f0010015"
down_revision = "f180f0010014"
branch_labels = None
depends_on = None

ACTIVE_STATUSES = ("QUEUED", "PENDING", "RUNNING", "PAUSE_REQUESTED", "CANCEL_REQUESTED")


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "mv_production_runs" not in set(inspector.get_table_names()):
        return
    columns = {column["name"] for column in inspector.get_columns("mv_production_runs")}
    if "request_sha256" not in columns:
        op.add_column("mv_production_runs", sa.Column("request_sha256", sa.String(64), nullable=True))

    duplicates = list(
        bind.execute(
            sa.text(
                "SELECT project_id, COUNT(*) FROM mv_production_runs "
                f"WHERE status IN {ACTIVE_STATUSES} GROUP BY project_id HAVING COUNT(*) > 1"
            )
        )
    )
    if duplicates:
        detail = ", ".join(f"{row[0]} ({row[1]} 个活动批次)" for row in duplicates)
        raise RuntimeError(
            "MV 台账中已存在同一作品的多个活动批次，无法建立唯一活动批次约束："
            f"{detail}。请先在成片页对账并取消多余批次后重新升级。"
        )

    indexes = {index["name"] for index in inspector.get_indexes("mv_production_runs")}
    if "uq_mv_run_active_project" not in indexes:
        op.create_index(
            "uq_mv_run_active_project",
            "mv_production_runs",
            ["project_id"],
            unique=True,
            sqlite_where=sa.text(f"status IN {ACTIVE_STATUSES}"),
        )


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if "mv_production_runs" not in set(inspector.get_table_names()):
        return
    indexes = {index["name"] for index in inspector.get_indexes("mv_production_runs")}
    if "uq_mv_run_active_project" in indexes:
        op.drop_index("uq_mv_run_active_project", table_name="mv_production_runs")
    columns = {column["name"] for column in inspector.get_columns("mv_production_runs")}
    if "request_sha256" in columns:
        op.drop_column("mv_production_runs", "request_sha256")

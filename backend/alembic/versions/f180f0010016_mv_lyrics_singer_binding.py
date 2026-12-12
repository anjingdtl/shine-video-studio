"""MV Studio: lyrics alignment, vocal attribution, and segment performance plan columns.

Additive nullable columns on the existing MV ledger (no parallel tables or gates):

- ``mv_music_analyses.source_task_id``, ``input_sha256``, ``schema_version``,
  ``report_json``, ``derived_artifacts_json`` — machine analysis provenance and
  structured suggestions keyed by full input identity.
- ``mv_timeline_revisions.music_performance_json`` — user-adopted lyrics lines,
  vocal spans, and singer-to-character cast map versioned with the timeline.
- ``mv_segments.performance_plan_json`` — per-segment visual staging decision
  (who is visible, who lip-syncs, who listens, and off-screen vocalists).

Historical projects keep NULL values and preserve legacy semantics untouched.
Downgrade refuses to drop populated adopted performance data or task links.

Revision ID: f180f0010016
Revises: f180f0010015
Create Date: 2026-12-12
"""

import sqlalchemy as sa

from alembic import op

revision = "f180f0010016"
down_revision = "f180f0010015"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "mv_music_analyses" in tables:
        cols = {c["name"] for c in inspector.get_columns("mv_music_analyses")}
        if "source_task_id" not in cols:
            op.add_column("mv_music_analyses", sa.Column("source_task_id", sa.String(36), nullable=True))
        if "input_sha256" not in cols:
            op.add_column("mv_music_analyses", sa.Column("input_sha256", sa.String(64), nullable=True))
        if "schema_version" not in cols:
            op.add_column("mv_music_analyses", sa.Column("schema_version", sa.String(32), nullable=True))
        if "report_json" not in cols:
            op.add_column("mv_music_analyses", sa.Column("report_json", sa.JSON(), nullable=True))
        if "derived_artifacts_json" not in cols:
            op.add_column("mv_music_analyses", sa.Column("derived_artifacts_json", sa.JSON(), nullable=True))
        indexes = {idx["name"] for idx in inspector.get_indexes("mv_music_analyses")}
        if "ix_mv_music_analyses_source_task_id" not in indexes:
            op.create_index("ix_mv_music_analyses_source_task_id", "mv_music_analyses", ["source_task_id"])
        if "ix_mv_music_analyses_input_sha256" not in indexes:
            op.create_index("ix_mv_music_analyses_input_sha256", "mv_music_analyses", ["input_sha256"])
        if "uq_mv_analysis_source_task" not in indexes:
            op.create_index(
                "uq_mv_analysis_source_task",
                "mv_music_analyses",
                ["source_task_id"],
                unique=True,
                sqlite_where=sa.text("source_task_id IS NOT NULL"),
            )

    if "mv_timeline_revisions" in tables:
        cols = {c["name"] for c in inspector.get_columns("mv_timeline_revisions")}
        if "music_performance_json" not in cols:
            op.add_column("mv_timeline_revisions", sa.Column("music_performance_json", sa.JSON(), nullable=True))

    if "mv_segments" in tables:
        cols = {c["name"] for c in inspector.get_columns("mv_segments")}
        if "performance_plan_json" not in cols:
            op.add_column("mv_segments", sa.Column("performance_plan_json", sa.JSON(), nullable=True))


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # Refuse destructive downgrade if adopted performance snapshots or task-linked analyses exist.
    populated: list[str] = []
    if "mv_timeline_revisions" in tables:
        cols = {c["name"] for c in inspector.get_columns("mv_timeline_revisions")}
        if "music_performance_json" in cols:
            cnt = bind.execute(
                sa.text("SELECT COUNT(*) FROM mv_timeline_revisions WHERE json_type(music_performance_json) != 'null'")
            ).scalar()
            if cnt:
                populated.append(f"mv_timeline_revisions.music_performance_json ({cnt})")
    if "mv_segments" in tables:
        cols = {c["name"] for c in inspector.get_columns("mv_segments")}
        if "performance_plan_json" in cols:
            cnt = bind.execute(
                sa.text("SELECT COUNT(*) FROM mv_segments WHERE json_type(performance_plan_json) != 'null'")
            ).scalar()
            if cnt:
                populated.append(f"mv_segments.performance_plan_json ({cnt})")
    if "mv_music_analyses" in tables:
        cols = {c["name"] for c in inspector.get_columns("mv_music_analyses")}
        if "source_task_id" in cols:
            cnt = bind.execute(
                sa.text("SELECT COUNT(*) FROM mv_music_analyses WHERE source_task_id IS NOT NULL")
            ).scalar()
            if cnt:
                populated.append(f"mv_music_analyses.source_task_id ({cnt})")
    if populated:
        raise RuntimeError(
            "回退迁移将丢弃已采用的 MV 歌词/声部数据或分析任务引用，已拒绝执行：" + ", ".join(populated)
        )

    if "mv_segments" in tables:
        cols = {c["name"] for c in inspector.get_columns("mv_segments")}
        if "performance_plan_json" in cols:
            op.drop_column("mv_segments", "performance_plan_json")

    if "mv_timeline_revisions" in tables:
        cols = {c["name"] for c in inspector.get_columns("mv_timeline_revisions")}
        if "music_performance_json" in cols:
            op.drop_column("mv_timeline_revisions", "music_performance_json")

    if "mv_music_analyses" in tables:
        indexes = {idx["name"] for idx in inspector.get_indexes("mv_music_analyses")}
        for idx_name in (
            "uq_mv_analysis_source_task",
            "ix_mv_music_analyses_input_sha256",
            "ix_mv_music_analyses_source_task_id",
        ):
            if idx_name in indexes:
                op.drop_index(idx_name, table_name="mv_music_analyses")
        cols = {c["name"] for c in inspector.get_columns("mv_music_analyses")}
        for col_name in (
            "derived_artifacts_json",
            "report_json",
            "schema_version",
            "input_sha256",
            "source_task_id",
        ):
            if col_name in cols:
                op.drop_column("mv_music_analyses", col_name)

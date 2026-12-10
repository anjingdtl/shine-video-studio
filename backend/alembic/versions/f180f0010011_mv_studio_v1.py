"""Shine MV Studio V1.0 schema tables (additive, single SQLite database).

Revision ID: f180f0010011
Revises: f180f0010010
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "f180f0010011"
down_revision = "f180f0010010"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    existing = _tables()

    if "mv_projects" not in existing:
        op.create_table(
            "mv_projects",
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("current_master_id", sa.String(36), nullable=True),
            sa.Column("current_timeline_revision_id", sa.String(36), nullable=True),
            sa.Column("fps_num", sa.Integer(), nullable=False, server_default=sa.text("24")),
            sa.Column("fps_den", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("width", sa.Integer(), nullable=False, server_default=sa.text("1344")),
            sa.Column("height", sa.Integer(), nullable=False, server_default=sa.text("768")),
            sa.Column("max_segment_s", sa.Float(), nullable=False, server_default=sa.text("10.0")),
            sa.Column("variant_id", sa.String(64), nullable=False, server_default=sa.text("'h3-ref2va-int8-convrot'")),
            sa.Column("accelerator_id", sa.String(32), nullable=False, server_default=sa.text("'pdd8'")),
            sa.Column("audio_lock_mode", sa.String(24), nullable=False, server_default=sa.text("'latent_mask'")),
            sa.Column("song_language", sa.String(32), nullable=False, server_default=sa.text("'Chinese'")),
            sa.Column("director_intent", sa.Text(), nullable=False, server_default=sa.text("''")),
            sa.Column("lyrics_text", sa.Text(), nullable=False, server_default=sa.text("''")),
            sa.Column("style_snapshot_json", sa.JSON(), nullable=True),
            sa.Column("style_snapshot_sha256", sa.String(64), nullable=True),
            sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )

    if "mv_music_masters" not in existing:
        op.create_table(
            "mv_music_masters",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("asset_id", sa.String(36), sa.ForeignKey("assets.id", ondelete="SET NULL"), nullable=True),
            sa.Column("version_no", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("filename", sa.String(255), nullable=False),
            sa.Column("content_type", sa.String(120), nullable=False, server_default=sa.text("'audio/wav'")),
            sa.Column("storage_path", sa.String(500), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("byte_size", sa.Integer(), nullable=False),
            sa.Column("container", sa.String(64), nullable=False),
            sa.Column("codec", sa.String(64), nullable=False),
            sa.Column("sample_rate", sa.Integer(), nullable=False),
            sa.Column("channels", sa.Integer(), nullable=False),
            sa.Column("bit_depth", sa.Integer(), nullable=True),
            sa.Column("decoded_samples", sa.Integer(), nullable=False),
            sa.Column("duration_s", sa.Float(), nullable=False),
            sa.Column("start_time_s", sa.Float(), nullable=False, server_default=sa.text("0.0")),
            sa.Column("stream_info_json", sa.JSON(), nullable=False),
            sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("1")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("project_id", "version_no", name="uq_mv_music_master_version"),
        )
        op.create_index("ix_mv_music_masters_project_id", "mv_music_masters", ["project_id"])
        op.create_index("ix_mv_music_masters_sha256", "mv_music_masters", ["sha256"])

    if "mv_music_analyses" not in existing:
        op.create_table(
            "mv_music_analyses",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column(
                "master_id", sa.String(36), sa.ForeignKey("mv_music_masters.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("analyzer_name", sa.String(64), nullable=False, server_default=sa.text("'ffmpeg_energy_v1'")),
            sa.Column("analyzer_version", sa.String(32), nullable=False, server_default=sa.text("'1.0.0'")),
            sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'READY'")),
            sa.Column("waveform_peaks_json", sa.JSON(), nullable=False),
            sa.Column("energy_curve_json", sa.JSON(), nullable=False),
            sa.Column("candidate_silences_json", sa.JSON(), nullable=False),
            sa.Column("candidate_beats_json", sa.JSON(), nullable=False),
            sa.Column("candidate_sections_json", sa.JSON(), nullable=False),
            sa.Column("lyrics_cues_json", sa.JSON(), nullable=False),
            sa.Column("estimated_bpm", sa.Float(), nullable=True),
            sa.Column("error_detail", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_mv_music_analyses_project_id", "mv_music_analyses", ["project_id"])
        op.create_index("ix_mv_music_analyses_master_id", "mv_music_analyses", ["master_id"])

    if "mv_timeline_revisions" not in existing:
        op.create_table(
            "mv_timeline_revisions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column(
                "master_id", sa.String(36), sa.ForeignKey("mv_music_masters.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("revision_no", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("fps_num", sa.Integer(), nullable=False, server_default=sa.text("24")),
            sa.Column("fps_den", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("total_frames", sa.Integer(), nullable=False),
            sa.Column("tail_residual_s", sa.Float(), nullable=False, server_default=sa.text("0.0")),
            sa.Column("source_kind", sa.String(32), nullable=False, server_default=sa.text("'manual'")),
            sa.Column("frozen", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("project_id", "revision_no", name="uq_mv_timeline_revision_no"),
        )
        op.create_index("ix_mv_timeline_revisions_project_id", "mv_timeline_revisions", ["project_id"])
        op.create_index("ix_mv_timeline_revisions_master_id", "mv_timeline_revisions", ["master_id"])

    if "mv_segments" not in existing:
        op.create_table(
            "mv_segments",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column(
                "timeline_revision_id",
                sa.String(36),
                sa.ForeignKey("mv_timeline_revisions.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("segment_key", sa.String(36), nullable=False),
            sa.Column("ordinal", sa.Integer(), nullable=False),
            sa.Column("start_sample", sa.Integer(), nullable=False),
            sa.Column("end_sample", sa.Integer(), nullable=False),
            sa.Column("start_frame", sa.Integer(), nullable=False),
            sa.Column("end_frame", sa.Integer(), nullable=False),
            sa.Column("target_frames", sa.Integer(), nullable=False),
            sa.Column("performance_mode", sa.String(24), nullable=False, server_default=sa.text("'singing'")),
            sa.Column("audio_lock_mode", sa.String(24), nullable=False, server_default=sa.text("'latent_mask'")),
            sa.Column("continuity_mode", sa.String(24), nullable=False, server_default=sa.text("'independent'")),
            sa.Column("continuity_source_segment_key", sa.String(36), nullable=True),
            sa.Column("prompt_text", sa.Text(), nullable=False, server_default=sa.text("''")),
            sa.Column("compiled_prompt_text", sa.Text(), nullable=False, server_default=sa.text("''")),
            sa.Column("compiled_prompt_sha256", sa.String(64), nullable=False, server_default=sa.text("''")),
            sa.Column("compiler_version", sa.String(64), nullable=False, server_default=sa.text("''")),
            sa.Column("reference_bindings_json", sa.JSON(), nullable=False),
            sa.Column("seed", sa.Integer(), nullable=True),
            sa.Column("locked_by_user", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("active_candidate_job_id", sa.String(36), nullable=True),
            sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("timeline_revision_id", "segment_key", name="uq_mv_seg_timeline_key"),
        )
        op.create_index("ix_mv_segments_project_id", "mv_segments", ["project_id"])
        op.create_index("ix_mv_segments_timeline_revision_id", "mv_segments", ["timeline_revision_id"])
        op.create_index("ix_mv_segments_timeline_ord", "mv_segments", ["timeline_revision_id", "ordinal"])

    if "mv_production_runs" not in existing:
        op.create_table(
            "mv_production_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column(
                "timeline_revision_id",
                sa.String(36),
                sa.ForeignKey("mv_timeline_revisions.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
            sa.Column("scope_kind", sa.String(24), nullable=False, server_default=sa.text("'all'")),
            sa.Column("scope_segment_keys_json", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'QUEUED'")),
            sa.Column("worker_id", sa.String(64), nullable=True),
            sa.Column("lease_id", sa.String(64), nullable=True),
            sa.Column("lease_owner", sa.String(128), nullable=True),
            sa.Column("error_code", sa.String(64), nullable=True),
            sa.Column("error_detail", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_mv_production_runs_project_id", "mv_production_runs", ["project_id"])
        op.create_index("ix_mv_production_runs_status", "mv_production_runs", ["status"])

    if "mv_render_jobs" not in existing:
        op.create_table(
            "mv_render_jobs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "run_id", sa.String(36), sa.ForeignKey("mv_production_runs.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column(
                "timeline_revision_id",
                sa.String(36),
                sa.ForeignKey("mv_timeline_revisions.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("segment_id", sa.String(36), sa.ForeignKey("mv_segments.id", ondelete="CASCADE"), nullable=False),
            sa.Column("segment_key", sa.String(36), nullable=False),
            sa.Column("segment_revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("ordinal", sa.Integer(), nullable=False),
            sa.Column("idempotency_key", sa.String(160), nullable=False, unique=True),
            sa.Column("start_sample", sa.Integer(), nullable=False),
            sa.Column("end_sample", sa.Integer(), nullable=False),
            sa.Column("start_frame", sa.Integer(), nullable=False),
            sa.Column("end_frame", sa.Integer(), nullable=False),
            sa.Column("target_frames", sa.Integer(), nullable=False),
            sa.Column("render_frames", sa.Integer(), nullable=False),
            sa.Column("trim_start_frame", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("trim_frame_count", sa.Integer(), nullable=False),
            sa.Column("pad_audio_frames", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("fps_num", sa.Integer(), nullable=False, server_default=sa.text("24")),
            sa.Column("fps_den", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("width", sa.Integer(), nullable=False, server_default=sa.text("1344")),
            sa.Column("height", sa.Integer(), nullable=False, server_default=sa.text("768")),
            sa.Column("performance_mode", sa.String(24), nullable=False, server_default=sa.text("'singing'")),
            sa.Column("audio_lock_mode", sa.String(24), nullable=False, server_default=sa.text("'latent_mask'")),
            sa.Column("continuity_mode", sa.String(24), nullable=False, server_default=sa.text("'independent'")),
            sa.Column("continuity_source_job_id", sa.String(36), nullable=True),
            sa.Column("variant_id", sa.String(64), nullable=False, server_default=sa.text("'h3-ref2va-int8-convrot'")),
            sa.Column("accelerator_id", sa.String(32), nullable=False, server_default=sa.text("'pdd8'")),
            sa.Column("seed", sa.Integer(), nullable=False),
            sa.Column("prompt_text", sa.Text(), nullable=False),
            sa.Column("prompt_sha256", sa.String(64), nullable=False),
            sa.Column("compiler_version", sa.String(64), nullable=False),
            sa.Column("reference_manifest_json", sa.JSON(), nullable=False),
            sa.Column("driving_audio_path", sa.String(500), nullable=True),
            sa.Column("driving_audio_sha256", sa.String(64), nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'QUEUED'")),
            sa.Column("state_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("attempt_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("provider_job_id", sa.String(128), nullable=True),
            sa.Column("prompt_graph_sha256", sa.String(64), nullable=True),
            sa.Column("workflow_recipe_sha256", sa.String(64), nullable=True),
            sa.Column("raw_video_path", sa.String(500), nullable=True),
            sa.Column("raw_video_sha256", sa.String(64), nullable=True),
            sa.Column("trimmed_video_path", sa.String(500), nullable=True),
            sa.Column("trimmed_video_sha256", sa.String(64), nullable=True),
            sa.Column("measured_frames", sa.Integer(), nullable=True),
            sa.Column("measured_width", sa.Integer(), nullable=True),
            sa.Column("measured_height", sa.Integer(), nullable=True),
            sa.Column("measured_fps", sa.Float(), nullable=True),
            sa.Column("measured_duration_s", sa.Float(), nullable=True),
            sa.Column("elapsed_seconds", sa.Float(), nullable=True),
            sa.Column("failure_code", sa.String(64), nullable=True),
            sa.Column("failure_detail", sa.Text(), nullable=True),
            sa.Column("stale", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_mv_render_jobs_run_id", "mv_render_jobs", ["run_id"])
        op.create_index("ix_mv_render_jobs_project_id", "mv_render_jobs", ["project_id"])
        op.create_index("ix_mv_render_jobs_segment_id", "mv_render_jobs", ["segment_id"])
        op.create_index("ix_mv_render_jobs_segment_key", "mv_render_jobs", ["segment_key"])
        op.create_index("ix_mv_render_jobs_status", "mv_render_jobs", ["status"])

    if "mv_job_attempts" not in existing:
        op.create_table(
            "mv_job_attempts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("job_id", sa.String(36), sa.ForeignKey("mv_render_jobs.id", ondelete="CASCADE"), nullable=False),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("attempt_no", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("idempotency_key", sa.String(180), nullable=False, unique=True),
            sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'SUBMITTING'")),
            sa.Column("prompt_graph_sha256", sa.String(64), nullable=True),
            sa.Column("workflow_recipe_sha256", sa.String(64), nullable=True),
            sa.Column("prompt_id", sa.String(128), nullable=True),
            sa.Column("submit_intent_at", sa.DateTime(), nullable=True),
            sa.Column("submitted_at", sa.DateTime(), nullable=True),
            sa.Column("error_code", sa.String(64), nullable=True),
            sa.Column("error_detail", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_mv_job_attempts_job_id", "mv_job_attempts", ["job_id"])
        op.create_index("ix_mv_job_attempts_project_id", "mv_job_attempts", ["project_id"])

    if "mv_deliveries" not in existing:
        op.create_table(
            "mv_deliveries",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column(
                "master_id", sa.String(36), sa.ForeignKey("mv_music_masters.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column(
                "timeline_revision_id",
                sa.String(36),
                sa.ForeignKey("mv_timeline_revisions.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("version_no", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("delivery_profile", sa.String(32), nullable=False, server_default=sa.text("'stream_copy'")),
            sa.Column("upscale_enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'COMPLETED'")),
            sa.Column("selection_snapshot_json", sa.JSON(), nullable=False),
            sa.Column("video_only_path", sa.String(500), nullable=True),
            sa.Column("video_only_sha256", sa.String(64), nullable=True),
            sa.Column("output_path", sa.String(500), nullable=True),
            sa.Column("output_sha256", sa.String(64), nullable=True),
            sa.Column("output_bytes", sa.Integer(), nullable=True),
            sa.Column("container", sa.String(32), nullable=True),
            sa.Column("video_codec", sa.String(32), nullable=True),
            sa.Column("audio_codec", sa.String(32), nullable=True),
            sa.Column("audio_sample_rate", sa.Integer(), nullable=True),
            sa.Column("audio_channels", sa.Integer(), nullable=True),
            sa.Column("audio_stream_copied", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("master_sha256_before", sa.String(64), nullable=True),
            sa.Column("master_sha256_after", sa.String(64), nullable=True),
            sa.Column("pcm_verified", sa.Boolean(), nullable=True),
            sa.Column("expected_video_frames", sa.Integer(), nullable=True),
            sa.Column("measured_video_frames", sa.Integer(), nullable=True),
            sa.Column("measured_video_duration_s", sa.Float(), nullable=True),
            sa.Column("measured_audio_duration_s", sa.Float(), nullable=True),
            sa.Column("duration_delta_s", sa.Float(), nullable=True),
            sa.Column("evidence_json", sa.JSON(), nullable=False),
            sa.Column("error_code", sa.String(64), nullable=True),
            sa.Column("error_detail", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_mv_deliveries_project_id", "mv_deliveries", ["project_id"])


def downgrade() -> None:
    existing = _tables()
    for table in (
        "mv_deliveries",
        "mv_job_attempts",
        "mv_render_jobs",
        "mv_production_runs",
        "mv_segments",
        "mv_timeline_revisions",
        "mv_music_analyses",
        "mv_music_masters",
        "mv_projects",
    ):
        if table in existing:
            op.drop_table(table)

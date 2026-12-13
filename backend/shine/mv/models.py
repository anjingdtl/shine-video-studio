"""SQLAlchemy ORM models for Shine MV Studio V1.0 (resident inside ``shine.db``).

All MV tables hang off ``projects.id`` with ``ON DELETE CASCADE`` so existing
project deletion, backup, and migration infrastructure own a single ledger.
Historical drama projects have zero rows in these tables.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from shine.models import Base, utcnow


def _id() -> str:
    return str(uuid4())


MV_ACTIVE_RUN_STATUSES = ("QUEUED", "PENDING", "RUNNING", "PAUSE_REQUESTED", "CANCEL_REQUESTED")
#: Run statuses a Worker holds between claiming and settling one run.
MV_CLAIMED_RUN_STATUSES = ("RUNNING", "PAUSE_REQUESTED", "CANCEL_REQUESTED")
MV_IN_FLIGHT_JOB_STATUSES = ("SUBMITTING", "RUNNING")


class MVProject(Base):
    """Per-project MV Studio settings and current pointers (1:1 with ``projects`` when kind='mv')."""

    __tablename__ = "mv_projects"

    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    current_master_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    current_timeline_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    fps_num: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    fps_den: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=1344)
    height: Mapped[int] = mapped_column(Integer, nullable=False, default=768)
    max_segment_s: Mapped[float] = mapped_column(Float, nullable=False, default=8.0)
    variant_id: Mapped[str] = mapped_column(String(64), nullable=False, default="h3-ref2va-int8-convrot")
    accelerator_id: Mapped[str] = mapped_column(String(32), nullable=False, default="pdd8")
    audio_lock_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="latent_mask")
    song_language: Mapped[str] = mapped_column(String(32), nullable=False, default="Chinese")
    director_intent: Mapped[str] = mapped_column(Text, nullable=False, default="")
    lyrics_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Sparse, user-selected defaults, never the result of resolving installed files.
    lora_selection_json: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    style_snapshot_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    style_snapshot_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class MVMusicMaster(Base):
    """Immutable versioned music master uploaded by the user (source bytes never altered)."""

    __tablename__ = "mv_music_masters"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False, default="audio/wav")
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    container: Mapped[str] = mapped_column(String(64), nullable=False)
    codec: Mapped[str] = mapped_column(String(64), nullable=False)
    sample_rate: Mapped[int] = mapped_column(Integer, nullable=False)
    channels: Mapped[int] = mapped_column(Integer, nullable=False)
    bit_depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    decoded_samples: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_s: Mapped[float] = mapped_column(Float, nullable=False)
    start_time_s: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    stream_info_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (UniqueConstraint("project_id", "version_no", name="uq_mv_music_master_version"),)


class MVMusicAnalysis(Base):
    """Advisory waveform/energy/cut-point/lyrics analysis for one music master (never a gate)."""

    __tablename__ = "mv_music_analyses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    master_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_music_masters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    analyzer_name: Mapped[str] = mapped_column(String(64), nullable=False, default="ffmpeg_energy_v1")
    analyzer_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="READY")
    waveform_peaks_json: Mapped[list[float]] = mapped_column(JSON, nullable=False, default=list)
    energy_curve_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    candidate_silences_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    candidate_beats_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    candidate_sections_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    lyrics_cues_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    estimated_bpm: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_task_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    input_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    schema_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    report_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    derived_artifacts_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        Index(
            "uq_mv_analysis_source_task",
            "source_task_id",
            unique=True,
            sqlite_where=text("source_task_id IS NOT NULL"),
        ),
    )


class MVTimelineRevision(Base):
    """Single authoritative timeline mapping for one master version + rational FPS."""

    __tablename__ = "mv_timeline_revisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    master_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_music_masters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    fps_num: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    fps_den: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    total_frames: Mapped[int] = mapped_column(Integer, nullable=False)
    tail_residual_s: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    frozen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: User-adopted lyrics timing, vocal spans, and singer-to-character cast map for this revision.
    #: Null on historical revisions; machine suggestions live in ``MVMusicAnalysis.report_json``.
    music_performance_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (UniqueConstraint("project_id", "revision_no", name="uq_mv_timeline_revision_no"),)


class MVSegment(Base):
    """One contiguous music-driven segment inside a timeline revision."""

    __tablename__ = "mv_segments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    timeline_revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_timeline_revisions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    segment_key: Mapped[str] = mapped_column(String(36), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    start_sample: Mapped[int] = mapped_column(Integer, nullable=False)
    end_sample: Mapped[int] = mapped_column(Integer, nullable=False)
    start_frame: Mapped[int] = mapped_column(Integer, nullable=False)
    end_frame: Mapped[int] = mapped_column(Integer, nullable=False)
    target_frames: Mapped[int] = mapped_column(Integer, nullable=False)
    performance_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="singing")
    audio_lock_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="latent_mask")
    continuity_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="independent")
    continuity_source_segment_key: Mapped[str | None] = mapped_column(String(36), nullable=True)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    compiled_prompt_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    compiled_prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    compiler_version: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    reference_bindings_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    #: User's visual staging plan for this segment (who is on screen, who lip-syncs, who listens,
    #: and which vocalists stay off-screen). Distinct from objective audio vocal truth.
    performance_plan_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Missing key = inherit. An empty style list / motion "none" explicitly switches that channel off.
    lora_selection_json: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    locked_by_user: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active_candidate_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Production-facts hash the selection was explicitly adopted under.  A user who
    # re-adopts a historical take after editing the facts records that decision here;
    # it is never written by carry-over or by the Worker's first-candidate auto-adopt.
    selection_facts_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("timeline_revision_id", "segment_key", name="uq_mv_seg_timeline_key"),
        Index("ix_mv_segments_timeline_ord", "timeline_revision_id", "ordinal"),
    )


class MVProductionRun(Base):
    """Durable MV batch/retake production run executed by Shine's resident Worker."""

    __tablename__ = "mv_production_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    timeline_revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_timeline_revisions.id", ondelete="CASCADE"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    #: Canonical identity of the request this batch was frozen from (timeline, master, scope,
    #: segment list and seed).  A retry that names the same key but describes another request
    #: is refused instead of being answered with this batch's result.
    request_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scope_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="all")
    scope_segment_keys_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="QUEUED", index=True)
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # The business invariant itself: one project never runs two batches at once.  The
        # service decides under the database write lock; this index makes a second active row
        # impossible even for a writer that skipped that decision.
        Index(
            "uq_mv_run_active_project",
            "project_id",
            unique=True,
            sqlite_where=text(
                "status IN ('QUEUED', 'PENDING', 'RUNNING', 'PAUSE_REQUESTED', 'CANCEL_REQUESTED')"
            ),
        ),
    )


class MVRenderJob(Base):
    """Immutable frozen render request + video-only candidate output for one MV segment."""

    __tablename__ = "mv_render_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_production_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    timeline_revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_timeline_revisions.id", ondelete="CASCADE"), nullable=False
    )
    segment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_segments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    segment_key: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    segment_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)

    # Frozen timing & H3 grid window
    start_sample: Mapped[int] = mapped_column(Integer, nullable=False)
    end_sample: Mapped[int] = mapped_column(Integer, nullable=False)
    start_frame: Mapped[int] = mapped_column(Integer, nullable=False)
    end_frame: Mapped[int] = mapped_column(Integer, nullable=False)
    target_frames: Mapped[int] = mapped_column(Integer, nullable=False)
    render_frames: Mapped[int] = mapped_column(Integer, nullable=False)
    trim_start_frame: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    trim_frame_count: Mapped[int] = mapped_column(Integer, nullable=False)
    pad_audio_frames: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fps_num: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    fps_den: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=1344)
    height: Mapped[int] = mapped_column(Integer, nullable=False, default=768)

    # Frozen H3 execution contract
    performance_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="singing")
    audio_lock_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="latent_mask")
    continuity_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="independent")
    continuity_source_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    variant_id: Mapped[str] = mapped_column(String(64), nullable=False, default="h3-ref2va-int8-convrot")
    accelerator_id: Mapped[str] = mapped_column(String(32), nullable=False, default="pdd8")
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    compiler_version: Mapped[str] = mapped_column(String(64), nullable=False)
    reference_manifest_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    driving_audio_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    driving_audio_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Raw production facts (segment settings + project settings) this request was frozen
    # from.  ``prompt_text`` above is the compiled prompt, so the user's own prompt, the
    # bindings and the director intent are only recoverable from this snapshot.
    production_facts_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    # Execution state & artifacts (immutable once completed)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="QUEUED", index=True)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    provider_job_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_graph_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    workflow_recipe_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_video_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    raw_video_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trimmed_video_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    trimmed_video_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The take's own final video latent rows (ComfyUI ``SaveLatent``), written once at
    # completion.  A ``latent_hold`` continuation holds exactly these, never a re-encoding.
    tail_latent_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    tail_latent_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    measured_frames: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    measured_duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    elapsed_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Advisory measurement of the ``internal_cut`` opening cut (written once at completion).
    # It is review information only: the frozen ``trim_start_frame`` is never rewritten by it.
    seam_analysis_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class MVJobAttempt(Base):
    """Per-submission attempt ledger (submit-intent persisted before /prompt, never blind-resubmitted)."""

    __tablename__ = "mv_job_attempts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_render_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    idempotency_key: Mapped[str] = mapped_column(String(180), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="SUBMITTING")
    prompt_graph_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    workflow_recipe_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    submit_intent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class MVDelivery(Base):
    """Immutable high-fidelity MV export history with master-audio verification evidence."""

    __tablename__ = "mv_deliveries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    master_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_music_masters.id", ondelete="CASCADE"), nullable=False
    )
    timeline_revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mv_timeline_revisions.id", ondelete="CASCADE"), nullable=False
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    delivery_profile: Mapped[str] = mapped_column(String(32), nullable=False, default="lossless_mkv")
    upscale_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="COMPLETED")
    selection_snapshot_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    video_only_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    video_only_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    container: Mapped[str | None] = mapped_column(String(32), nullable=True)
    video_codec: Mapped[str | None] = mapped_column(String(32), nullable=True)
    audio_codec: Mapped[str | None] = mapped_column(String(32), nullable=True)
    audio_sample_rate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    audio_channels: Mapped[int | None] = mapped_column(Integer, nullable=True)
    audio_stream_copied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    master_sha256_before: Mapped[str | None] = mapped_column(String(64), nullable=True)
    master_sha256_after: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pcm_verified: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    expected_video_frames: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_video_frames: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_video_duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    measured_audio_duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_delta_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

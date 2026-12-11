"""Shine MV Studio V1.0 domain service — single authority for MV projects, masters,
timelines, AI/manual arrangement, production runs, candidate selection, and delivery.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shine.asset_center.models import LibraryAsset, LibraryVersion
from shine.comfy.graph_compiler import (
    INT8_VARIANT_ID,
    MV_AUDIO_LOCK_MODES,
    VARIANT_ACCELERATORS,
)
from shine.comfyops.models import ResourceLease
from shine.config import Settings
from shine.foundation.delivery_format import (
    DELIVERY_FORMAT_LOSSLESS_MKV,
    DELIVERY_FORMAT_PRORES_MOV,
)
from shine.foundation.materials import resolve_library_version_file
from shine.h3.compiler import H3PromptCompiler, PromptCompilationError
from shine.models import Asset, Project, ProjectWorkflow, utcnow
from shine.mv import (
    MV_CONTINUITY_MODES,
    MV_PERFORMANCE_MODES,
    MV_PIPELINE_KIND,
    MV_RETIRED_CONTINUITY_MESSAGE,
    MV_RETIRED_CONTINUITY_MODES,
)
from shine.mv.analysis import analyze_music_master
from shine.mv.delivery import (
    DEFAULT_MV_DELIVERY_PROFILE,
    DELIVERY_PROFILES,
    MVAssemblySegmentInput,
    concat_mv_video_segments,
    mux_mv_with_master,
)
from shine.mv.models import (
    MV_ACTIVE_RUN_STATUSES,
    MVDelivery,
    MVJobAttempt,
    MVMusicAnalysis,
    MVMusicMaster,
    MVProductionRun,
    MVProject,
    MVRenderJob,
    MVSegment,
    MVTimelineRevision,
)
from shine.mv.timeline import (
    MV_DEFAULT_CONTINUITY_MODE,
    MV_DEFAULT_MAX_SEGMENT_S,
    MV_MAX_SEGMENT_S,
    MV_MIN_SEGMENT_S,
    MVTimelineError,
    VerifiedMasterSource,
    default_segment_boundaries,
    map_boundaries_to_segments,
    mv_hold_pre_roll_frames,
    mv_pre_roll_s,
    open_verified_master,
    plan_mv_render_window,
    probe_music_master,
    slice_driving_audio,
    validate_rational_fps,
)
from shine.platform_projects import WORKFLOW_DIRECTOR7
from shine.services import add_audit

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_filename(name: str, fallback: str = "master.wav") -> str:
    base = Path(str(name or fallback)).name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    return cleaned or fallback


def _canonical_sha(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


#: Delivery refusals caused by the master no longer being what its ledger record froze.
_MV_MASTER_INTEGRITY_CODES = frozenset(
    {"MV_MASTER_FILE_MISSING", "MV_MASTER_HASH_MISMATCH", "MV_MASTER_MUTATED"}
)

#: The longest idempotency key a client may send.  The batch ledger stores the key together
#: with the project that owns it, which is what keeps two projects' identical keys apart.
_MV_IDEMPOTENCY_KEY_MAX = 64


def _begin_mv_write(db: Session) -> None:
    """Take the database's single write lock before adjudicating an MV production decision.

    Two HTTP requests are two connections, so only the ledger can serialize "is there an
    active batch?", "has this key already produced one?" and "create it now".  ``BEGIN
    IMMEDIATE`` takes that lock up front: the second request waits, then reads the committed
    answer instead of racing the first one.  Nothing here is a process-local lock.
    """
    if db.bind is None or db.bind.dialect.name != "sqlite":
        return
    raw = getattr(db.connection(), "driver_connection", None)
    if raw is not None and getattr(raw, "in_transaction", False):
        return
    # A freeze keeps the write lock while it verifies the master and slices its driving audio,
    # so a concurrent caller waits for the decision instead of failing with "database is locked".
    db.execute(text("PRAGMA busy_timeout=30000"))
    db.execute(text("BEGIN IMMEDIATE"))


def _mv_run_key(project_id: str, client_key: str) -> str:
    """The ledger's stored idempotency key, scoped to the project that owns the batch.

    The key column is unique across the whole ledger, so the project id has to be part of the
    stored value: two projects may legitimately use the same client key, and neither may ever
    see or reuse the other's batch.
    """
    return f"{project_id}:{client_key}"


def _mv_run_request_sha(
    *,
    project_id: str,
    timeline_revision_id: str,
    master_sha256: str,
    scope_kind: str,
    segment_keys: list[str],
    seed_override: int | None,
) -> str:
    """Canonical identity of one production request (never its random batch id)."""
    return _canonical_sha(
        {
            "project_id": project_id,
            "timeline_revision_id": timeline_revision_id,
            "master_sha256": master_sha256,
            "scope_kind": scope_kind,
            "segment_keys": sorted(segment_keys),
            "seed_override": seed_override,
        }
    )


def retired_continuity_segments(segs: list[MVSegment]) -> list[MVSegment]:
    """Segments of one timeline still carrying a retired MV continuation strategy.

    This is a projection over the existing ledger, not a stored state: a historical work keeps
    the mode it was frozen with, and the workbench plus the production entrance read the same
    facts to tell the user to restart it on the current engine.
    """
    return [seg for seg in segs if str(seg.continuity_mode or "") in MV_RETIRED_CONTINUITY_MODES]


def _refuse_retired_continuity(segs: list[MVSegment]) -> None:
    legacy = retired_continuity_segments(segs)
    if not legacy:
        return
    raise HTTPException(
        409,
        {
            "code": "MV_LEGACY_CONTINUITY_RETIRED",
            "message": MV_RETIRED_CONTINUITY_MESSAGE,
            "retired_modes": sorted({str(seg.continuity_mode) for seg in legacy}),
            "segment_keys": [seg.segment_key for seg in legacy],
        },
    )


#: Production facts a request is frozen from.  A change to any of them is a *version change*:
#: the take still maps to the same music, so it stays adoptable as a historical version.
#: Where it sits in the music (master / sample interval / frames) is adjudicated separately
#: as placement, and a placement mismatch makes a take unusable on this timeline.
_PRODUCTION_FACT_LABELS: dict[str, str] = {
    "prompt_text": "表演提示词",
    "reference_bindings": "参考素材",
    "performance_mode": "表演模式",
    "audio_lock_mode": "音频驱动方式",
    "continuity_mode": "接续模式",
    "continuity_source_segment_key": "接续来源",
    "seed": "固定种子",
    "width": "输出宽度",
    "height": "输出高度",
    "variant_id": "模型变体",
    "accelerator_id": "采样预设",
    "song_language": "演唱语言",
    "director_intent": "导演意图",
}


def _canonical_bindings(bindings: Any) -> list[dict[str, str]]:
    """Reference bindings as the resolver reads them, independent of key order or extra keys."""
    items: list[dict[str, str]] = []
    for raw in bindings or []:
        if not isinstance(raw, dict):
            continue
        source = str(raw.get("source") or "asset").strip().lower()
        identity = str(
            (raw.get("library_version_id") or raw.get("id") or "")
            if source == "library"
            else (raw.get("asset_id") or raw.get("id") or "")
        ).strip()
        if not identity:
            continue
        items.append(
            {
                "source": source,
                "id": identity,
                "role": str(raw.get("role") or "subject").strip().lower(),
                "name": str(raw.get("name") or raw.get("role_label") or "").strip(),
            }
        )
    return sorted(items, key=lambda item: (item["source"], item["id"], item["role"], item["name"]))


def _segment_production_facts(mv_proj: MVProject, seg: MVSegment) -> dict[str, Any]:
    """The production facts of one segment row plus the project settings its render used."""
    return {
        "prompt_text": str(seg.prompt_text or "").strip(),
        "reference_bindings": _canonical_bindings(seg.reference_bindings_json),
        "performance_mode": seg.performance_mode,
        "audio_lock_mode": seg.audio_lock_mode,
        "continuity_mode": seg.continuity_mode,
        "continuity_source_segment_key": (
            seg.continuity_source_segment_key if seg.continuity_mode != "independent" else None
        ),
        "seed": seg.seed,
        "width": mv_proj.width,
        "height": mv_proj.height,
        "variant_id": mv_proj.variant_id,
        "accelerator_id": mv_proj.accelerator_id,
        "song_language": mv_proj.song_language,
        "director_intent": str(mv_proj.director_intent or "").strip(),
    }


class _CandidateScope:
    """Everything the single candidate adjudication reads: one project, one master, one timeline.

    :meth:`verdict` is the only place that decides whether a render job may stand for a
    segment.  The workbench projection, candidate adoption, continuity source selection,
    the Worker's first-candidate adoption and delivery all call it; none re-derives the
    rules, so the workbench, production and the delivered cut can never disagree.
    """

    def __init__(
        self,
        db: Session,
        mv_proj: MVProject,
        *,
        master: MVMusicMaster | None = None,
        tl: MVTimelineRevision | None = None,
        segs: list[MVSegment] | None = None,
    ) -> None:
        self.db = db
        self.mv_proj = mv_proj
        self.master = master
        if self.master is None and mv_proj.current_master_id:
            self.master = db.get(MVMusicMaster, mv_proj.current_master_id)
        self.tl = tl
        if self.tl is None and mv_proj.current_timeline_revision_id:
            self.tl = db.get(MVTimelineRevision, mv_proj.current_timeline_revision_id)
        if segs is not None:
            self.segs = segs
        elif self.tl is not None:
            self.segs = list(
                db.scalars(
                    select(MVSegment)
                    .where(MVSegment.timeline_revision_id == self.tl.id)
                    .order_by(MVSegment.ordinal)
                ).all()
            )
        else:
            self.segs = []
        self.segs_by_key = {seg.segment_key: seg for seg in self.segs}
        self._jobs: dict[str, MVRenderJob | None] = {}
        self._master_sha: dict[str | None, str | None] = {}
        self._facts_sha: dict[str, str] = {}
        self._broken: dict[str, bool] = {}

    def invalidate(self) -> None:
        """Forget memoized verdicts after a selection or job status changed in this session."""
        self._jobs.clear()
        self._broken.clear()

    def job(self, job_id: str | None) -> MVRenderJob | None:
        if not job_id:
            return None
        if job_id not in self._jobs:
            self._jobs[job_id] = self.db.get(MVRenderJob, job_id)
        return self._jobs[job_id]

    def facts_sha(self, seg: MVSegment) -> str:
        if seg.id not in self._facts_sha:
            self._facts_sha[seg.id] = _canonical_sha(_segment_production_facts(self.mv_proj, seg))
        return self._facts_sha[seg.id]

    def _timeline_master_sha(self, timeline_revision_id: str | None) -> str | None:
        if timeline_revision_id not in self._master_sha:
            revision = self.db.get(MVTimelineRevision, timeline_revision_id) if timeline_revision_id else None
            master = self.db.get(MVMusicMaster, revision.master_id) if revision is not None else None
            self._master_sha[timeline_revision_id] = master.sha256 if master is not None else None
        return self._master_sha[timeline_revision_id]

    def placement_reasons(self, seg: MVSegment, job: MVRenderJob) -> list[str]:
        """Why this job cannot sit on this segment's place in the music (technical invalidity)."""
        reasons: list[str] = []
        if self.master is None or self.tl is None:
            return ["当前没有音乐母带或时间轴。"]
        if job.segment_key != seg.segment_key:
            reasons.append("候选不属于当前片段。")
        if self._timeline_master_sha(job.timeline_revision_id) != self.master.sha256:
            reasons.append("候选对应的是另一版音乐母带，音画映射不适用于当前母带。")
        if (job.start_sample, job.end_sample) != (seg.start_sample, seg.end_sample):
            reasons.append("候选的音乐区间与当前片段不一致。")
        if (job.start_frame, job.end_frame, job.target_frames) != (
            seg.start_frame,
            seg.end_frame,
            seg.target_frames,
        ) or (job.fps_num, job.fps_den) != (self.tl.fps_num, self.tl.fps_den):
            reasons.append("候选的帧区间与当前时间轴不一致。")
        return reasons

    def dependency_broken(self, job: MVRenderJob, _stack: set[int] | None = None) -> bool:
        """Whether the upstream take this job continued from is no longer the one in the cut.

        A continuation is derived from two facts that already exist - which upstream job it
        was rendered from, and which candidate the upstream segment has selected now - so it
        also follows a timeline edit or a restored upstream selection, not only a replacement.
        """
        if job.continuity_mode == "independent" or not job.continuity_source_job_id:
            return False
        if job.id in self._broken:
            return self._broken[job.id]
        stack = _stack if _stack is not None else set()
        if id(job) in stack:
            return True
        stack.add(id(job))
        source = self.job(job.continuity_source_job_id)
        broken = True
        if source is not None:
            upstream = self.segs_by_key.get(source.segment_key)
            if upstream is not None and upstream.active_candidate_job_id == source.id:
                broken = self.dependency_broken(source, stack)
        stack.discard(id(job))
        self._broken[job.id] = broken
        return broken

    def changed_facts(self, seg: MVSegment, job: MVRenderJob) -> list[str] | None:
        """Production facts that differ from the job's frozen request; ``None`` when unknown."""
        frozen = job.production_facts_json
        if not isinstance(frozen, dict):
            return None
        current = _segment_production_facts(self.mv_proj, seg)
        return [
            label
            for key, label in _PRODUCTION_FACT_LABELS.items()
            if key in frozen and frozen.get(key) != current[key]
        ]

    def verdict(self, seg: MVSegment, job: MVRenderJob | None) -> dict[str, Any]:
        """The single adjudication of one render job standing for one segment.

        ``current``     - may be delivered as this segment.
        ``superseded``  - still sits on the same music, but its production facts are no longer
                          the segment's (or were never frozen).  A historical artistic version:
                          adoptable by an explicit user action, never delivered by default.
        ``invalid``     - placement or continuity is broken; it cannot stand for this segment.
        ``incomplete``  - not a finished take.
        """
        if job is None:
            return {
                "status": "missing",
                "selectable": False,
                "deliverable": False,
                "placement_valid": False,
                "dependency_broken": False,
                "changed_facts": [],
                "reasons": ["当前没有选用任何候选。"],
            }
        placement = self.placement_reasons(seg, job)
        broken = self.dependency_broken(job)
        reasons = list(placement)
        if broken:
            reasons.append("本候选接续的上游版本不是上游片段当前采用的候选，接续画面已不匹配。")
        if reasons:
            return {
                "status": "invalid",
                "selectable": False,
                "deliverable": False,
                "placement_valid": not placement,
                "dependency_broken": broken,
                "changed_facts": [],
                "reasons": reasons,
            }
        if job.status != "PASSED" or not job.trimmed_video_path:
            return {
                "status": "incomplete",
                "selectable": False,
                "deliverable": False,
                "placement_valid": True,
                "dependency_broken": False,
                "changed_facts": [],
                "reasons": ["候选尚未完成渲染。"],
            }
        changed = self.changed_facts(seg, job)
        adopted = seg.active_candidate_job_id == job.id and seg.selection_facts_sha256 == self.facts_sha(seg)
        if changed == []:
            status, reasons = "current", []
        elif adopted:
            # A historical version the user explicitly re-adopted under the current facts.
            status, reasons = "current", ["已按当前制片事实明确采纳的历史艺术版本。"]
        elif changed is None:
            status, reasons = "superseded", ["该候选未冻结制片事实，无法确认与当前制片事实一致；可明确采纳，或重拍。"]
        else:
            status, reasons = (
                "superseded",
                [f"制片事实已变更（{'、'.join(changed)}），这是变更前的历史版本；可重拍，或明确采纳。"],
            )
        return {
            "status": status,
            "selectable": True,
            "deliverable": status == "current",
            "placement_valid": True,
            "dependency_broken": False,
            "changed_facts": changed or [],
            "reasons": reasons,
        }


def _refresh_continuity_stale(db: Session, scope: _CandidateScope) -> list[str]:
    """Re-materialize the persisted ``stale`` flag from the adjudication.

    Called after a selection or timeline change.  Only takes that could stand on the current
    timeline are touched; the history of other masters and intervals is left as recorded.
    Returns the jobs whose continuity just broke.
    """
    if scope.tl is None:
        return []
    scope.invalidate()
    now = utcnow()
    flipped: list[str] = []
    jobs = db.scalars(
        select(MVRenderJob).where(
            MVRenderJob.project_id == scope.mv_proj.project_id,
            MVRenderJob.continuity_source_job_id.is_not(None),
        )
    ).all()
    for job in jobs:
        seg = scope.segs_by_key.get(job.segment_key)
        if seg is None or scope.placement_reasons(seg, job):
            continue
        broken = scope.dependency_broken(job)
        if broken and not job.stale:
            job.stale = True
            job.updated_at = now
            flipped.append(job.id)
        elif not broken and job.stale:
            job.stale = False
            job.updated_at = now
    return flipped


def mv_project_root(settings: Settings, project_id: str) -> Path:
    root = (settings.data_dir / "mv" / project_id).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def safe_mv_path(settings: Settings, project_id: str, rel_or_abs: str) -> Path:
    base = mv_project_root(settings, project_id)
    candidate = Path(rel_or_abs)
    resolved = candidate.resolve() if candidate.is_absolute() else (base / candidate).resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise HTTPException(400, {"code": "MV_PATH_OUT_OF_SCOPE", "message": "MV 文件路径越界。"}) from exc
    return resolved


def require_mv_project(db: Session, project_id: str) -> tuple[Project, MVProject]:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, {"code": "MV_PROJECT_NOT_FOUND", "message": "未找到该 MV 作品。"})
    wf = db.get(ProjectWorkflow, project_id)
    kind = wf.workflow_kind if wf is not None else WORKFLOW_DIRECTOR7
    if kind != MV_PIPELINE_KIND:
        raise HTTPException(
            409,
            {
                "code": "WORKFLOW_LINE_MISMATCH",
                "message": f"该项目属于 {kind} 生产线，禁止通过 MV 接口读写。",
                "project_id": project_id,
                "workflow_kind": kind,
            },
        )
    mv_proj = db.get(MVProject, project_id)
    if mv_proj is None:
        mv_proj = MVProject(project_id=project_id)
        db.add(mv_proj)
        db.flush()
    return project, mv_proj


def create_mv_project(
    db: Session,
    *,
    title: str,
    description: str = "",
    song_language: str = "Chinese",
    width: int = 1344,
    height: int = 768,
    fps_num: int = 24,
    fps_den: int = 1,
    max_segment_s: float = MV_DEFAULT_MAX_SEGMENT_S,
    audio_lock_mode: str = "latent_mask",
) -> dict[str, Any]:
    validate_rational_fps(fps_num, fps_den)
    if not MV_MIN_SEGMENT_S <= float(max_segment_s) <= MV_MAX_SEGMENT_S:
        raise HTTPException(
            400,
            {
                "code": "MV_MAX_SEGMENT_INVALID",
                "message": f"单段上限须在 {MV_MIN_SEGMENT_S:.1f}..{MV_MAX_SEGMENT_S:.1f} 秒之间。",
            },
        )
    if audio_lock_mode not in MV_AUDIO_LOCK_MODES:
        raise HTTPException(
            400, {"code": "MV_AUDIO_LOCK_MODE_UNKNOWN", "message": f"不支持的音频锁模式：{audio_lock_mode}"}
        )
    now = utcnow()
    project = Project(
        title=title.strip(),
        description=description.strip(),
        language=song_language.strip() or "Chinese",
        created_at=now,
    )
    db.add(project)
    db.flush()
    db.add(
        ProjectWorkflow(
            project_id=project.id,
            workflow_kind=MV_PIPELINE_KIND,
            selection_revision=1,
            created_at=now,
        )
    )
    mv_proj = MVProject(
        project_id=project.id,
        fps_num=fps_num,
        fps_den=fps_den,
        width=width,
        height=height,
        max_segment_s=max_segment_s,
        variant_id=INT8_VARIANT_ID,
        accelerator_id="pdd8",
        audio_lock_mode=audio_lock_mode,
        song_language=song_language.strip() or "Chinese",
        created_at=now,
        updated_at=now,
    )
    db.add(mv_proj)
    add_audit(
        db, "local-user", "MV_PROJECT_CREATED", "project", project.id, {"title": project.title}, project_id=project.id
    )
    db.flush()
    return {
        "id": project.id,
        "title": project.title,
        "description": project.description,
        "language": project.language,
        "workflow_kind": MV_PIPELINE_KIND,
        "created_at": project.created_at.isoformat() + "Z",
    }


def update_mv_settings(
    db: Session,
    project_id: str,
    *,
    fps_num: int | None = None,
    fps_den: int | None = None,
    width: int | None = None,
    height: int | None = None,
    max_segment_s: float | None = None,
    variant_id: str | None = None,
    accelerator_id: str | None = None,
    audio_lock_mode: str | None = None,
    song_language: str | None = None,
    director_intent: str | None = None,
    lyrics_text: str | None = None,
) -> MVProject:
    project, mv_proj = require_mv_project(db, project_id)
    fps_changed = False
    if fps_num is not None or fps_den is not None:
        new_num = fps_num if fps_num is not None else mv_proj.fps_num
        new_den = fps_den if fps_den is not None else mv_proj.fps_den
        validate_rational_fps(new_num, new_den)
        if (new_num, new_den) != (mv_proj.fps_num, mv_proj.fps_den):
            mv_proj.fps_num = new_num
            mv_proj.fps_den = new_den
            fps_changed = True
    if width is not None:
        if width < 256 or width > 2048 or width % 32 != 0:
            raise HTTPException(400, {"code": "MV_RESOLUTION_INVALID", "message": "宽度须为 32 的倍数（256..2048）。"})
        mv_proj.width = width
    if height is not None:
        if height < 256 or height > 2048 or height % 32 != 0:
            raise HTTPException(400, {"code": "MV_RESOLUTION_INVALID", "message": "高度须为 32 的倍数（256..2048）。"})
        mv_proj.height = height
    if max_segment_s is not None:
        if not MV_MIN_SEGMENT_S <= float(max_segment_s) <= MV_MAX_SEGMENT_S:
            raise HTTPException(
                400,
                {
                    "code": "MV_MAX_SEGMENT_INVALID",
                    "message": f"单段上限须在 {MV_MIN_SEGMENT_S:.1f}..{MV_MAX_SEGMENT_S:.1f} 秒之间。",
                },
            )
        mv_proj.max_segment_s = float(max_segment_s)
    if variant_id is not None:
        if variant_id not in VARIANT_ACCELERATORS:
            raise HTTPException(
                400, {"code": "VARIANT_RECIPE_UNVERIFIED", "message": f"不支持的模型变体：{variant_id}"}
            )
        mv_proj.variant_id = variant_id
    if accelerator_id is not None:
        allowed_acc = VARIANT_ACCELERATORS.get(mv_proj.variant_id, ("pdd8", "native20"))
        if accelerator_id not in allowed_acc:
            raise HTTPException(
                400, {"code": "ACCELERATOR_UNKNOWN", "message": f"当前变体不支持加速预设：{accelerator_id}"}
            )
        mv_proj.accelerator_id = accelerator_id
    if audio_lock_mode is not None:
        if audio_lock_mode not in MV_AUDIO_LOCK_MODES:
            raise HTTPException(
                400, {"code": "MV_AUDIO_LOCK_MODE_UNKNOWN", "message": f"不支持的音频锁模式：{audio_lock_mode}"}
            )
        mv_proj.audio_lock_mode = audio_lock_mode
    if song_language is not None:
        mv_proj.song_language = song_language.strip() or "Chinese"
        project.language = mv_proj.song_language
    if director_intent is not None:
        mv_proj.director_intent = director_intent.strip()
    if lyrics_text is not None:
        mv_proj.lyrics_text = lyrics_text

    mv_proj.revision += 1
    mv_proj.updated_at = utcnow()

    # If FPS changed while a timeline already exists, re-project existing sample boundaries cleanly into a new revision.
    if fps_changed and mv_proj.current_master_id and mv_proj.current_timeline_revision_id:
        master = db.get(MVMusicMaster, mv_proj.current_master_id)
        old_segs = db.scalars(
            select(MVSegment)
            .where(MVSegment.timeline_revision_id == mv_proj.current_timeline_revision_id)
            .order_by(MVSegment.ordinal)
        ).all()
        if master is not None and old_segs:
            payload = [
                {
                    "segment_key": seg.segment_key,
                    "start_sample": seg.start_sample,
                    "end_sample": seg.end_sample,
                    "performance_mode": seg.performance_mode,
                    "audio_lock_mode": seg.audio_lock_mode,
                    "continuity_mode": seg.continuity_mode,
                    "continuity_source_segment_key": seg.continuity_source_segment_key,
                    "prompt_text": seg.prompt_text,
                    "reference_bindings": list(seg.reference_bindings_json or []),
                    "seed": seg.seed,
                    "locked_by_user": seg.locked_by_user,
                }
                for seg in old_segs
            ]
            _create_timeline_revision(
                db,
                mv_proj=mv_proj,
                master=master,
                segments_in=payload,
                source_kind="fps_reprojection",
                preserve_candidates=False,
            )
    db.flush()
    return mv_proj


def _resolve_binding_reference_files(
    db: Session,
    settings: Settings,
    project_id: str,
    bindings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Resolve visual reference bindings from project assets or shared Asset Center library versions."""
    resolved: list[dict[str, Any]] = []
    for raw in bindings or []:
        source = str(raw.get("source") or "asset").strip().lower()
        role = str(raw.get("role") or "subject").strip().lower()
        name = str(raw.get("name") or raw.get("role_label") or "").strip()
        if source == "library":
            ver_id = str(raw.get("library_version_id") or raw.get("id") or "").strip()
            if not ver_id:
                continue
            ver = db.get(LibraryVersion, ver_id)
            if ver is None:
                raise HTTPException(404, {"code": "MV_REFERENCE_NOT_FOUND", "message": f"素材中心版本不存在：{ver_id}"})
            lib_asset = db.get(LibraryAsset, ver.asset_id)
            path, ct, sha = resolve_library_version_file(db, settings, ver_id, expected_sha256=ver.sha256)
            family = "video" if ct.startswith("video/") else "image"
            resolved.append(
                {
                    "source": "library",
                    "library_version_id": ver.id,
                    "asset_id": ver.asset_id,
                    "family": family,
                    "role": role,
                    "name": name or (lib_asset.title if lib_asset else ver.filename),
                    "filename": ver.filename,
                    "content_type": ct,
                    "sha256": sha,
                    "path": str(path),
                }
            )
        else:
            asset_id = str(raw.get("asset_id") or raw.get("id") or "").strip()
            if not asset_id:
                continue
            asset = db.get(Asset, asset_id)
            if asset is None or asset.project_id != project_id:
                raise HTTPException(404, {"code": "MV_REFERENCE_NOT_FOUND", "message": f"项目素材不存在：{asset_id}"})
            asset_path = (settings.data_dir / asset.storage_path).resolve()
            if not asset_path.is_file():
                # Fallback inside mv_project_root
                alt = (mv_project_root(settings, project_id) / asset.storage_path).resolve()
                asset_path = alt if alt.is_file() else asset_path
            if not asset_path.is_file():
                raise HTTPException(
                    404, {"code": "REFERENCE_FILE_MISSING", "message": f"参考素材文件缺失：{asset.filename}"}
                )
            family = (
                "video"
                if str(asset.kind).lower() == "video" or str(asset.content_type).startswith("video/")
                else "image"
            )
            resolved.append(
                {
                    "source": "asset",
                    "asset_id": asset.id,
                    "family": family,
                    "role": role,
                    "name": name or asset.role or asset.filename,
                    "filename": asset.filename,
                    "content_type": asset.content_type,
                    "sha256": asset.sha256,
                    "path": str(asset_path),
                }
            )
    return resolved


def upload_mv_reference_asset(
    db: Session,
    settings: Settings,
    project_id: str,
    *,
    filename: str,
    raw_bytes: bytes,
    content_type: str,
    role: str = "subject",
    name: str = "",
) -> dict[str, Any]:
    """Upload a visual image or video reference directly into the MV project."""
    require_mv_project(db, project_id)
    if not raw_bytes:
        raise HTTPException(400, {"code": "MV_UPLOAD_EMPTY", "message": "上传文件为空。"})
    ct = str(content_type or "application/octet-stream").lower()
    ext = Path(filename).suffix.lower()
    if ct.startswith("video/") or ext in {".mp4", ".mov", ".mkv", ".webm"}:
        kind = "video"
        if not ct.startswith("video/"):
            ct = "video/mp4"
    elif ct.startswith("image/") or ext in {".png", ".jpg", ".jpeg", ".webp"}:
        kind = "image"
        if not ct.startswith("image/"):
            ct = "image/png"
    else:
        raise HTTPException(
            400,
            {"code": "MV_REFERENCE_TYPE_UNSUPPORTED", "message": f"仅支持图片或视频参考素材，收到 {content_type}。"},
        )

    sha = hashlib.sha256(raw_bytes).hexdigest()
    safe_name = _safe_filename(filename, f"ref{ext or '.png'}")
    rel_dir = Path("mv") / project_id / "references"
    target_dir = (settings.data_dir / rel_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{sha[:12]}_{safe_name}"
    target_path = target_dir / stored_name
    if not target_path.exists():
        tmp = target_path.with_suffix(".tmp")
        tmp.write_bytes(raw_bytes)
        tmp.replace(target_path)

    now = utcnow()
    asset = Asset(
        project_id=project_id,
        filename=safe_name,
        kind=kind,
        content_type=ct,
        storage_path=(rel_dir / stored_name).as_posix(),
        sha256=sha,
        byte_size=len(raw_bytes),
        role=role,
        tags=[name.strip()] if name.strip() else [role],
        approved=True,
        locked=True,
        approved_at=now,
        locked_at=now,
        created_at=now,
    )
    db.add(asset)
    db.flush()
    add_audit(
        db,
        "local-user",
        "MV_REFERENCE_UPLOADED",
        "asset",
        asset.id,
        {"filename": safe_name, "kind": kind, "role": role, "sha256": sha},
        project_id=project_id,
    )
    db.flush()
    return {
        "id": asset.id,
        "asset_id": asset.id,
        "source": "asset",
        "filename": asset.filename,
        "kind": asset.kind,
        "family": kind,
        "role": asset.role,
        "name": name.strip() or asset.filename,
        "content_type": asset.content_type,
        "sha256": asset.sha256,
        "byte_size": asset.byte_size,
        "media_url": f"/api/v1/mv/projects/{project_id}/references/{asset.id}/media",
    }


def _create_timeline_revision(
    db: Session,
    *,
    mv_proj: MVProject,
    master: MVMusicMaster,
    segments_in: list[dict[str, Any]],
    source_kind: str,
    preserve_candidates: bool = True,
) -> tuple[MVTimelineRevision, list[MVSegment]]:
    if not segments_in:
        raise MVTimelineError("MV_SEGMENTS_EMPTY", "时间轴至少需要 1 个片段。")
    boundaries = [int(segments_in[0]["start_sample"])]
    for seg in segments_in:
        s, e = int(seg["start_sample"]), int(seg["end_sample"])
        if s != boundaries[-1]:
            raise MVTimelineError(
                "MV_TIMELINE_NOT_CONTIGUOUS",
                f"相邻片段不连续：期望起点 {boundaries[-1]}，收到 {s}。",
            )
        boundaries.append(e)

    spans, total_frames, tail_res = map_boundaries_to_segments(
        boundaries,
        decoded_samples=master.decoded_samples,
        sample_rate=master.sample_rate,
        fps_num=mv_proj.fps_num,
        fps_den=mv_proj.fps_den,
    )
    # Validate H3 window legality for every segment right at timeline save time
    for span, raw in zip(spans, segments_in, strict=True):
        cm = str(raw.get("continuity_mode") or "independent").strip().lower()
        pre_s = mv_pre_roll_s(cm, fps_num=mv_proj.fps_num, fps_den=mv_proj.fps_den) if span.ordinal > 1 else 0.0
        plan_mv_render_window(
            span.target_frames,
            fps_num=mv_proj.fps_num,
            fps_den=mv_proj.fps_den,
            max_segment_s=mv_proj.max_segment_s,
            pre_roll_s=pre_s,
        )

    old_by_key: dict[str, MVSegment] = {}
    if preserve_candidates and mv_proj.current_timeline_revision_id:
        for old in db.scalars(
            select(MVSegment).where(MVSegment.timeline_revision_id == mv_proj.current_timeline_revision_id)
        ).all():
            old_by_key[old.segment_key] = old

    max_rev = (
        db.scalar(
            select(func.coalesce(func.max(MVTimelineRevision.revision_no), 0)).where(
                MVTimelineRevision.project_id == mv_proj.project_id
            )
        )
        or 0
    )
    now = utcnow()
    tl = MVTimelineRevision(
        project_id=mv_proj.project_id,
        master_id=master.id,
        revision_no=int(max_rev) + 1,
        fps_num=mv_proj.fps_num,
        fps_den=mv_proj.fps_den,
        total_frames=total_frames,
        tail_residual_s=tail_res,
        source_kind=source_kind,
        frozen=False,
        created_at=now,
    )
    db.add(tl)
    db.flush()
    # Placement-only view of the revision being written; the segments list is still empty here.
    scope = _CandidateScope(db, mv_proj, master=master, tl=tl, segs=[])

    created_segs: list[MVSegment] = []
    seen_keys: set[str] = set()
    for span, raw in zip(spans, segments_in, strict=True):
        seg_key = str(raw.get("segment_key") or f"seg-{uuid4().hex[:8]}").strip()
        if seg_key in seen_keys:
            seg_key = f"seg-{uuid4().hex[:8]}"
        seen_keys.add(seg_key)

        perf_mode = str(raw.get("performance_mode") or "singing").strip().lower()
        if perf_mode not in MV_PERFORMANCE_MODES:
            raise MVTimelineError("MV_PERFORMANCE_MODE_INVALID", f"不支持的表演模式：{perf_mode}")
        lock_mode = (
            str(raw.get("audio_lock_mode") or ("none" if perf_mode == "plate" else mv_proj.audio_lock_mode))
            .strip()
            .lower()
        )
        if lock_mode not in MV_AUDIO_LOCK_MODES:
            raise MVTimelineError("MV_AUDIO_LOCK_MODE_UNKNOWN", f"不支持的音频锁模式：{lock_mode}")
        cont_mode = str(raw.get("continuity_mode") or "independent").strip().lower()
        if cont_mode in MV_RETIRED_CONTINUITY_MODES:
            # Never accepted into a new production request; a historical work keeps its frozen
            # rows untouched and is told to restart on the current engine.
            raise MVTimelineError("MV_CONTINUITY_RETIRED", MV_RETIRED_CONTINUITY_MESSAGE)
        if cont_mode not in MV_CONTINUITY_MODES:
            raise MVTimelineError("MV_CONTINUITY_MODE_INVALID", f"不支持的接续模式：{cont_mode}")
        if span.ordinal == 1 and cont_mode != "independent":
            cont_mode = "independent"

        cont_src = raw.get("continuity_source_segment_key")
        if cont_mode == "independent":
            cont_src = None
        elif not cont_src and span.ordinal > 1:
            cont_src = created_segs[-1].segment_key

        old_seg = old_by_key.get(seg_key)

        seg = MVSegment(
            project_id=mv_proj.project_id,
            timeline_revision_id=tl.id,
            segment_key=seg_key,
            ordinal=span.ordinal,
            start_sample=span.start_sample,
            end_sample=span.end_sample,
            start_frame=span.start_frame,
            end_frame=span.end_frame,
            target_frames=span.target_frames,
            performance_mode=perf_mode,
            audio_lock_mode=lock_mode,
            continuity_mode=cont_mode,
            continuity_source_segment_key=cont_src,
            prompt_text=str(raw.get("prompt_text") or "").strip(),
            reference_bindings_json=list(raw.get("reference_bindings") or []),
            seed=int(raw["seed"]) if raw.get("seed") is not None and str(raw.get("seed")).strip() != "" else None,
            locked_by_user=bool(raw.get("locked_by_user", False)),
            revision=(old_seg.revision + 1) if old_seg is not None else 1,
            created_at=now,
            updated_at=now,
        )
        # The selected take survives a revision only while it still sits on this exact place
        # of the same master.  Whether its production facts are still current is adjudicated
        # on every read, so a selection is neither lost here nor certified here.
        if preserve_candidates and old_seg is not None and old_seg.active_candidate_job_id:
            selected = db.get(MVRenderJob, old_seg.active_candidate_job_id)
            if (
                selected is not None
                and selected.status == "PASSED"
                and not scope.placement_reasons(seg, selected)
            ):
                seg.active_candidate_job_id = selected.id
        db.add(seg)
        created_segs.append(seg)

    mv_proj.current_timeline_revision_id = tl.id
    mv_proj.revision += 1
    mv_proj.updated_at = now
    db.flush()
    if preserve_candidates:
        _refresh_continuity_stale(db, _CandidateScope(db, mv_proj, master=master, tl=tl, segs=created_segs))
    return tl, created_segs


def import_music_master(
    db: Session,
    settings: Settings,
    project_id: str,
    *,
    filename: str,
    raw_bytes: bytes,
    content_type: str = "audio/wav",
) -> dict[str, Any]:
    """Import an immutable user music master, run advisory analysis, and initialize timeline."""
    _, mv_proj = require_mv_project(db, project_id)
    if not raw_bytes:
        raise HTTPException(400, {"code": "MV_MASTER_EMPTY", "message": "上传的歌曲文件为空。"})

    next_ver = (
        db.scalar(
            select(func.coalesce(func.max(MVMusicMaster.version_no), 0)).where(MVMusicMaster.project_id == project_id)
        )
        or 0
    ) + 1
    safe_name = _safe_filename(filename, "song.wav")
    rel_path = Path("mv") / project_id / "masters" / f"v{next_ver}_{safe_name}"
    abs_path = (settings.data_dir / rel_path).resolve()
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = abs_path.with_suffix(abs_path.suffix + ".tmp")
    tmp.write_bytes(raw_bytes)
    tmp.replace(abs_path)

    try:
        probed = probe_music_master(
            abs_path,
            ffprobe_path=settings.ffprobe_path,
            ffmpeg_path=settings.ffmpeg_path,
        )
    except MVTimelineError as exc:
        abs_path.unlink(missing_ok=True)
        raise HTTPException(400, {"code": exc.code, "message": exc.message, "details": exc.details}) from exc

    now = utcnow()
    # Mark previous masters non-current without mutating or deleting them
    for prev in db.scalars(
        select(MVMusicMaster).where(MVMusicMaster.project_id == project_id, MVMusicMaster.is_current.is_(True))
    ).all():
        prev.is_current = False

    asset = Asset(
        project_id=project_id,
        filename=safe_name,
        kind="audio",
        content_type=content_type or "audio/wav",
        storage_path=rel_path.as_posix(),
        sha256=probed.sha256,
        byte_size=probed.byte_size,
        role="mv_music_master",
        tags=["mv_music_master", f"v{next_ver}"],
        duration_s=probed.duration_s,
        approved=True,
        locked=True,
        approved_at=now,
        locked_at=now,
        created_at=now,
    )
    db.add(asset)
    db.flush()

    master = MVMusicMaster(
        project_id=project_id,
        asset_id=asset.id,
        version_no=next_ver,
        filename=safe_name,
        content_type=content_type or "audio/wav",
        storage_path=rel_path.as_posix(),
        sha256=probed.sha256,
        byte_size=probed.byte_size,
        container=probed.container,
        codec=probed.codec,
        sample_rate=probed.sample_rate,
        channels=probed.channels,
        bit_depth=probed.bit_depth,
        decoded_samples=probed.decoded_samples,
        duration_s=probed.duration_s,
        start_time_s=probed.start_time_s,
        stream_info_json=probed.stream_info,
        is_current=True,
        created_at=now,
    )
    db.add(master)
    db.flush()
    mv_proj.current_master_id = master.id
    mv_proj.updated_at = now

    # Run advisory analysis — failure NEVER blocks import or manual editing
    analysis_status = "READY"
    analysis_error: str | None = None
    try:
        res = analyze_music_master(
            abs_path,
            sample_rate=probed.sample_rate,
            decoded_samples=probed.decoded_samples,
            lyrics_text=mv_proj.lyrics_text,
            ffmpeg_path=settings.ffmpeg_path,
        )
        analysis = MVMusicAnalysis(
            project_id=project_id,
            master_id=master.id,
            analyzer_name=res.analyzer_name,
            analyzer_version=res.analyzer_version,
            status=analysis_status,
            waveform_peaks_json=res.waveform_peaks,
            energy_curve_json=res.energy_curve,
            candidate_silences_json=res.candidate_silences,
            candidate_beats_json=res.candidate_beats,
            candidate_sections_json=res.candidate_sections,
            lyrics_cues_json=res.lyrics_cues,
            estimated_bpm=res.estimated_bpm,
            created_at=now,
        )
        cut_samples = [c["sample"] for c in res.candidate_silences]
    except Exception as exc:  # noqa: BLE001 - analysis is strictly advisory
        analysis_status = "FAILED"
        analysis_error = str(exc)[:400]
        analysis = MVMusicAnalysis(
            project_id=project_id,
            master_id=master.id,
            status=analysis_status,
            error_detail=analysis_error,
            created_at=now,
        )
        cut_samples = []
    db.add(analysis)

    # Create initial full-coverage timeline revision
    boundaries = default_segment_boundaries(
        probed.decoded_samples,
        probed.sample_rate,
        max_segment_s=mv_proj.max_segment_s,
        fps_num=mv_proj.fps_num,
        fps_den=mv_proj.fps_den,
        candidate_cut_samples=cut_samples,
    )
    default_segs = [
        {
            "segment_key": f"seg-{idx + 1:02d}",
            "start_sample": boundaries[idx],
            "end_sample": boundaries[idx + 1],
            "performance_mode": "singing",
            "audio_lock_mode": mv_proj.audio_lock_mode,
            "continuity_mode": "independent" if idx == 0 else MV_DEFAULT_CONTINUITY_MODE,
            "continuity_source_segment_key": None if idx == 0 else f"seg-{idx:02d}",
            "prompt_text": "",
            "reference_bindings": [],
        }
        for idx in range(len(boundaries) - 1)
    ]
    tl, segs = _create_timeline_revision(
        db,
        mv_proj=mv_proj,
        master=master,
        segments_in=default_segs,
        source_kind="initial_import",
        preserve_candidates=False,
    )
    add_audit(
        db,
        "local-user",
        "MV_MASTER_IMPORTED",
        "mv_music_master",
        master.id,
        {
            "version_no": master.version_no,
            "sha256": master.sha256,
            "duration_s": round(master.duration_s, 3),
            "segments": len(segs),
        },
        project_id=project_id,
    )
    db.flush()
    return {
        "master_id": master.id,
        "version_no": master.version_no,
        "timeline_revision_id": tl.id,
        "timeline_revision_no": tl.revision_no,
        "segment_count": len(segs),
        "analysis_status": analysis_status,
    }


def save_timeline_segments(
    db: Session,
    project_id: str,
    *,
    expected_revision_no: int | None,
    segments_in: list[dict[str, Any]],
    source_kind: str = "manual_edit",
) -> dict[str, Any]:
    """Save an edited full-coverage MV timeline with optimistic revision concurrency."""
    _, mv_proj = require_mv_project(db, project_id)
    if not mv_proj.current_master_id:
        raise HTTPException(409, {"code": "MV_MASTER_REQUIRED", "message": "请先导入原始音乐母带。"})
    master = db.get(MVMusicMaster, mv_proj.current_master_id)
    if master is None:
        raise HTTPException(404, {"code": "MV_MASTER_NOT_FOUND", "message": "当前音乐母带记录缺失。"})
    cur_tl = (
        db.get(MVTimelineRevision, mv_proj.current_timeline_revision_id)
        if mv_proj.current_timeline_revision_id
        else None
    )
    if expected_revision_no is not None and cur_tl is not None and cur_tl.revision_no != expected_revision_no:
        raise HTTPException(
            409,
            {
                "code": "MV_TIMELINE_REVISION_CONFLICT",
                "message": (
                    f"时间轴版本已更新（当前 v{cur_tl.revision_no}，"
                    f"请求基于 v{expected_revision_no}），请刷新后重试。"
                ),
                "current_revision_no": cur_tl.revision_no,
            },
        )
    try:
        tl, segs = _create_timeline_revision(
            db,
            mv_proj=mv_proj,
            master=master,
            segments_in=segments_in,
            source_kind=source_kind,
            preserve_candidates=True,
        )
    except MVTimelineError as exc:
        raise HTTPException(400, {"code": exc.code, "message": exc.message, "details": exc.details}) from exc
    add_audit(
        db,
        "local-user",
        "MV_TIMELINE_SAVED",
        "mv_timeline_revision",
        tl.id,
        {"revision_no": tl.revision_no, "source_kind": source_kind, "segments": len(segs)},
        project_id=project_id,
    )
    return {
        "timeline_revision_id": tl.id,
        "revision_no": tl.revision_no,
        "total_frames": tl.total_frames,
        "tail_residual_s": tl.tail_residual_s,
        "segment_count": len(segs),
    }


def propose_mv_arrangement(
    db: Session,
    settings: Settings,
    project_id: str,
    *,
    director_intent: str | None = None,
    use_llm: bool = True,
    llm_profile_id: str | None = None,
) -> dict[str, Any]:
    """Generate an advisory MV arrangement proposal (never overwrites user-locked segments).

    Uses configured LLM (text/analysis summary only — NEVER sends audio bytes) when
    available, and always falls back cleanly to deterministic local music structure
    + energy-dip arrangement if LLM is absent or fails.
    """
    _, mv_proj = require_mv_project(db, project_id)
    if not mv_proj.current_master_id:
        raise HTTPException(409, {"code": "MV_MASTER_REQUIRED", "message": "请先导入原始音乐母带。"})
    master = db.get(MVMusicMaster, mv_proj.current_master_id)
    assert master is not None
    intent = (director_intent if director_intent is not None else mv_proj.director_intent).strip()

    analysis = db.scalar(
        select(MVMusicAnalysis)
        .where(MVMusicAnalysis.master_id == master.id)
        .order_by(MVMusicAnalysis.created_at.desc())
        .limit(1)
    )
    cut_samples = [c["sample"] for c in (analysis.candidate_silences_json or [])] if analysis else []
    boundaries = default_segment_boundaries(
        master.decoded_samples,
        master.sample_rate,
        max_segment_s=mv_proj.max_segment_s,
        fps_num=mv_proj.fps_num,
        fps_den=mv_proj.fps_den,
        candidate_cut_samples=cut_samples,
    )
    spans, total_frames, _ = map_boundaries_to_segments(
        boundaries,
        decoded_samples=master.decoded_samples,
        sample_rate=master.sample_rate,
        fps_num=mv_proj.fps_num,
        fps_den=mv_proj.fps_den,
    )

    # Default local references (first uploaded image asset if any)
    project_refs = db.scalars(
        select(Asset)
        .where(Asset.project_id == project_id, Asset.kind.in_(("image", "video")))
        .order_by(Asset.created_at)
    ).all()
    default_bindings = (
        [
            {
                "source": "asset",
                "asset_id": project_refs[0].id,
                "role": project_refs[0].role or "subject",
                "name": project_refs[0].filename,
            }
        ]
        if project_refs
        else []
    )

    # Optional LLM prompt enrichment (text + timestamps only, never audio bytes)
    llm_prompts: list[dict[str, str]] = []
    llm_used = False
    llm_note = "local_fallback"
    if use_llm:
        try:
            from shine.platform_projects import (
                complete_platform_llm_json,
                list_platform_llm_profiles,
                resolve_platform_llm_connection,
            )

            profiles = list_platform_llm_profiles(db, settings)
            chosen_id = llm_profile_id or (profiles[0]["id"] if profiles else None)
            if chosen_id:
                conn = resolve_platform_llm_connection(db, settings, chosen_id, remote_consent=True)
                sys_prompt = (
                    "You are a concise Music Video Director for MiniMax-H3 Ref2VA. "
                    "Given segment time ranges and the user's creative intent, return JSON: "
                    '{"segments": [{"ordinal": 1, "performance_mode": "singing|dance|narrative|plate", '
                    '"prompt_text": "natural English cinematic performance & camera prompt using <Picture 1>"}]}. '
                    "Keep prompts vivid, natural, and free of mechanical frame-by-frame commands."
                )
                seg_desc = [
                    {
                        "ordinal": sp.ordinal,
                        "start_s": round(sp.start_seconds(master.sample_rate), 2),
                        "end_s": round(sp.end_seconds(master.sample_rate), 2),
                    }
                    for sp in spans
                ]
                user_msg = json.dumps(
                    {
                        "director_intent": intent or "Cinematic atmospheric music video",
                        "song_duration_s": round(master.duration_s, 2),
                        "estimated_bpm": analysis.estimated_bpm if analysis else None,
                        "lyrics_excerpt": (mv_proj.lyrics_text or "")[:1200],
                        "segments": seg_desc,
                    },
                    ensure_ascii=False,
                )
                parsed = complete_platform_llm_json(conn, sys_prompt, user_msg)
                if isinstance(parsed, dict) and isinstance(parsed.get("segments"), list):
                    llm_prompts = [s for s in parsed["segments"] if isinstance(s, dict)]
                    llm_used = bool(llm_prompts)
                    llm_note = f"llm:{conn.get('model') or chosen_id}"
        except Exception as exc:  # noqa: BLE001 - never block arrangement on LLM failure
            llm_note = f"llm_fallback:{type(exc).__name__}"

    camera_cycle = [
        "medium close-up, slow cinematic dolly-in with warm backlight and natural emotional phrasing",
        "waist-up medium shot, gentle arc tracking camera with expressive hand gesture and rhythmic sway",
        "cinematic three-quarter framing, smooth slow pull-back revealing atmospheric stage light",
        "intimate close-up, subtle handheld film breathing with dramatic rim light",
    ]
    proposal_segments: list[dict[str, Any]] = []
    for idx, sp in enumerate(spans):
        llm_item = llm_prompts[idx] if idx < len(llm_prompts) else {}
        perf = str(llm_item.get("performance_mode") or "singing").strip().lower()
        if perf not in MV_PERFORMANCE_MODES:
            perf = "singing"
        prompt_text = str(llm_item.get("prompt_text") or "").strip()
        if not prompt_text:
            base_cam = camera_cycle[idx % len(camera_cycle)]
            mood = f" Mood: {intent}." if intent else ""
            if perf == "singing":
                prompt_text = f"<Picture 1> sings expressively in sync with the music, {base_cam}.{mood}"
            elif perf == "dance":
                prompt_text = f"<Picture 1> dances naturally to the beat, {base_cam}.{mood}"
            elif perf == "plate":
                prompt_text = f"Atmospheric scenic visual from <Picture 1>, slow cinematic camera drift.{mood}"
            else:
                prompt_text = f"<Picture 1> performs an evocative music video narrative moment, {base_cam}.{mood}"
        proposal_segments.append(
            {
                "segment_key": f"seg-{sp.ordinal:02d}",
                "ordinal": sp.ordinal,
                "start_sample": sp.start_sample,
                "end_sample": sp.end_sample,
                "start_frame": sp.start_frame,
                "end_frame": sp.end_frame,
                "target_frames": sp.target_frames,
                "performance_mode": perf,
                "audio_lock_mode": "none" if perf == "plate" else mv_proj.audio_lock_mode,
                "continuity_mode": "independent" if idx == 0 else MV_DEFAULT_CONTINUITY_MODE,
                "continuity_source_segment_key": None if idx == 0 else f"seg-{sp.ordinal - 1:02d}",
                "prompt_text": prompt_text,
                "reference_bindings": default_bindings,
                "locked_by_user": False,
            }
        )

    return {
        "master_id": master.id,
        "total_frames": total_frames,
        "llm_used": llm_used,
        "source": llm_note,
        "segments": proposal_segments,
    }


def apply_mv_arrangement_proposal(
    db: Session,
    project_id: str,
    *,
    proposal_segments: list[dict[str, Any]],
    expected_revision_no: int | None = None,
) -> dict[str, Any]:
    """Apply an arrangement proposal while strictly preserving any user-locked segments."""
    _, mv_proj = require_mv_project(db, project_id)
    cur_segs: list[MVSegment] = []
    if mv_proj.current_timeline_revision_id:
        cur_segs = db.scalars(
            select(MVSegment)
            .where(MVSegment.timeline_revision_id == mv_proj.current_timeline_revision_id)
            .order_by(MVSegment.ordinal)
        ).all()

    locked_by_key = {s.segment_key: s for s in cur_segs if s.locked_by_user}
    merged: list[dict[str, Any]] = []
    for item in proposal_segments:
        key = str(item.get("segment_key") or "")
        locked = locked_by_key.get(key)
        if (
            locked is not None
            and locked.start_sample == int(item["start_sample"])
            and locked.end_sample == int(item["end_sample"])
        ):
            merged.append(
                {
                    "segment_key": locked.segment_key,
                    "start_sample": locked.start_sample,
                    "end_sample": locked.end_sample,
                    "performance_mode": locked.performance_mode,
                    "audio_lock_mode": locked.audio_lock_mode,
                    "continuity_mode": locked.continuity_mode,
                    "continuity_source_segment_key": locked.continuity_source_segment_key,
                    "prompt_text": locked.prompt_text,
                    "reference_bindings": list(locked.reference_bindings_json or []),
                    "seed": locked.seed,
                    "locked_by_user": True,
                }
            )
        else:
            merged.append(item)

    return save_timeline_segments(
        db,
        project_id,
        expected_revision_no=expected_revision_no,
        segments_in=merged,
        source_kind="ai_proposal_applied",
    )


def _hold_upstream_pad(
    db: Session,
    seg: MVSegment,
    seg_by_key: dict[str, MVSegment],
    queued_job_by_key: dict[str, str],
    planned_pad_by_job: dict[str, int],
    scope: _CandidateScope,
) -> int | None:
    """Grid padding of the take a ``latent_hold`` segment continues from.

    It is the take queued earlier in this run (its plan is known) or the upstream segment's
    selected candidate (recorded on its row).  ``None`` means there is no such take; the
    continuity checks below refuse that case by name.
    """
    key = seg.continuity_source_segment_key
    if not key:
        return None
    if key in queued_job_by_key:
        return planned_pad_by_job.get(queued_job_by_key[key])
    src_seg = seg_by_key.get(key)
    src_job = scope.job(src_seg.active_candidate_job_id) if src_seg is not None else None
    return int(src_job.pad_audio_frames) if src_job is not None else None


def start_mv_production_run(
    db: Session,
    settings: Settings,
    project_id: str,
    *,
    scope_kind: str = "all",
    segment_keys: list[str] | None = None,
    seed_override: int | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Freeze timeline & per-segment render requests, slice driving audio, and queue one MVProductionRun.

    This is the only business entrance that creates an MV batch, and it decides everything a
    batch needs under one database write transaction: whether the key already produced a batch,
    whether this project already has an active one, that the timeline is what the request says,
    and that the master on disk is still the imported master.  Two concurrent callers therefore
    cannot both pass the check - the second one reads the first one's committed result.
    """
    _begin_mv_write(db)
    _, mv_proj = require_mv_project(db, project_id)
    if not mv_proj.current_master_id or not mv_proj.current_timeline_revision_id:
        raise HTTPException(409, {"code": "MV_TIMELINE_REQUIRED", "message": "请先导入歌曲并确认时间轴排片。"})

    client_key = str(idempotency_key).strip() if idempotency_key else ""
    if len(client_key) > _MV_IDEMPOTENCY_KEY_MAX:
        raise HTTPException(
            400,
            {
                "code": "MV_IDEMPOTENCY_KEY_INVALID",
                "message": f"幂等键最长 {_MV_IDEMPOTENCY_KEY_MAX} 个字符，当前 {len(client_key)} 个。",
            },
        )

    master = db.get(MVMusicMaster, mv_proj.current_master_id)
    tl = db.get(MVTimelineRevision, mv_proj.current_timeline_revision_id)
    assert master is not None and tl is not None
    master_abs = (settings.data_dir / master.storage_path).resolve()

    all_segs = list(
        db.scalars(
            select(MVSegment).where(MVSegment.timeline_revision_id == tl.id).order_by(MVSegment.ordinal)
        ).all()
    )
    if not all_segs:
        raise HTTPException(409, {"code": "MV_SEGMENTS_EMPTY", "message": "时间轴没有任何片段。"})

    if scope_kind == "segments" and segment_keys:
        wanted = set(segment_keys)
        target_segs = [s for s in all_segs if s.segment_key in wanted]
        if not target_segs:
            raise HTTPException(400, {"code": "MV_SEGMENTS_NOT_FOUND", "message": "未匹配到指定的重拍片段。"})
    else:
        target_segs = list(all_segs)
        scope_kind = "all"

    # A work still carrying a retired continuation strategy is never produced again; the same
    # message the workbench shows is the refusal here.
    _refuse_retired_continuity(all_segs)

    request_sha = _mv_run_request_sha(
        project_id=project_id,
        timeline_revision_id=tl.id,
        master_sha256=master.sha256,
        scope_kind=scope_kind,
        segment_keys=[s.segment_key for s in target_segs],
        seed_override=seed_override,
    )
    if client_key:
        existing_run = db.scalar(
            select(MVProductionRun).where(
                MVProductionRun.project_id == project_id,
                MVProductionRun.idempotency_key == _mv_run_key(project_id, client_key),
            )
        )
        if existing_run is not None:
            if existing_run.request_sha256 != request_sha:
                raise HTTPException(
                    409,
                    {
                        "code": "MV_IDEMPOTENCY_KEY_REUSED",
                        "message": (
                            "该幂等键已经用于另一次生产请求（时间轴、母带、范围、片段或种子不同），"
                            "不会复用旧批次；请换一个幂等键后重新发起。"
                        ),
                        "run_id": existing_run.id,
                    },
                )
            return {
                "run_id": existing_run.id,
                "status": existing_run.status,
                "job_ids": [
                    job.id
                    for job in db.scalars(
                        select(MVRenderJob)
                        .where(MVRenderJob.run_id == existing_run.id)
                        .order_by(MVRenderJob.ordinal)
                    ).all()
                ],
                "reused": True,
            }

    active_run = db.scalar(
        select(MVProductionRun)
        .where(MVProductionRun.project_id == project_id, MVProductionRun.status.in_(MV_ACTIVE_RUN_STATUSES))
        .limit(1)
    )
    if active_run is not None:
        raise HTTPException(
            409,
            {
                "code": "MV_RUN_ALREADY_ACTIVE",
                "message": "当前 MV 已有正在执行或排队的生产批次，请先等待完成或暂停/取消。",
                "run_id": active_run.id,
            },
        )

    # The master is verified once for the whole batch, before any GPU time is spent: every
    # slice below is cut from these very bytes, so a file replaced, rewritten or deleted after
    # this point cannot change what the batch submits to H3.
    run_idem = _mv_run_key(project_id, client_key) if client_key else f"mv-run:{project_id}:{uuid4().hex[:10]}"
    now = utcnow()
    staging_dir = mv_project_root(settings, project_id) / "driving_audio" / f"stage-{uuid4().hex[:12]}"
    master_source: VerifiedMasterSource | None = None
    try:
        master_source = open_verified_master(
            master_abs,
            expected_sha256=master.sha256,
            expected_byte_size=master.byte_size,
            staging_path=staging_dir / f"master{Path(master.storage_path).suffix or '.bin'}",
        )
    except MVTimelineError as exc:
        _discard_tree(staging_dir)
        raise HTTPException(409, {"code": exc.code, "message": exc.message, "details": exc.details}) from exc

    # Freeze lightweight immutable style snapshot on explicit shoot start (does not overwrite historical jobs)
    style_snap = {
        "director_intent": mv_proj.director_intent,
        "song_language": mv_proj.song_language,
        "width": mv_proj.width,
        "height": mv_proj.height,
        "fps": f"{mv_proj.fps_num}/{mv_proj.fps_den}",
        "variant_id": mv_proj.variant_id,
        "accelerator_id": mv_proj.accelerator_id,
    }
    mv_proj.style_snapshot_json = style_snap
    mv_proj.style_snapshot_sha256 = _canonical_sha(style_snap)
    tl.frozen = True

    run = MVProductionRun(
        project_id=project_id,
        timeline_revision_id=tl.id,
        idempotency_key=run_idem,
        request_sha256=request_sha,
        scope_kind=scope_kind,
        scope_segment_keys_json=[s.segment_key for s in target_segs],
        status="QUEUED",
        created_at=now,
        updated_at=now,
    )
    db.add(run)
    try:
        db.flush()
    except IntegrityError as exc:
        # The database's own rule answered a race the checks above could not have seen.
        db.rollback()
        master_source.close()
        raise HTTPException(
            409,
            {
                "code": "MV_RUN_ALREADY_ACTIVE",
                "message": "当前 MV 已有正在执行或排队的生产批次，请先等待完成或暂停/取消。",
            },
        ) from exc

    compiler = H3PromptCompiler()
    seg_by_key = {s.segment_key: s for s in all_segs}
    scope = _CandidateScope(db, mv_proj, master=master, tl=tl, segs=list(all_segs))
    queued_job_by_key: dict[str, str] = {}
    planned_pad_by_job: dict[str, int] = {}
    driving_dir = mv_project_root(settings, project_id) / "driving_audio" / run.id
    created_jobs: list[MVRenderJob] = []

    try:
        created_jobs = _freeze_run_jobs(
            db,
            settings,
            mv_proj=mv_proj,
            master=master,
            master_source=master_source,
            tl=tl,
            target_segs=target_segs,
            all_segs=all_segs,
            scope=scope,
            compiler=compiler,
            seg_by_key=seg_by_key,
            queued_job_by_key=queued_job_by_key,
            planned_pad_by_job=planned_pad_by_job,
            driving_dir=driving_dir,
            run=run,
            seed_override=seed_override,
            now=now,
        )
    except Exception:
        # Nothing half-frozen survives a refusal: the batch row rolls back with the caller's
        # transaction and the driving slices this call wrote belong to no run any more.
        _discard_tree(driving_dir)
        raise
    finally:
        if master_source is not None:
            master_source.close()
        _discard_tree(staging_dir)

    add_audit(
        db,
        "local-user",
        "MV_PRODUCTION_RUN_CREATED",
        "mv_production_run",
        run.id,
        {"scope_kind": scope_kind, "job_count": len(created_jobs), "timeline_revision_no": tl.revision_no},
        project_id=project_id,
    )
    db.flush()
    return {
        "run_id": run.id,
        "status": run.status,
        "job_ids": [j.id for j in created_jobs],
        "job_count": len(created_jobs),
    }


def _discard_tree(path: Path) -> None:
    """Remove a directory this call created entirely; never touches anything else."""
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def _freeze_run_jobs(
    db: Session,
    settings: Settings,
    *,
    mv_proj: MVProject,
    master: MVMusicMaster,
    master_source: VerifiedMasterSource,
    tl: MVTimelineRevision,
    target_segs: list[MVSegment],
    all_segs: list[MVSegment],
    scope: _CandidateScope,
    compiler: H3PromptCompiler,
    seg_by_key: dict[str, MVSegment],
    queued_job_by_key: dict[str, str],
    planned_pad_by_job: dict[str, int],
    driving_dir: Path,
    run: MVProductionRun,
    seed_override: int | None,
    now,
) -> list[MVRenderJob]:
    """Freeze one queued job per target segment, slicing each driving WAV from the verified master."""
    project_id = mv_proj.project_id
    created_jobs: list[MVRenderJob] = []

    for seg in target_segs:
        pre_roll_s = mv_pre_roll_s(seg.continuity_mode, fps_num=tl.fps_num, fps_den=tl.fps_den)
        if seg.continuity_mode == "latent_hold":
            # The held tail is the upstream's last rendered frames, and the upstream's undelivered
            # grid padding lies inside this segment's own span (``mv_hold_pre_roll_frames``).
            upstream_pad = _hold_upstream_pad(db, seg, seg_by_key, queued_job_by_key, planned_pad_by_job, scope)
            if upstream_pad is not None:
                pre_roll_s = mv_hold_pre_roll_frames(upstream_pad) * tl.fps_den / float(tl.fps_num)
        try:
            window_plan = plan_mv_render_window(
                seg.target_frames,
                fps_num=tl.fps_num,
                fps_den=tl.fps_den,
                max_segment_s=mv_proj.max_segment_s,
                pre_roll_s=pre_roll_s,
            )
        except MVTimelineError as exc:
            raise HTTPException(400, {"code": exc.code, "message": exc.message, "details": exc.details}) from exc

        resolved_refs = _resolve_binding_reference_files(
            db, settings, project_id, list(seg.reference_bindings_json or [])
        )
        if not resolved_refs:
            raise HTTPException(
                409,
                {
                    "code": "PROJECT_REQUIRES_REF2VA",
                    "message": (
                        f"第 {seg.ordinal} 段（{seg.segment_key}）未绑定任何真实人物或场景"
                        "参考图/视频，禁止纯文本 T2VA。"
                    ),
                    "segment_key": seg.segment_key,
                },
            )

        # Continuity source: the upstream job queued in this run, or the upstream segment's
        # selected candidate - which must still be a current one, by the same adjudication
        # the delivered cut is held to.
        continuity_source_job_id: str | None = None
        if (
            seg.continuity_mode != "independent"
            and seg.continuity_source_segment_key
        ):
            source_verdict: dict[str, Any] | None = None
            if seg.continuity_source_segment_key in queued_job_by_key:
                continuity_source_job_id = queued_job_by_key[seg.continuity_source_segment_key]
            else:
                src_seg = seg_by_key.get(seg.continuity_source_segment_key)
                src_job = scope.job(src_seg.active_candidate_job_id) if src_seg is not None else None
                if src_job is not None:
                    source_verdict = scope.verdict(src_seg, src_job)
                    if source_verdict["deliverable"]:
                        continuity_source_job_id = src_job.id
            if continuity_source_job_id is None:
                if source_verdict is not None:
                    raise HTTPException(
                        409,
                        {
                            "code": "MV_CONTINUITY_SOURCE_INVALID",
                            "message": (
                                f"第 {seg.ordinal} 段接续上游段 {seg.continuity_source_segment_key}，"
                                f"但上游当前采用的候选不是当前有效版本（{'；'.join(source_verdict['reasons'])}）。"
                                "请先重拍上游段，或在成片页明确采纳其历史版本。"
                            ),
                            "segment_key": seg.segment_key,
                            "source_segment_key": seg.continuity_source_segment_key,
                            "validity": source_verdict,
                        },
                    )
                raise HTTPException(
                    409,
                    {
                        "code": "MV_CONTINUITY_SOURCE_MISSING",
                        "message": (
                            f"第 {seg.ordinal} 段设置了接续模式（{seg.continuity_mode}），"
                            f"但上游段 {seg.continuity_source_segment_key} 尚无有效成片且未在本次排产中。"
                        ),
                    },
                )

        # Include the continuity reference slots in prompt compile when continuity is active
        compile_refs = list(resolved_refs)
        if seg.continuity_mode == "internal_cut" and continuity_source_job_id:
            compile_refs.append(
                {
                    "family": "image",
                    "role": "continuity",
                    "name": "Previous Segment Final Frame",
                    "asset_id": f"continuity:{continuity_source_job_id}",
                }
            )
        if seg.continuity_mode == "video_context" and continuity_source_job_id:
            compile_refs.append(
                {
                    "family": "video",
                    "role": "continuity",
                    "name": "Previous Segment Context Clip",
                    "asset_id": f"continuity-video:{continuity_source_job_id}",
                }
            )

        try:
            compiled = compiler.compile_mv(
                director_prompt=seg.prompt_text,
                references=compile_refs,
                performance_mode=seg.performance_mode,
                audio_lock_mode=seg.audio_lock_mode,
                duration_s=window_plan.render_duration_s,
                director_intent=mv_proj.director_intent,
                continuity_mode=seg.continuity_mode,
                pre_roll_s=pre_roll_s,
                song_language=mv_proj.song_language,
            )
        except PromptCompilationError as exc:
            raise HTTPException(400, {"code": exc.code, "message": str(exc), "details": exc.details}) from exc

        seg.compiled_prompt_text = compiled.prompt
        seg.compiled_prompt_sha256 = compiled.prompt_sha256
        seg.compiler_version = compiled.compiler_version

        driving_rel: str | None = None
        driving_sha: str | None = None
        sliced = None
        if seg.audio_lock_mode in {"latent_mask", "add_guide"}:
            wav_name = f"{seg.ordinal:03d}_{seg.segment_key}_r{seg.revision}.wav"
            wav_abs = driving_dir / wav_name
            try:
                sliced = slice_driving_audio(
                    master_source,
                    wav_abs,
                    start_sample=seg.start_sample,
                    end_sample=seg.end_sample,
                    source_sample_rate=master.sample_rate,
                    window_plan=window_plan,
                    ffmpeg_path=settings.ffmpeg_path,
                )
            except MVTimelineError as exc:
                status = 409 if exc.code in _MV_MASTER_INTEGRITY_CODES else 500
                raise HTTPException(status, {"code": exc.code, "message": exc.message}) from exc
            driving_rel = sliced.path.relative_to(settings.data_dir).as_posix()
            driving_sha = sliced.sha256

        effective_seed = (
            int(seed_override)
            if seed_override is not None
            else (int(seg.seed) if seg.seed is not None else random.SystemRandom().randint(1, 2**31 - 1))
        )
        job_idem = f"mv-job:{run.id}:{seg.segment_key}:{uuid4().hex[:8]}"
        job_facts = _segment_production_facts(mv_proj, seg)
        if sliced is not None:
            # The driving WAV's provenance, frozen with the request: which master bytes H3 is
            # being asked to sing against.
            job_facts["source_master_sha256"] = sliced.source_master_sha256
        job = MVRenderJob(
            run_id=run.id,
            project_id=project_id,
            timeline_revision_id=tl.id,
            segment_id=seg.id,
            segment_key=seg.segment_key,
            segment_revision=seg.revision,
            ordinal=seg.ordinal,
            idempotency_key=job_idem,
            start_sample=seg.start_sample,
            end_sample=seg.end_sample,
            start_frame=seg.start_frame,
            end_frame=seg.end_frame,
            target_frames=window_plan.target_frames,
            render_frames=window_plan.render_frames,
            trim_start_frame=window_plan.trim_start_frame,
            trim_frame_count=window_plan.trim_frame_count,
            pad_audio_frames=window_plan.pad_audio_frames,
            fps_num=tl.fps_num,
            fps_den=tl.fps_den,
            width=mv_proj.width,
            height=mv_proj.height,
            performance_mode=seg.performance_mode,
            audio_lock_mode=seg.audio_lock_mode,
            continuity_mode=seg.continuity_mode,
            continuity_source_job_id=continuity_source_job_id,
            variant_id=mv_proj.variant_id,
            accelerator_id=mv_proj.accelerator_id,
            seed=effective_seed,
            prompt_text=compiled.prompt,
            prompt_sha256=compiled.prompt_sha256,
            compiler_version=compiled.compiler_version,
            reference_manifest_json=resolved_refs,
            driving_audio_path=driving_rel,
            driving_audio_sha256=driving_sha,
            production_facts_json=job_facts,
            status="QUEUED",
            created_at=now,
            updated_at=now,
        )
        db.add(job)
        db.flush()
        queued_job_by_key[seg.segment_key] = job.id
        planned_pad_by_job[job.id] = window_plan.pad_audio_frames
        created_jobs.append(job)

    return created_jobs


def _abandon_mv_unknown_results(db: Session, run: MVProductionRun, jobs: list[MVRenderJob], now) -> int:
    """Record the user's decision to stop waiting for a run's unknown submissions.

    Nothing is resubmitted and nothing is deleted: every take keeps its prompt id, graph
    hash and the note that made it unknown.  Only a run whose renderer and GPU lease are
    provably released may be abandoned - an unknown result whose renderer may still be
    running is evidence, not garbage.
    """
    if run.lease_id:
        lease = db.get(ResourceLease, run.lease_id)
        if lease is None or lease.status != "RELEASED":
            raise HTTPException(
                409,
                {
                    "code": "MV_RENDERER_NOT_STOPPED",
                    "message": (
                        "该批次的受管 ComfyUI 或显卡租约尚未确认停止，暂不能放弃未知结果；"
                        "请在基础配置中关闭本机后台并释放显存后重试。"
                    ),
                    "lease_id": run.lease_id,
                    "lease_status": lease.status if lease is not None else None,
                },
            )
    abandoned = 0
    for job in jobs:
        if job.status == "NEEDS_REVIEW":
            job.status = "FAILED"
            job.failure_code = "USER_ABANDONED_UNRECONCILED"
            job.state_version += 1
            job.updated_at = now
            abandoned += 1
            for attempt in db.scalars(
                select(MVJobAttempt).where(
                    MVJobAttempt.job_id == job.id, MVJobAttempt.status == "NEEDS_REVIEW"
                )
            ).all():
                attempt.status = "FAILED"
                attempt.error_code = "USER_ABANDONED_UNRECONCILED"
                attempt.updated_at = now
        elif job.status == "QUEUED":
            job.status = "CANCELLED"
            job.state_version += 1
            job.updated_at = now
    return abandoned


def control_mv_run(db: Session, project_id: str, run_id: str, action: str) -> dict[str, Any]:
    """Pause, resume, or cancel an MV production run without ever dropping unknown submissions.

    A repeated request is answered with the run's current state instead of an error, so
    clicking twice is always safe.  A pause or a cancel only asks the Worker to stop at the
    next job boundary; the job already rendering is allowed to finish and is recorded as
    whatever it really became.
    """
    _begin_mv_write(db)
    require_mv_project(db, project_id)
    run = db.get(MVProductionRun, run_id)
    if run is None or run.project_id != project_id:
        raise HTTPException(404, {"code": "MV_RUN_NOT_FOUND", "message": "未找到该 MV 生产批次。"})
    now = utcnow()
    jobs = db.scalars(select(MVRenderJob).where(MVRenderJob.run_id == run.id).order_by(MVRenderJob.ordinal)).all()
    unchanged = {"run_id": run.id, "status": run.status, "unchanged": True, "abandoned_unknown_jobs": 0}
    abandoned = 0

    if action == "pause":
        if run.status in {"QUEUED", "PENDING"}:
            run.status = "PAUSED"
        elif run.status == "RUNNING":
            run.status = "PAUSE_REQUESTED"
        elif run.status in {"PAUSED", "PAUSE_REQUESTED"}:
            return unchanged
        else:
            raise HTTPException(409, {"code": "MV_RUN_CANNOT_PAUSE", "message": f"当前状态 {run.status} 不可暂停。"})
    elif action == "resume":
        if run.status in {"PAUSED", "PAUSE_REQUESTED"}:
            # A paused batch only continues while it would be the project's one active batch,
            # on the current continuation policy: the same rules a new batch is admitted under.
            other = db.scalar(
                select(MVProductionRun)
                .where(
                    MVProductionRun.project_id == project_id,
                    MVProductionRun.id != run.id,
                    MVProductionRun.status.in_(MV_ACTIVE_RUN_STATUSES),
                )
                .limit(1)
            )
            if other is not None:
                raise HTTPException(
                    409,
                    {
                        "code": "MV_RUN_ALREADY_ACTIVE",
                        "message": "当前 MV 已有另一个正在执行或排队的生产批次，不能同时恢复该批次。",
                        "run_id": other.id,
                    },
                )
            run_segs = list(
                db.scalars(
                    select(MVSegment).where(MVSegment.timeline_revision_id == run.timeline_revision_id)
                ).all()
            )
            _refuse_retired_continuity(run_segs)
            run.status = "QUEUED"
        elif run.status in {"QUEUED", "PENDING", "RUNNING"}:
            return unchanged
        elif run.status == "NEEDS_REVIEW":
            unresolved = sum(1 for job in jobs if job.status == "NEEDS_REVIEW")
            raise HTTPException(
                409,
                {
                    "code": "MV_RUN_UNRESOLVED",
                    "message": (
                        f"该批次还有 {unresolved} 个任务的提交结果未核对，不能直接恢复；"
                        "这些任务不会被自动重投。请取消批次（明确放弃这些未知结果）后重拍相关片段。"
                    ),
                    "unresolved_jobs": unresolved,
                },
            )
        else:
            raise HTTPException(409, {"code": "MV_RUN_CANNOT_RESUME", "message": f"当前状态 {run.status} 不可恢复。"})
    elif action == "cancel":
        if run.status in {"COMPLETED", "FAILED", "CANCELLED", "CANCEL_REQUESTED"}:
            return unchanged
        if run.status in {"RUNNING", "PAUSE_REQUESTED"}:
            run.status = "CANCEL_REQUESTED"
        elif run.status == "NEEDS_REVIEW":
            # Only a user action may give up an unknown result.
            abandoned = _abandon_mv_unknown_results(db, run, jobs, now)
            run.status = "CANCELLED"
            run.worker_id = None
        else:
            for job in jobs:
                if job.status == "QUEUED":
                    job.status = "CANCELLED"
                    job.state_version += 1
                    job.updated_at = now
            run.status = "CANCELLED"
    else:
        raise HTTPException(400, {"code": "MV_RUN_ACTION_UNKNOWN", "message": f"不支持的控制动作：{action}"})
    run.updated_at = now
    add_audit(
        db,
        "local-user",
        "MV_RUN_CONTROLLED",
        "mv_production_run",
        run.id,
        {"action": action, "status": run.status, "abandoned_unknown_jobs": abandoned},
        project_id=project_id,
    )
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            409,
            {
                "code": "MV_RUN_ALREADY_ACTIVE",
                "message": "该作品已有另一个活动生产批次，本次控制请求与并发的批次变更冲突，请刷新后重试。",
            },
        ) from exc
    return {"run_id": run.id, "status": run.status, "abandoned_unknown_jobs": abandoned}


def select_segment_candidate(
    db: Session,
    project_id: str,
    *,
    segment_key: str,
    job_id: str,
) -> dict[str, Any]:
    """Explicitly adopt one finished take for a segment; invalidate only what really depended on it.

    A take whose production facts are no longer current can be adopted here on purpose: that
    is the user's decision to keep a historical artistic version, recorded as the facts it
    was adopted under.  A take that cannot sit on this segment (other master, other interval,
    broken continuity) is refused by the same adjudication delivery uses.
    """
    _, mv_proj = require_mv_project(db, project_id)
    if not mv_proj.current_timeline_revision_id:
        raise HTTPException(409, {"code": "MV_TIMELINE_REQUIRED", "message": "当前没有可用时间轴。"})
    scope = _CandidateScope(db, mv_proj)
    seg = scope.segs_by_key.get(segment_key)
    if seg is None:
        raise HTTPException(404, {"code": "MV_SEGMENT_NOT_FOUND", "message": f"未找到片段 {segment_key}。"})
    job = db.get(MVRenderJob, job_id)
    if job is None or job.project_id != project_id or job.segment_key != segment_key:
        raise HTTPException(404, {"code": "MV_CANDIDATE_NOT_FOUND", "message": "未找到该候选片段。"})
    verdict = scope.verdict(seg, job)
    if not verdict["selectable"]:
        raise HTTPException(
            409,
            {
                "code": "MV_CANDIDATE_NOT_USABLE",
                "message": f"该候选不能用于片段 {segment_key}：{' '.join(verdict['reasons'])}",
                "segment_key": segment_key,
                "validity": verdict,
            },
        )

    old_job_id = seg.active_candidate_job_id
    seg.active_candidate_job_id = job.id
    seg.selection_facts_sha256 = scope.facts_sha(seg)
    seg.updated_at = utcnow()
    db.flush()

    # Only takes that continued from the one just replaced lose their footing; an independent
    # neighbour is untouched, and restoring an upstream selection restores its dependants.
    invalidated_ids = _refresh_continuity_stale(db, scope)

    add_audit(
        db,
        "local-user",
        "MV_CANDIDATE_SELECTED",
        "mv_segment",
        seg.id,
        {
            "segment_key": segment_key,
            "job_id": job.id,
            "previous_job_id": old_job_id,
            "invalidated_dependants": invalidated_ids,
            "historical_version_adopted": verdict["status"] == "superseded",
        },
        project_id=project_id,
    )
    db.flush()
    return {
        "segment_key": segment_key,
        "active_candidate_job_id": job.id,
        "invalidated_dependant_job_ids": invalidated_ids,
        "validity": scope.verdict(seg, scope.job(job.id)),
    }


def adopt_passed_candidate(db: Session, job: MVRenderJob) -> str | None:
    """The Worker's first-candidate adoption, through the same adjudication as an explicit choice.

    A finished take becomes its segment's selection only while that segment has nothing
    deliverable selected, so a retake never silently replaces a take that is still current.
    The system never marks a historical version as accepted: that stays a user decision.
    Returns the adopted segment key, or ``None`` when nothing was adopted.
    """
    mv_proj = db.get(MVProject, job.project_id)
    if mv_proj is None or job.status != "PASSED":
        return None
    scope = _CandidateScope(db, mv_proj)
    seg = scope.segs_by_key.get(job.segment_key)
    if seg is None:
        return None
    selected = scope.job(seg.active_candidate_job_id)
    if selected is not None and scope.verdict(seg, selected)["deliverable"]:
        return None
    if not scope.verdict(seg, job)["selectable"]:
        return None
    seg.active_candidate_job_id = job.id
    seg.selection_facts_sha256 = None
    seg.updated_at = utcnow()
    _refresh_continuity_stale(db, scope)
    return seg.segment_key


def continuity_source_problem(db: Session, job: MVRenderJob) -> str | None:
    """Why ``job`` cannot take its continuity reference right now (``None`` when it can).

    The Worker asks this before rendering.  The upstream take must be finished and must still
    sit on its segment in the current timeline - the same placement rule every candidate is
    judged by.  Whether it is the upstream's *selected* take is a question about the finished
    candidate (``_CandidateScope.verdict``): a chain rendered inside one run is allowed to
    continue from its own upstream, and becomes usable once that upstream is selected.
    """
    if job.continuity_mode == "independent" or not job.continuity_source_job_id:
        return None
    source = db.get(MVRenderJob, job.continuity_source_job_id)
    if source is None:
        return f"上游任务 {job.continuity_source_job_id} 的记录不存在。"
    if source.status != "PASSED" or not source.trimmed_video_path:
        return f"上游段 {source.segment_key} 的任务尚未完成（{source.status}）。"
    mv_proj = db.get(MVProject, job.project_id)
    if mv_proj is None:
        return "MV 作品记录不存在。"
    scope = _CandidateScope(db, mv_proj)
    upstream = scope.segs_by_key.get(source.segment_key)
    if upstream is None:
        return f"上游段 {source.segment_key} 已不在当前时间轴中。"
    reasons = scope.placement_reasons(upstream, source)
    if reasons:
        return f"上游段 {source.segment_key} 的任务与当前时间轴不一致：{' '.join(reasons)}"
    return None


def assemble_mv_delivery(
    db: Session,
    settings: Settings,
    project_id: str,
    *,
    delivery_profile: str = DEFAULT_MV_DELIVERY_PROFILE,
    upscale_enabled: bool = False,
) -> dict[str, Any]:
    """Assemble full-timeline MV video-only track, optionally upscale, and mux once with original master."""
    _, mv_proj = require_mv_project(db, project_id)
    if delivery_profile not in DELIVERY_PROFILES:
        raise HTTPException(
            400, {"code": "MV_DELIVERY_PROFILE_UNKNOWN", "message": f"不支持的交付档位：{delivery_profile}"}
        )
    if not mv_proj.current_master_id or not mv_proj.current_timeline_revision_id:
        raise HTTPException(409, {"code": "MV_TIMELINE_REQUIRED", "message": "缺少音乐母带或时间轴。"})

    master = db.get(MVMusicMaster, mv_proj.current_master_id)
    tl = db.get(MVTimelineRevision, mv_proj.current_timeline_revision_id)
    assert master is not None and tl is not None
    master_abs = (settings.data_dir / master.storage_path).resolve()
    segs = db.scalars(
        select(MVSegment).where(MVSegment.timeline_revision_id == tl.id).order_by(MVSegment.ordinal)
    ).all()
    if not segs:
        raise HTTPException(409, {"code": "MV_SEGMENTS_EMPTY", "message": "时间轴没有任何片段。"})

    scope = _CandidateScope(db, mv_proj, master=master, tl=tl, segs=list(segs))
    assembly_inputs: list[MVAssemblySegmentInput] = []
    selection_snapshot: list[dict[str, Any]] = []
    missing_keys: list[str] = []
    not_current: list[dict[str, Any]] = []
    seam_advisories: list[dict[str, Any]] = []
    for seg in segs:
        job = scope.job(seg.active_candidate_job_id)
        if job is None or job.status != "PASSED" or not job.trimmed_video_path:
            missing_keys.append(seg.segment_key)
            continue
        verdict = scope.verdict(seg, job)
        if not verdict["deliverable"]:
            not_current.append(
                {
                    "segment_key": seg.segment_key,
                    "job_id": job.id,
                    "status": verdict["status"],
                    "reasons": verdict["reasons"],
                }
            )
            continue
        vid_abs = (settings.data_dir / job.trimmed_video_path).resolve()
        assembly_inputs.append(
            MVAssemblySegmentInput(
                segment_key=seg.segment_key,
                ordinal=seg.ordinal,
                job_id=job.id,
                video_path=vid_abs,
                expected_frames=seg.target_frames,
                video_sha256=job.trimmed_video_sha256 or "",
            )
        )
        selection_snapshot.append(
            {
                "ordinal": seg.ordinal,
                "segment_key": seg.segment_key,
                "job_id": job.id,
                "start_frame": seg.start_frame,
                "end_frame": seg.end_frame,
                "target_frames": seg.target_frames,
                "trimmed_video_sha256": job.trimmed_video_sha256,
                "historical_version_adopted": bool(verdict["changed_facts"]),
            }
        )
        seam = job.seam_analysis_json if isinstance(job.seam_analysis_json, dict) else None
        if seam and seam.get("review_note"):
            seam_advisories.append(
                {
                    "segment_key": seg.segment_key,
                    "job_id": job.id,
                    "preroll_status": seam.get("preroll_status"),
                    "detected_cut_frame": seam.get("detected_cut_frame"),
                    "preroll_residual_frames": seam.get("preroll_residual_frames"),
                    "review_note": seam.get("review_note"),
                }
            )

    if missing_keys:
        raise HTTPException(
            409,
            {
                "code": "MV_TIMELINE_INCOMPLETE",
                "message": f"以下时间轴片段尚未有选中的已完成成片，无法交付完整 MV：{', '.join(missing_keys)}",
                "missing_segment_keys": missing_keys,
            },
        )
    if not_current:
        raise HTTPException(
            409,
            {
                "code": "MV_CANDIDATE_NOT_CURRENT",
                "message": (
                    "以下片段当前采用的候选不是当前有效版本，不能进入成片："
                    + "；".join(
                        f"{item['segment_key']}（{' '.join(item['reasons'])}）" for item in not_current
                    )
                    + "。请重拍这些片段，或在成片页的候选列表中明确采纳历史版本。"
                ),
                "segments": not_current,
            },
        )

    next_ver = (
        db.scalar(select(func.coalesce(func.max(MVDelivery.version_no), 0)).where(MVDelivery.project_id == project_id))
        or 0
    ) + 1
    out_dir = mv_project_root(settings, project_id) / "deliveries" / f"v{next_ver:03d}"
    video_format = (
        DELIVERY_FORMAT_PRORES_MOV
        if delivery_profile == DELIVERY_FORMAT_PRORES_MOV
        else DELIVERY_FORMAT_LOSSLESS_MKV
    )
    video_ext = ".mov" if video_format == DELIVERY_FORMAT_PRORES_MOV else ".mkv"
    video_only_path = out_dir / f"mv_v{next_ver:03d}_video_only{video_ext}"

    try:
        concat_res = concat_mv_video_segments(
            assembly_inputs,
            video_only_path,
            width=mv_proj.width,
            height=mv_proj.height,
            fps_num=tl.fps_num,
            fps_den=tl.fps_den,
            delivery_format=video_format,
            ffmpeg_path=settings.ffmpeg_path,
            ffprobe_path=settings.ffprobe_path,
        )
    except MVTimelineError as exc:
        raise HTTPException(409, {"code": exc.code, "message": exc.message, "details": exc.details}) from exc

    final_video_only_path = concat_res["path"]
    final_video_only_sha = concat_res["sha256"]
    upscale_evidence: dict[str, Any] = {"requested": bool(upscale_enabled), "applied": False}
    if upscale_enabled:
        # Optional post-acceptance RelayVSR X2 compatibility hook: only applied if RelayVSR is ready;
        # on failure preserves original resolution cleanly rather than corrupting audio or failing silently.
        upscale_evidence["note"] = (
            "RelayVSR X2 post-upscale runs video-only before master mux; "
            "keeping 1x video-only when RelayVSR runtime is not invoked synchronously."
        )

    try:
        receipt = mux_mv_with_master(
            video_only_path=final_video_only_path,
            video_only_sha256=final_video_only_sha,
            expected_video_frames=tl.total_frames,
            master_path=master_abs,
            # The ledger record is the authority: the candidates' mapping was built for the
            # master it froze, so the file being muxed must still be exactly that master.
            expected_master_sha256=master.sha256,
            output_dir=out_dir,
            output_stem=f"mv_v{next_ver:03d}_{delivery_profile}",
            delivery_profile=delivery_profile,
            fps_num=tl.fps_num,
            fps_den=tl.fps_den,
            ffmpeg_path=settings.ffmpeg_path,
            ffprobe_path=settings.ffprobe_path,
        )
    except MVTimelineError as exc:
        # A master that no longer is what was imported is a conflict with the ledger, not a
        # server fault: nothing is delivered until the master is imported again.
        status = 409 if exc.code in _MV_MASTER_INTEGRITY_CODES else 500
        raise HTTPException(status, {"code": exc.code, "message": exc.message, "details": exc.details}) from exc

    now = utcnow()
    delivery = MVDelivery(
        project_id=project_id,
        master_id=master.id,
        timeline_revision_id=tl.id,
        version_no=next_ver,
        delivery_profile=receipt.delivery_profile,
        upscale_enabled=bool(upscale_enabled and upscale_evidence.get("applied")),
        status="COMPLETED",
        selection_snapshot_json=selection_snapshot,
        video_only_path=receipt.video_only_path.relative_to(settings.data_dir).as_posix(),
        video_only_sha256=receipt.video_only_sha256,
        output_path=receipt.output_path.relative_to(settings.data_dir).as_posix(),
        output_sha256=receipt.output_sha256,
        output_bytes=receipt.output_bytes,
        container=receipt.container,
        video_codec=receipt.video_codec,
        audio_codec=receipt.audio_codec,
        audio_sample_rate=receipt.audio_sample_rate,
        audio_channels=receipt.audio_channels,
        audio_stream_copied=receipt.audio_stream_copied,
        master_sha256_before=receipt.master_sha256_before,
        master_sha256_after=receipt.master_sha256_after,
        pcm_verified=receipt.pcm_verified,
        expected_video_frames=receipt.expected_video_frames,
        measured_video_frames=receipt.measured_video_frames,
        measured_video_duration_s=receipt.measured_video_duration_s,
        measured_audio_duration_s=receipt.measured_audio_duration_s,
        duration_delta_s=receipt.duration_delta_s,
        evidence_json={
            **receipt.evidence,
            "upscale": upscale_evidence,
            "master_id": master.id,
            "timeline_revision_id": tl.id,
            # Advisory only (P1-01): the frozen audio<->frame mapping was kept for every segment.
            "seam_advisories": seam_advisories,
        },
        created_at=now,
        updated_at=now,
    )
    db.add(delivery)
    db.flush()
    add_audit(
        db,
        "local-user",
        "MV_DELIVERY_ASSEMBLED",
        "mv_delivery",
        delivery.id,
        {
            "version_no": next_ver,
            "profile": delivery_profile,
            "output_sha256": receipt.output_sha256,
            "frames": receipt.measured_video_frames,
        },
        project_id=project_id,
    )
    db.flush()
    return _serialize_delivery(delivery)


def _serialize_delivery(d: MVDelivery) -> dict[str, Any]:
    return {
        "id": d.id,
        "project_id": d.project_id,
        "master_id": d.master_id,
        "timeline_revision_id": d.timeline_revision_id,
        "version_no": d.version_no,
        "delivery_profile": d.delivery_profile,
        "upscale_enabled": d.upscale_enabled,
        "status": d.status,
        "selection_snapshot": d.selection_snapshot_json,
        "output_path": d.output_path,
        "output_sha256": d.output_sha256,
        "output_bytes": d.output_bytes,
        "container": d.container,
        "video_codec": d.video_codec,
        "audio_codec": d.audio_codec,
        "audio_sample_rate": d.audio_sample_rate,
        "audio_channels": d.audio_channels,
        "audio_stream_copied": d.audio_stream_copied,
        "master_sha256_before": d.master_sha256_before,
        "master_sha256_after": d.master_sha256_after,
        "pcm_verified": d.pcm_verified,
        "expected_video_frames": d.expected_video_frames,
        "measured_video_frames": d.measured_video_frames,
        "measured_video_duration_s": d.measured_video_duration_s,
        "measured_audio_duration_s": d.measured_audio_duration_s,
        "duration_delta_s": d.duration_delta_s,
        "evidence": d.evidence_json,
        "media_url": f"/api/v1/mv/projects/{d.project_id}/deliveries/{d.id}/media" if d.output_path else None,
        "created_at": d.created_at.isoformat() + "Z",
    }


def _serialize_job(
    job: MVRenderJob, attempts: list[MVJobAttempt] | None = None, validity: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": job.id,
        "run_id": job.run_id,
        "segment_id": job.segment_id,
        "segment_key": job.segment_key,
        "segment_revision": job.segment_revision,
        "ordinal": job.ordinal,
        "start_sample": job.start_sample,
        "end_sample": job.end_sample,
        "start_frame": job.start_frame,
        "end_frame": job.end_frame,
        "target_frames": job.target_frames,
        "render_frames": job.render_frames,
        "trim_start_frame": job.trim_start_frame,
        "trim_frame_count": job.trim_frame_count,
        "pad_audio_frames": job.pad_audio_frames,
        "fps_num": job.fps_num,
        "fps_den": job.fps_den,
        "width": job.width,
        "height": job.height,
        "performance_mode": job.performance_mode,
        "audio_lock_mode": job.audio_lock_mode,
        "continuity_mode": job.continuity_mode,
        "continuity_source_job_id": job.continuity_source_job_id,
        "variant_id": job.variant_id,
        "accelerator_id": job.accelerator_id,
        "seed": job.seed,
        "prompt_text": job.prompt_text,
        "prompt_sha256": job.prompt_sha256,
        "compiler_version": job.compiler_version,
        "driving_audio_sha256": job.driving_audio_sha256,
        "status": job.status,
        "state_version": job.state_version,
        "attempt_count": job.attempt_count,
        "provider_job_id": job.provider_job_id,
        "prompt_graph_sha256": job.prompt_graph_sha256,
        "workflow_recipe_sha256": job.workflow_recipe_sha256,
        "trimmed_video_sha256": job.trimmed_video_sha256,
        "measured_frames": job.measured_frames,
        "measured_width": job.measured_width,
        "measured_height": job.measured_height,
        "measured_fps": job.measured_fps,
        "measured_duration_s": job.measured_duration_s,
        "elapsed_seconds": job.elapsed_seconds,
        "failure_code": job.failure_code,
        "failure_detail": job.failure_detail,
        # With a verdict the adjudicated value is reported, so the workbench never shows a
        # take as current here and as superseded in the segment's selection at the same time.
        "stale": validity["dependency_broken"] if validity is not None else job.stale,
        "seam_analysis": job.seam_analysis_json if isinstance(job.seam_analysis_json, dict) else None,
        "media_url": f"/api/v1/mv/projects/{job.project_id}/jobs/{job.id}/media" if job.trimmed_video_path else None,
        "attempts": [
            {
                "id": a.id,
                "attempt_no": a.attempt_no,
                "status": a.status,
                "prompt_id": a.prompt_id,
                "prompt_graph_sha256": a.prompt_graph_sha256,
                "error_code": a.error_code,
                "error_detail": a.error_detail,
                "created_at": a.created_at.isoformat() + "Z",
            }
            for a in (attempts or [])
        ],
        "validity": validity,
        "created_at": job.created_at.isoformat() + "Z",
        "updated_at": job.updated_at.isoformat() + "Z",
    }


def get_mv_workspace_overview(db: Session, project_id: str) -> dict[str, Any]:
    """Single authoritative read projection for the MV Studio 4-stage workbench and ProjectPortfolio."""
    project, mv_proj = require_mv_project(db, project_id)
    masters = db.scalars(
        select(MVMusicMaster).where(MVMusicMaster.project_id == project_id).order_by(MVMusicMaster.version_no.desc())
    ).all()
    current_master = next((m for m in masters if m.id == mv_proj.current_master_id), masters[0] if masters else None)

    analysis = None
    if current_master is not None:
        analysis = db.scalar(
            select(MVMusicAnalysis)
            .where(MVMusicAnalysis.master_id == current_master.id)
            .order_by(MVMusicAnalysis.created_at.desc())
            .limit(1)
        )

    tl = (
        db.get(MVTimelineRevision, mv_proj.current_timeline_revision_id)
        if mv_proj.current_timeline_revision_id
        else None
    )
    segs = (
        db.scalars(select(MVSegment).where(MVSegment.timeline_revision_id == tl.id).order_by(MVSegment.ordinal)).all()
        if tl is not None
        else []
    )
    # A historical work that still carries a retired continuation strategy.  Read off the rows
    # it already has - no extra state, no extra check service - and shown by the same
    # projection the production entrance refuses with.
    legacy_segs = retired_continuity_segments(list(segs))
    legacy_continuity = (
        {
            "retired_modes": sorted({str(seg.continuity_mode) for seg in legacy_segs}),
            "segment_keys": [seg.segment_key for seg in legacy_segs],
            "message": MV_RETIRED_CONTINUITY_MESSAGE,
        }
        if legacy_segs
        else None
    )

    jobs = db.scalars(
        select(MVRenderJob).where(MVRenderJob.project_id == project_id).order_by(MVRenderJob.created_at.desc())
    ).all()
    attempts_by_job: dict[str, list[MVJobAttempt]] = {}
    for att in db.scalars(
        select(MVJobAttempt).where(MVJobAttempt.project_id == project_id).order_by(MVJobAttempt.attempt_no)
    ).all():
        attempts_by_job.setdefault(att.job_id, []).append(att)

    # One adjudication pass: every candidate and every selected take of the current timeline
    # is judged here, and the counts below are read off the same verdicts.
    scope = _CandidateScope(db, mv_proj, master=current_master, tl=tl, segs=list(segs))
    selection_by_key: dict[str, dict[str, Any] | None] = {
        s.segment_key: (scope.verdict(s, scope.job(s.active_candidate_job_id)) if s.active_candidate_job_id else None)
        for s in segs
    }
    candidates_by_key: dict[str, list[dict[str, Any]]] = {}
    for j in jobs:
        seg = scope.segs_by_key.get(j.segment_key)
        candidates_by_key.setdefault(j.segment_key, []).append(
            _serialize_job(j, attempts_by_job.get(j.id), scope.verdict(seg, j) if seg is not None else None)
        )

    runs = db.scalars(
        select(MVProductionRun)
        .where(MVProductionRun.project_id == project_id)
        .order_by(MVProductionRun.created_at.desc())
        .limit(20)
    ).all()
    jobs_by_run: dict[str, list[dict[str, Any]]] = {}
    for j in sorted(jobs, key=lambda x: x.ordinal):
        jobs_by_run.setdefault(j.run_id, []).append(_serialize_job(j, attempts_by_job.get(j.id)))

    deliveries = db.scalars(
        select(MVDelivery).where(MVDelivery.project_id == project_id).order_by(MVDelivery.version_no.desc())
    ).all()

    refs = db.scalars(
        select(Asset)
        .where(Asset.project_id == project_id, Asset.kind.in_(("image", "video")))
        .order_by(Asset.created_at.desc())
    ).all()

    def _selection_count(predicate) -> int:
        return sum(1 for s in segs if predicate(selection_by_key.get(s.segment_key) or {}))

    completed_seg_count = _selection_count(lambda verdict: verdict.get("deliverable"))
    superseded_seg_count = _selection_count(lambda verdict: verdict.get("status") == "superseded")
    invalid_seg_count = _selection_count(lambda verdict: verdict.get("status") == "invalid")
    if current_master is None:
        next_stage = "creative"
    elif not segs or any(not (s.reference_bindings_json or []) for s in segs):
        next_stage = "timeline"
    elif completed_seg_count < len(segs):
        next_stage = "produce"
    elif not deliveries:
        next_stage = "deliver"
    else:
        next_stage = None

    return {
        "project": {
            "id": project.id,
            "title": project.title,
            "description": project.description,
            "language": project.language,
            "workflow_kind": MV_PIPELINE_KIND,
            "created_at": project.created_at.isoformat() + "Z",
        },
        "settings": {
            "fps_num": mv_proj.fps_num,
            "fps_den": mv_proj.fps_den,
            "width": mv_proj.width,
            "height": mv_proj.height,
            "max_segment_s": mv_proj.max_segment_s,
            "variant_id": mv_proj.variant_id,
            "accelerator_id": mv_proj.accelerator_id,
            "audio_lock_mode": mv_proj.audio_lock_mode,
            "song_language": mv_proj.song_language,
            "director_intent": mv_proj.director_intent,
            "lyrics_text": mv_proj.lyrics_text,
            "style_snapshot_sha256": mv_proj.style_snapshot_sha256,
            "revision": mv_proj.revision,
        },
        "master": (
            {
                "id": current_master.id,
                "version_no": current_master.version_no,
                "filename": current_master.filename,
                "content_type": current_master.content_type,
                "sha256": current_master.sha256,
                "byte_size": current_master.byte_size,
                "container": current_master.container,
                "codec": current_master.codec,
                "sample_rate": current_master.sample_rate,
                "channels": current_master.channels,
                "bit_depth": current_master.bit_depth,
                "decoded_samples": current_master.decoded_samples,
                "duration_s": current_master.duration_s,
                "start_time_s": current_master.start_time_s,
                "media_url": f"/api/v1/mv/projects/{project_id}/masters/{current_master.id}/media",
                "created_at": current_master.created_at.isoformat() + "Z",
            }
            if current_master is not None
            else None
        ),
        "master_versions": [
            {
                "id": m.id,
                "version_no": m.version_no,
                "filename": m.filename,
                "sha256": m.sha256,
                "duration_s": m.duration_s,
                "is_current": m.is_current,
                "created_at": m.created_at.isoformat() + "Z",
            }
            for m in masters
        ],
        "analysis": (
            {
                "id": analysis.id,
                "status": analysis.status,
                "analyzer_name": analysis.analyzer_name,
                "analyzer_version": analysis.analyzer_version,
                "estimated_bpm": analysis.estimated_bpm,
                "waveform_peaks": analysis.waveform_peaks_json,
                "candidate_silences": analysis.candidate_silences_json,
                "candidate_beats": analysis.candidate_beats_json,
                "candidate_sections": analysis.candidate_sections_json,
                "lyrics_cues": analysis.lyrics_cues_json,
                "error_detail": analysis.error_detail,
            }
            if analysis is not None
            else None
        ),
        "references": [
            {
                "id": a.id,
                "asset_id": a.id,
                "source": "asset",
                "filename": a.filename,
                "kind": a.kind,
                "family": "video" if a.kind == "video" else "image",
                "role": a.role or "subject",
                "name": (a.tags[0] if a.tags else a.filename),
                "content_type": a.content_type,
                "sha256": a.sha256,
                "byte_size": a.byte_size,
                "media_url": f"/api/v1/mv/projects/{project_id}/references/{a.id}/media",
            }
            for a in refs
        ],
        "timeline": (
            {
                "id": tl.id,
                "master_id": tl.master_id,
                "revision_no": tl.revision_no,
                "fps_num": tl.fps_num,
                "fps_den": tl.fps_den,
                "total_frames": tl.total_frames,
                "tail_residual_s": tl.tail_residual_s,
                "source_kind": tl.source_kind,
                "frozen": tl.frozen,
                "segments": [
                    {
                        "id": s.id,
                        "segment_key": s.segment_key,
                        "ordinal": s.ordinal,
                        "start_sample": s.start_sample,
                        "end_sample": s.end_sample,
                        "start_s": round(s.start_sample / float(current_master.sample_rate), 4)
                        if current_master
                        else 0.0,
                        "end_s": round(s.end_sample / float(current_master.sample_rate), 4) if current_master else 0.0,
                        "start_frame": s.start_frame,
                        "end_frame": s.end_frame,
                        "target_frames": s.target_frames,
                        "performance_mode": s.performance_mode,
                        "audio_lock_mode": s.audio_lock_mode,
                        "continuity_mode": s.continuity_mode,
                        "continuity_source_segment_key": s.continuity_source_segment_key,
                        "prompt_text": s.prompt_text,
                        "compiled_prompt_text": s.compiled_prompt_text,
                        "compiled_prompt_sha256": s.compiled_prompt_sha256,
                        "compiler_version": s.compiler_version,
                        "reference_bindings": s.reference_bindings_json,
                        "seed": s.seed,
                        "locked_by_user": s.locked_by_user,
                        "active_candidate_job_id": s.active_candidate_job_id,
                        "selection": selection_by_key.get(s.segment_key),
                        "revision": s.revision,
                        "candidates": candidates_by_key.get(s.segment_key, []),
                    }
                    for s in segs
                ],
            }
            if tl is not None
            else None
        ),
        "runs": [
            {
                "id": r.id,
                "timeline_revision_id": r.timeline_revision_id,
                "scope_kind": r.scope_kind,
                "scope_segment_keys": r.scope_segment_keys_json,
                "status": r.status,
                "worker_id": r.worker_id,
                "lease_id": r.lease_id,
                "error_code": r.error_code,
                "error_detail": r.error_detail,
                "jobs": jobs_by_run.get(r.id, []),
                "created_at": r.created_at.isoformat() + "Z",
                "updated_at": r.updated_at.isoformat() + "Z",
            }
            for r in runs
        ],
        "deliveries": [_serialize_delivery(d) for d in deliveries],
        "legacy_continuity": legacy_continuity,
        "summary": {
            "has_master": current_master is not None,
            "references_count": len(refs),
            "segments_count": len(segs),
            # ``completed`` counts only takes the adjudication lets into the cut.
            "completed_segments": completed_seg_count,
            "superseded_segments": superseded_seg_count,
            "invalid_segments": invalid_seg_count,
            "legacy_continuity_segments": len(legacy_segs),
            "deliveries_count": len(deliveries),
            "active_run_status": next((r.status for r in runs if r.status in MV_ACTIVE_RUN_STATUSES), None),
            "next_stage": next_stage,
            "all_done": bool(deliveries and completed_seg_count == len(segs) and segs),
        },
        "capabilities": {
            "audio_lock_modes": list(MV_AUDIO_LOCK_MODES),
            "performance_modes": list(MV_PERFORMANCE_MODES),
            "continuity_modes": list(MV_CONTINUITY_MODES),
            "default_continuity_mode": MV_DEFAULT_CONTINUITY_MODE,
            "delivery_profiles": list(DELIVERY_PROFILES),
            "variants": list(VARIANT_ACCELERATORS),
        },
    }

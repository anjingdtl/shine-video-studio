"""MV Studio background audio analysis on Shine's shared AgentTaskRecord, ResourceScheduler, and SDK subprocess.

Single-path invariants:
- Uses ``AgentTaskRecord`` (``role_id="mv_audio_analysis"``) — no competing queue or sync table.
- Uses ``ResourceScheduler`` (even for CPU inference) — never overlaps with H3 or other local model stages.
- Executes bounded stages/chunks in one-shot ``WindowsJob``-attached ``sdk_child.py`` subprocesses.
- Never auto-adopts results into ``MVTimelineRevision``, never mutates locked segments, never triggers H3.
- Analysis audio (separated vocals) is for analysis and audition only; the master stays the one clock
  and the only driving and delivery audio.
"""

from __future__ import annotations

import array
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from datetime import timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shine.comfyops.deployment import (
    MV_AUDIO_CATALOG,
    REVIEW_COMPONENTS,
    load_default_catalog,
    load_deployment_catalog,
    mv_audio_analysis_readiness,
)
from shine.comfyops.installer import process_identity
from shine.comfyops.isolated_stage import WindowsJob
from shine.comfyops.models import ComfyInstance, ResourceLease
from shine.comfyops.owned_process import (
    CREATE_SUSPENDED,
    inspect_named_group,
    named_group_active_processes,
    resume_process_threads,
    terminate_named_group,
)
from shine.comfyops.scheduler import resource_slot
from shine.config import Settings
from shine.models import AgentTaskRecord, utcnow
from shine.mv.analysis import parse_lrc_lyrics
from shine.mv.lyrics_alignment import (
    DEFAULT_CHUNK_MAX_S,
    DEFAULT_CHUNK_OVERLAP_S,
    DEFAULT_CHUNK_TARGET_S,
    MV_ANALYSIS_ADAPTER_VERSION,
    MV_ANALYSIS_SCHEMA_VERSION,
    SUPPORTED_ALIGNER_LANGUAGES,
    AudioChunkSpec,
    AudioSampleMapping,
    ChunkLyricsAssignment,
    aggregate_words_to_lines,
    assign_lyrics_to_chunks,
    canonical_json_sha256,
    derived_audio_cut_window,
    master_sample_to_seconds,
    match_chunk_words_to_tokens,
    merge_chunk_transcripts,
    merge_chunk_word_alignments,
    normalize_lyrics_for_alignment,
    plan_audio_chunks,
)
from shine.mv.models import MVMusicAnalysis, MVMusicMaster, MVProject
from shine.mv.singer_analysis import (
    CAMPPLUS_PREPROCESS_VERSION,
    build_embedding_windows,
    cluster_singer_embeddings,
    compare_anchor_reference,
    detect_vocal_activity_intervals,
)

logger = logging.getLogger(__name__)

MV_AUDIO_ANALYSIS_ROLE = "mv_audio_analysis"
#: The lease owner of one stage starts with this prefix and the task id, so the project lock
#: inventory (``project_deletion._project_leases``) finds it by ``mv-audio:<task_id>:%``.
LEASE_OWNER_PREFIX = "mv-audio"
DEFAULT_ENABLED_STEPS: tuple[str, ...] = ("separate", "asr", "align", "embedding")
TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "ABANDONED"})
SUPERSEDED_CODE = "MV_ANALYSIS_SUPERSEDED"

#: One bounded stage never runs longer than this; the task lease always covers it with a margin,
#: so a lease that expires means the owning Worker is really gone.
STAGE_TIMEOUT_S = {"separate": 480, "asr": 360, "align": 360, "embed": 240, "finalize": 120}
STAGE_BUDGET_MB = {"separate": 2560, "asr": 1024, "align": 1024, "embed": 1024}
LEASE_MARGIN_S = 90
#: A measured separation offset up to this many milliseconds is read timing noise, not a shift.
DELAY_TOLERANCE_MS = 20
ANALYSIS_SAMPLE_RATE = 16000

_SAFE_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")
_IN_FLIGHT: set[str] = set()

StageExecutor = Callable[..., dict[str, Any]]


# ---------------------------------------------------------------------------
# Identity: what one analysis is an analysis of
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _dist_info_names(root: Path, pattern: str = "*.dist-info") -> list[str]:
    try:
        return sorted(p.name for p in root.glob(pattern) if p.is_dir())
    except OSError:
        return []


def runtime_lock_digest(db: Session, settings: Settings) -> str:
    """Digest of the interpreter overlays a result was produced with.

    Only the *names* of the installed distributions are hashed (they carry the versions), so
    the overview can compute this on every read.  A upgraded runtime therefore stops passing
    off an older analysis as current instead of silently reusing it.
    """
    parts: list[str] = []
    found_any = False
    overlays = settings.comfyops_dir / "setup"
    for name in ("review-runtime", "mv-audio-runtime"):
        names = _dist_info_names(overlays / name)
        found_any = found_any or bool(names)
        parts.append(f"{name}={','.join(names)}")
    python_exe = _resolve_managed_python(db, settings)
    if python_exe is not None:
        names = _dist_info_names(python_exe.parent / "Lib" / "site-packages", "torch-*.dist-info")
        found_any = found_any or bool(names)
        parts.append(f"torch={','.join(names)}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest() if found_any else ""


def _current_model_revisions() -> dict[str, str]:
    """Model revisions that shape a result, read from the pinned catalogs only."""
    revisions: dict[str, str] = {}
    try:
        catalog = load_deployment_catalog(MV_AUDIO_CATALOG)
        revisions.update({str(c["component_id"]): str(c["revision"]) for c in catalog.get("components", [])})
    except Exception:  # noqa: BLE001 - a missing catalog yields no revision, never a guessed one
        pass
    try:
        asr = {
            str(c["component_id"]): c
            for c in load_default_catalog().get("components", [])
        }.get(REVIEW_COMPONENTS["ASR"]) or {}
        if asr.get("revision"):
            revisions[REVIEW_COMPONENTS["ASR"]] = str(asr["revision"])
    except Exception:  # noqa: BLE001
        pass
    return revisions


def _analysis_input_sha256(
    db: Session,
    settings: Settings,
    *,
    project_id: str,
    master: MVMusicMaster,
    lyrics_text: str,
    song_language: str,
    enabled_steps: Sequence[str] | None = None,
) -> str:
    """Full input identity of one analysis: master bytes, lyrics bytes, language, models, runtime, steps."""
    steps = sorted(str(s) for s in (enabled_steps or DEFAULT_ENABLED_STEPS))
    from shine.mv.lyrics_alignment import compute_analysis_input_sha256

    return compute_analysis_input_sha256(
        project_id=project_id,
        master_id=master.id,
        master_sha256=master.sha256,
        decoded_samples=master.decoded_samples,
        sample_rate=master.sample_rate,
        lyrics_text=lyrics_text or "",
        lyrics_origin="user_lyrics" if (lyrics_text or "").strip() else "asr_draft",
        song_language=song_language or "Chinese",
        model_revisions=_current_model_revisions(),
        adapter_version=MV_ANALYSIS_ADAPTER_VERSION,
        chunk_config={
            "target_s": DEFAULT_CHUNK_TARGET_S,
            "overlap_s": DEFAULT_CHUNK_OVERLAP_S,
            "max_s": DEFAULT_CHUNK_MAX_S,
        },
        runtime_lock_digest=runtime_lock_digest(db, settings),
        enabled_steps=steps,
        params={"analysis_sample_rate": ANALYSIS_SAMPLE_RATE, "delay_tolerance_ms": DELAY_TOLERANCE_MS},
    )


def current_mv_analysis_for_input(
    db: Session,
    *,
    project_id: str,
    master: MVMusicMaster,
    lyrics_text: str,
    song_language: str,
    settings: Settings,
) -> tuple[MVMusicAnalysis | None, str]:
    """Return the enhanced analysis matching the exact current master + lyrics input, plus input_sha256."""
    input_sha = _analysis_input_sha256(
        db,
        settings,
        project_id=project_id,
        master=master,
        lyrics_text=lyrics_text or "",
        song_language=song_language or "Chinese",
    )
    row = db.scalar(
        select(MVMusicAnalysis)
        .where(
            MVMusicAnalysis.project_id == project_id,
            MVMusicAnalysis.master_id == master.id,
            MVMusicAnalysis.input_sha256 == input_sha,
            MVMusicAnalysis.schema_version == MV_ANALYSIS_SCHEMA_VERSION,
        )
        .order_by(MVMusicAnalysis.created_at.desc())
        .limit(1)
    )
    return row, input_sha


def active_mv_audio_task(db: Session, project_id: str, *, input_sha256: str | None = None) -> AgentTaskRecord | None:
    stmt = select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.role_id == MV_AUDIO_ANALYSIS_ROLE,
    )
    if input_sha256:
        stmt = stmt.where(AgentTaskRecord.input_hash == input_sha256)
    return db.scalar(stmt.order_by(AgentTaskRecord.created_at.desc()).limit(1))


def _project_analysis_root(settings: Settings, project_id: str) -> Path:
    if not _SAFE_ID_RE.fullmatch(project_id or ""):
        raise HTTPException(400, {"code": "MV_PROJECT_ID_INVALID", "message": "MV 项目标识无效。"})
    return (settings.data_dir / "mv" / project_id / "analysis").resolve()


def _analysis_dir(settings: Settings, project_id: str, input_sha256: str) -> Path:
    return _project_analysis_root(settings, project_id) / input_sha256[:24]


def _separation_dir(settings: Settings, project_id: str, master_sha256: str) -> Path:
    # Separation depends on the master bytes only, so one result serves every lyrics edit.
    return _project_analysis_root(settings, project_id) / "sep" / master_sha256[:24]


def _rel(path: Path, settings: Settings) -> str:
    return path.resolve().relative_to(settings.data_dir.resolve()).as_posix()


# ---------------------------------------------------------------------------
# Managed runtime
# ---------------------------------------------------------------------------


def _resolve_managed_python(db: Session, settings: Settings) -> Path | None:
    """Use the setup-owned interpreter from the active recipe or a registered installation."""
    from shine.comfyops.runtime_configuration import load_runtime_recipe

    try:
        recipe, _ = load_runtime_recipe(settings)
    except HTTPException:
        recipe = {}
    renderer = recipe.get("renderer") or {}
    if renderer.get("python"):
        python = Path(renderer["python"])
        if python.is_file():
            return python.resolve()
    for inst in db.scalars(select(ComfyInstance)).all():
        payload = inst.payload or {}
        if payload.get("is_mock"):
            continue
        root_str = payload.get("root")
        if not root_str:
            continue
        root = Path(str(root_str)).resolve()
        for candidate in (
            root.parent / "python_embeded" / "python.exe",
            root / ".venv" / "Scripts" / "python.exe",
            root / "python_embeded" / "python.exe",
        ):
            if candidate.is_file():
                return candidate
    return None


def _component_package_dict(settings: Settings, catalog: dict, component_id: str) -> tuple[Path, dict]:
    comp = next(c for c in catalog["components"] if c["component_id"] == component_id)
    root = (settings.comfyops_dir / "isolated-packages" / component_id).resolve()
    return root, {
        "name": component_id,
        "revision": comp["revision"],
        "resource_mb": comp.get("resource_mb") or 2048,
        "runtime_versions": {},
        "files": [
            {"relative_path": f["relative_path"], "size": f["size"], "sha256": f["sha256"]}
            for f in comp["files"]
        ],
    }


def _probe_versions(python_exe: Path, package_dirs: list[Path], names: list[str]) -> dict[str, str]:
    pkg_arg = os.pathsep.join(str(p.resolve()) for p in package_dirs if p.is_dir())
    code = (
        "import importlib.metadata, json, os, sys;"
        "sys.path[:0] = [p for p in sys.argv[1].split(os.pathsep) if p];"
        "print(json.dumps({n: importlib.metadata.version(n) for n in sys.argv[2:]}))"
    )
    proc = subprocess.run(
        [str(python_exe), "-s", "-c", code, pkg_arg, *names],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"MV_RUNTIME_VERSION_PROBE_FAILED:{proc.stderr[:200]}")
    return json.loads(proc.stdout.strip())


def mv_audio_stage_job_name(task_id: str, lease_id: str) -> str:
    """Deterministic name of the Job Object that owns one stage's child process tree.

    Derived from the task and the stage lease, so the orphan-lease proof can name the job
    it must find empty even when the Worker died before it could record anything.
    """
    digest = hashlib.sha256(f"{LEASE_OWNER_PREFIX}:{task_id}:{lease_id}".encode()).hexdigest()[:32]
    return f"Local\\ShineMVHandoff-{digest}"


def _run_sdk_child_owned(
    *,
    python_exe: Path,
    package_dirs: list[Path],
    request_body: dict[str, Any],
    timeout_s: int,
    on_child_started: Callable[[int, str, str | None], None],
    work_dir: Path,
    job_name: str | None = None,
) -> dict[str, Any]:
    """Execute one bounded ``sdk_child.py`` step inside a Windows Job Object with exit proof."""
    work_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(request_body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(payload) > 32 * 1024**2:
        raise ValueError("SDK_REQUEST_TOO_LARGE")

    with tempfile.TemporaryDirectory(prefix="shine-mv-sdk-", dir=str(work_dir)) as folder:
        output = Path(folder) / "result.json"
        ready = Path(folder) / "ready.json"
        env = {
            **{
                key: value
                for key, value in os.environ.items()
                if key.upper()
                in {
                    "SYSTEMROOT",
                    "WINDIR",
                    "TEMP",
                    "TMP",
                    "USERPROFILE",
                    "USERNAME",
                    "USER",
                    "LOGNAME",
                    "APPDATA",
                    "LOCALAPPDATA",
                    "PROGRAMDATA",
                    "PATH",
                    "PATHEXT",
                    "COMSPEC",
                    "HOME",
                    "LANG",
                    "LC_ALL",
                }
                or key.upper().startswith(("CUDA_", "PYTORCH_"))
            },
            # No analysis audio, embedding or reference voice ever leaves this machine: the model
            # process is offline and may only read the pinned local files it is handed.
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "PYTHONNOUSERSITE": "1",
            "TOKENIZERS_PARALLELISM": "false",
        }
        pkg_arg = os.pathsep.join(str(p.resolve()) for p in package_dirs if p.is_dir())
        sdk_child_path = Path(__file__).resolve().parents[1] / "voiceops" / "sdk_child.py"
        job = None
        suspended = os.name == "nt"
        if suspended:
            job_name = job_name or f"Local\\ShineMVHandoff-{uuid4().hex}"
            job = WindowsJob(name=job_name)
        child = subprocess.Popen(
            [
                str(python_exe.resolve()),
                "-s",
                str(sdk_child_path),
                "--packages",
                pkg_arg,
                "--output",
                str(output),
                "--ready",
                str(ready),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=env,
            # Created suspended and resumed only once it is a job member, so no descendant of
            # this child can ever exist outside the named Job that proves the stage has exited.
            creationflags=((subprocess.CREATE_NO_WINDOW | CREATE_SUSPENDED) if suspended else 0),
        )
        try:
            if job is not None:
                job.attach(child.pid)
                resume_process_threads(child.pid)
            deadline = time.monotonic() + min(timeout_s, 30)
            while not ready.is_file() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            if not ready.is_file():
                raise RuntimeError("MV_SDK_CHILD_STARTUP_UNCONFIRMED")
            model_pid = int(json.loads(ready.read_text(encoding="utf-8"))["pid"])
            birth = process_identity(model_pid)
            if not birth:
                raise RuntimeError("MV_SDK_CHILD_IDENTITY_UNVERIFIABLE")
            try:
                on_child_started(model_pid, birth, job_name)
            except Exception as exc:  # noqa: BLE001 - identity is recorded best effort; the named job is the proof
                logger.warning("mv_audio_child_identity_record_failed error=%s", type(exc).__name__)
            _, stderr_bytes = child.communicate(payload, timeout=timeout_s)
        except BaseException:
            if child.stdin and not child.stdin.closed:
                child.stdin.close()
            if job is not None:
                try:
                    job.terminate_and_wait(timeout=10)
                except Exception:  # noqa: BLE001
                    if child.poll() is None:
                        child.kill()
            elif child.poll() is None:
                child.kill()
            try:
                child.wait(timeout=10)
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            if job is not None:
                try:
                    job.terminate_and_wait(timeout=10)
                except Exception:  # noqa: BLE001
                    pass
                job.close()

        if not output.is_file() or output.stat().st_size > 64 * 1024**2:
            stderr_tail = (stderr_bytes or b"").decode("utf-8", errors="replace")[-300:]
            raise RuntimeError(f"MV_SDK_CHILD_RESULT_MISSING:{stderr_tail}")
        result = json.loads(output.read_text(encoding="utf-8"))
        if child.returncode != 0 or "error_code" in result:
            detail = str(result.get("error_detail") or "")[:200]
            raise RuntimeError(f"MV_SDK_CHILD_FAILED:{result.get('error_code', 'NONZERO_EXIT')}:{detail}")
        return result


# ---------------------------------------------------------------------------
# Child identity: liveness, stop, orphan proof
# ---------------------------------------------------------------------------


def _stage_job_name(trace: dict[str, Any]) -> str | None:
    name = trace.get("child_job_name") or trace.get("stage_job_name")
    return str(name) if name else None


def _check_owned_child_alive(trace: dict[str, Any]) -> tuple[bool, str]:
    """Return ``(alive_or_uncertain, detail)`` for the recorded MV audio child process tree."""
    job_name = _stage_job_name(trace)
    if not job_name:
        return False, "no_child_recorded"
    if os.name == "nt":
        try:
            active = named_group_active_processes(job_name)
        except Exception as exc:  # noqa: BLE001 - an unreadable job is uncertainty, never death
            return True, f"named_job_query_uncertain:{type(exc).__name__}"
        if active == 0:
            return False, "named_job_empty"
        return True, f"named_job_active:{active}"
    pid = trace.get("child_pid")
    birth = trace.get("child_birth")
    if not pid or not birth:
        return False, "no_child_recorded"
    current_birth = process_identity(int(pid))
    if current_birth is None:
        return False, "pid_not_found"
    if current_birth == str(birth):
        return True, "pid_birth_matches"
    return False, "pid_recycled"


def stop_mv_audio_child_for_task(trace: dict[str, Any]) -> dict[str, Any]:
    """Stop an owned MV audio child process ONLY when its identity is provably verified."""
    job_name = _stage_job_name(trace)
    pid = trace.get("child_pid")
    birth = trace.get("child_birth")
    if not job_name:
        return {"stopped": True, "reason": "no_child_recorded"}
    if os.name != "nt":
        return {"stopped": False, "reason": "named_job_stop_unsupported"}
    try:
        if named_group_active_processes(job_name) == 0:
            return {"stopped": True, "reason": "already_exited"}
        if pid and birth:
            if not inspect_named_group(job_name, int(pid), str(birth)):
                return {"stopped": False, "reason": "child_membership_unconfirmed"}
        elif not trace.get("stage_lease_id"):
            # No member identity and no stage lease: the job name alone does not prove ownership.
            return {"stopped": False, "reason": "child_identity_unrecorded"}
        # The job name is derived from this task and its own stage lease, so every member is ours.
        evidence = terminate_named_group(job_name, timeout=10)
        return {"stopped": True, "reason": "terminated_named_job", "evidence": evidence}
    except Exception as exc:  # noqa: BLE001
        return {"stopped": False, "reason": f"stop_failed:{type(exc).__name__}"}


def is_mv_audio_stage_gone_for_lease(db: Session, lease: ResourceLease) -> bool:
    """True only when the child tree this stage lease protected is provably gone.

    The lease is a claim on a live process: it is released once the Job Object named for
    this very task and lease no longer has a member.  Anything unreadable keeps it blocked.
    """
    if os.name != "nt":
        return False
    parts = str(lease.owner or "").split(":")
    if len(parts) != 3 or parts[0] != LEASE_OWNER_PREFIX:
        return False
    task = db.get(AgentTaskRecord, parts[1])
    if task is None or task.role_id != MV_AUDIO_ANALYSIS_ROLE:
        return False
    try:
        return named_group_active_processes(mv_audio_stage_job_name(task.id, lease.id)) == 0
    except Exception:  # noqa: BLE001 - uncertainty is never death
        return False


# ---------------------------------------------------------------------------
# Queue and cancel: the only writers of the analysis request
# ---------------------------------------------------------------------------


def queue_mv_audio_analysis(
    db: Session,
    settings: Settings,
    project_id: str,
    *,
    master_id: str | None = None,
    expected_master_sha256: str | None = None,
    client_lyrics_sha256: str | None = None,
    idempotency_key: str | None = None,
    force_retry: bool = False,
    enabled_steps: list[str] | None = None,
) -> dict[str, Any]:
    """Snapshot current master + lyrics input and idempotently enqueue one ``AgentTaskRecord``."""
    mv_proj = db.get(MVProject, project_id)
    if mv_proj is None:
        raise HTTPException(404, {"code": "MV_PROJECT_NOT_FOUND", "message": "未找到该 MV 项目。"})
    target_master_id = master_id or mv_proj.current_master_id
    if not target_master_id:
        raise HTTPException(409, {"code": "MV_MASTER_REQUIRED", "message": "请先导入原始音乐母带。"})
    master = db.get(MVMusicMaster, target_master_id)
    if master is None or master.project_id != project_id:
        raise HTTPException(404, {"code": "MV_MASTER_NOT_FOUND", "message": "未找到对应的音乐母带。"})
    if mv_proj.current_master_id and master.id != mv_proj.current_master_id:
        raise HTTPException(
            409,
            {"code": "MV_MASTER_OUTDATED", "message": "页面引用的母带已过期，请刷新后在当前母带上发起分析。"},
        )
    if expected_master_sha256 and master.sha256 != expected_master_sha256:
        raise HTTPException(
            409,
            {"code": "MV_MASTER_SHA_MISMATCH", "message": "当前母带内容已切换，请刷新页面后重新发起分析。"},
        )
    if enabled_steps is not None:
        unknown = [str(s) for s in enabled_steps if str(s) not in DEFAULT_ENABLED_STEPS]
        if unknown or not enabled_steps:
            raise HTTPException(
                400, {"code": "MV_ANALYSIS_STEPS_INVALID", "message": "分析步骤无效。", "steps": unknown}
            )

    lyrics_text = mv_proj.lyrics_text or ""
    server_lyrics_sha = hashlib.sha256(lyrics_text.encode("utf-8")).hexdigest()
    if client_lyrics_sha256 and client_lyrics_sha256 != server_lyrics_sha:
        raise HTTPException(
            409,
            {"code": "MV_LYRICS_OUTDATED", "message": "服务端歌词内容已更新，请刷新或先保存歌词后再发起分析。"},
        )

    input_sha = _analysis_input_sha256(
        db,
        settings,
        project_id=project_id,
        master=master,
        lyrics_text=lyrics_text,
        song_language=mv_proj.song_language or "Chinese",
        enabled_steps=enabled_steps,
    )

    # The same input already has a finished, immutable result: hand it back, never recompute.
    if not force_retry:
        existing_analysis = db.scalar(
            select(MVMusicAnalysis)
            .where(
                MVMusicAnalysis.project_id == project_id,
                MVMusicAnalysis.master_id == master.id,
                MVMusicAnalysis.input_sha256 == input_sha,
                MVMusicAnalysis.schema_version == MV_ANALYSIS_SCHEMA_VERSION,
                MVMusicAnalysis.status == "READY",
            )
            .order_by(MVMusicAnalysis.created_at.desc())
            .limit(1)
        )
        if existing_analysis is not None:
            return {
                "task_id": existing_analysis.source_task_id,
                "analysis_id": existing_analysis.id,
                "input_sha256": input_sha,
                "status": "COMPLETED",
                "reused": True,
            }

    idem_parts: dict[str, Any] = {"role": MV_AUDIO_ANALYSIS_ROLE, "input_sha256": input_sha}
    if force_retry:
        idem_parts["retry_nonce"] = str(idempotency_key or uuid4().hex[:12])
    req_identity = canonical_json_sha256(idem_parts)
    steps = sorted(str(s) for s in (enabled_steps or DEFAULT_ENABLED_STEPS))

    def _reused(row: AgentTaskRecord, **extra: Any) -> dict[str, Any]:
        return {
            "task_id": row.id,
            "analysis_id": (row.trace or {}).get("analysis_id"),
            "input_sha256": input_sha,
            "status": row.status,
            "reused": True,
            **extra,
        }

    existing_task = db.scalar(select(AgentTaskRecord).where(AgentTaskRecord.request_identity == req_identity))
    if existing_task is not None and not force_retry:
        if existing_task.status in {"QUEUED", "RUNNING", "COMPLETED"}:
            return _reused(existing_task)
        if not (existing_task.status == "CANCELLED" and existing_task.error_code == SUPERSEDED_CODE):
            # A failed or user-cancelled attempt is reported as what it is; a new attempt needs the
            # explicit retry below instead of quietly appearing to be the first one.
            return _reused(existing_task, needs_retry=True)
        # The input is current again (the user came back to it): wake the retired task so its
        # finished stages are reused instead of being computed a second time.
        trace = dict(existing_task.trace or {})
        trace.update(
            {
                "stage": "QUEUED",
                "progress_message": "该输入重新成为当前输入，已恢复排队并从已完成的阶段继续。",
                "cancel_requested": False,
                "superseded_by_input_sha256": None,
            }
        )
        existing_task.status = "QUEUED"
        existing_task.error_code = None
        existing_task.lease_owner = None
        existing_task.lease_expires_at = None
        existing_task.state_version = int(existing_task.state_version or 0) + 1
        existing_task.trace = trace
        return _reused(existing_task, reused=False)

    readiness = mv_audio_analysis_readiness(settings)
    if readiness.get("status") != "READY":
        missing = readiness.get("missing") or []
        raise HTTPException(
            409,
            {
                "code": "MV_AUDIO_ANALYSIS_NOT_READY",
                "message": (
                    "「歌词对时与演唱者建议」的可选模型尚未安装完整"
                    + (f"（缺 {'、'.join(str(m) for m in missing)}）" if missing else "")
                    + "，可在基础配置中安装；手动排片与拍摄不受影响。"
                ),
                "missing": missing,
            },
        )

    now = utcnow()
    trace: dict[str, Any] = {
        "project_id": project_id,
        "master_id": master.id,
        "master_sha256": master.sha256,
        "sample_rate": master.sample_rate,
        "decoded_samples": master.decoded_samples,
        "lyrics_text": lyrics_text,
        "lyrics_sha256": server_lyrics_sha,
        "lyrics_origin": "user_lyrics" if lyrics_text.strip() else "asr_draft",
        "song_language": mv_proj.song_language or "Chinese",
        "align_language_supported": (mv_proj.song_language or "Chinese") in SUPPORTED_ALIGNER_LANGUAGES,
        "enabled_steps": steps,
        "model_revisions": _current_model_revisions(),
        "runtime_lock_digest": None,
        "client_idempotency_key": idempotency_key,
        "retry_of_task_id": existing_task.id if existing_task is not None else None,
        "capability_status_at_queue": readiness.get("status"),
        "stage": "QUEUED",
        "completed_stages": [],
        "step_results": {step: {"status": "not_run"} for step in DEFAULT_ENABLED_STEPS},
        "progress_message": "已排队等待本机音频分析。",
    }
    task = AgentTaskRecord(
        request_identity=req_identity,
        project_id=project_id,
        role_id=MV_AUDIO_ANALYSIS_ROLE,
        input_hash=input_sha,
        style_version_id=None,
        asset_manifest_hash=master.sha256,
        rulepack_id="mv-audio-analysis",
        rulepack_hash=MV_ANALYSIS_ADAPTER_VERSION,
        model_profile_id="local-mv-audio",
        model_id="melband+qwen3-aligner+campplus",
        schema_version="1.0",
        status="QUEUED",
        error_code=None,
        trace=trace,
        created_at=now,
    )
    try:
        # A savepoint, not the caller's transaction: two tabs queueing the same input at once
        # must leave the master import / lyrics save around this call intact.
        with db.begin_nested():
            db.add(task)
            db.flush()
    except IntegrityError:
        raced = db.scalar(select(AgentTaskRecord).where(AgentTaskRecord.request_identity == req_identity))
        if raced is None:
            raise
        return _reused(raced)
    return {"task_id": task.id, "analysis_id": None, "input_sha256": input_sha, "status": "QUEUED", "reused": False}


def queue_mv_audio_analysis_if_ready(db: Session, settings: Settings, project_id: str, **kwargs: Any) -> dict | None:
    """Auto-queue from a master import or a lyrics save when the optional capability is READY.

    This is a side effect of an action the user took for another reason: a missing capability
    keeps the lightweight analysis and manual MV work exactly as they were, and a refusal that
    names a stale page (another master, other lyrics) is not an error either.
    """
    try:
        if mv_audio_analysis_readiness(settings).get("status") != "READY":
            return None
    except Exception:  # noqa: BLE001 - readiness is advisory
        return None
    try:
        return queue_mv_audio_analysis(db, settings, project_id, **kwargs)
    except HTTPException as exc:
        if exc.status_code not in {404, 409}:
            raise
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        logger.info("mv_audio_auto_queue_declined code=%s", detail.get("code"))
        return None


def cancel_mv_audio_analysis(
    db: Session,
    settings: Settings,
    project_id: str,
    *,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Cancel a queued or running MV audio analysis task without blind-killing unknown processes."""
    _ = settings
    stmt = select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.role_id == MV_AUDIO_ANALYSIS_ROLE,
    )
    if task_id:
        stmt = stmt.where(AgentTaskRecord.id == task_id)
    task = db.scalar(stmt.order_by(AgentTaskRecord.created_at.desc()).limit(1))
    if task is None:
        raise HTTPException(404, {"code": "MV_ANALYSIS_TASK_NOT_FOUND", "message": "未找到对应的音频分析任务。"})
    if task.status in TERMINAL_STATUSES:
        return {"task_id": task.id, "status": task.status, "unchanged": True}

    trace = dict(task.trace or {})
    if task.status == "QUEUED":
        task.status = "CANCELLED"
        task.error_code = "CANCELLED_BY_USER"
        task.lease_owner = None
        task.lease_expires_at = None
        task.state_version = int(task.state_version or 0) + 1
        trace["stage"] = "CANCELLED"
        trace["progress_message"] = "已取消本机音频分析。"
        task.trace = trace
        db.flush()
        return {"task_id": task.id, "status": task.status, "unchanged": False}

    # RUNNING: stop the owned child tree first, then settle the task on that proof.
    stop_res = stop_mv_audio_child_for_task(trace)
    trace["cancel_requested"] = True
    trace["stop_evidence"] = stop_res
    if stop_res.get("stopped"):
        task.status = "CANCELLED"
        task.error_code = "CANCELLED_BY_USER"
        task.lease_owner = None
        task.lease_expires_at = None
        task.state_version = int(task.state_version or 0) + 1
        trace["stage"] = "CANCELLED"
        trace["progress_message"] = "已停止受管子进程并取消音频分析。"
    else:
        # The task stays RUNNING under its owner and its version is left alone, so the Worker's
        # guarded write-back still lands after the stage and settles the cancel itself.
        trace["progress_message"] = "已请求取消，等待受管子进程确认退出。"
    task.trace = trace
    db.flush()
    return {"task_id": task.id, "status": task.status, "stop_evidence": stop_res}


# ---------------------------------------------------------------------------
# Worker: advance ONE bounded stage per tick
# ---------------------------------------------------------------------------


def _any_active_resource_lease(db: Session) -> bool:
    row = db.scalar(select(ResourceLease.id).where(ResourceLease.status == "ACTIVE").limit(1))
    return row is not None


def _owner_process_gone(trace: dict[str, Any]) -> bool:
    owner = trace.get("owner") or {}
    pid = owner.get("pid")
    birth = owner.get("birth")
    if type(pid) is not int or pid <= 0 or not birth:
        return False
    if pid == os.getpid():
        # The scanner never holds a stage for a task it is scanning (in-flight ids are skipped).
        return True
    try:
        current = process_identity(pid)
    except Exception:  # noqa: BLE001 - an unreadable owner is uncertainty, not death
        return False
    return current is None or str(current) != str(birth)


def _stage_family(stage: str) -> str:
    if stage.startswith("asr_chunk:"):
        return "asr"
    if stage.startswith("align_chunk:"):
        return "align"
    return stage


def _task_step_results(trace: dict[str, Any]) -> dict[str, Any]:
    return dict(trace.get("step_results") or {})


def _refresh_alignment_plan(trace: dict[str, Any], *, chunks: list[AudioChunkSpec], sample_rate: int,
                            decoded_samples: int) -> dict[str, Any]:
    """Pin the lyrics-to-chunk assignment once, after the chunk transcripts that anchor it exist."""
    trace = dict(trace)
    if trace.get("alignment_plan_ready"):
        return trace
    enabled = set(trace.get("enabled_steps") or DEFAULT_ENABLED_STEPS)
    completed = set(trace.get("completed_stages") or [])
    lyrics_text = str(trace.get("lyrics_text") or "")

    def _chunk_text(value: Any) -> str:
        return str(value.get("text") or "") if isinstance(value, dict) else str(value or "")

    asr_map = {str(k): _chunk_text(v) for k, v in (trace.get("asr_chunks") or {}).items()}
    asr_pending = "asr" in enabled and trace.get("align_language_supported", True) and any(
        f"asr_chunk:{c.chunk_index}" not in completed for c in chunks
    )
    if lyrics_text.strip():
        effective = lyrics_text
    elif asr_pending:
        return trace
    else:
        effective = merge_chunk_transcripts([asr_map.get(str(c.chunk_index), "") for c in chunks])
    trace["effective_lyrics_text"] = effective
    doc = normalize_lyrics_for_alignment(effective, sample_rate=sample_rate, decoded_samples=decoded_samples)
    trace["is_lrc"] = doc.is_lrc
    if "align" in enabled and trace.get("align_language_supported", True) and doc.lines:
        chunk_asr = None
        if not lyrics_text.strip() or not doc.is_lrc:
            chunk_asr = {int(k): v for k, v in asr_map.items()} if asr_map else None
        assignments, warnings = assign_lyrics_to_chunks(doc, chunks, sample_rate=sample_rate, chunk_asr_texts=chunk_asr)
    else:
        assignments, warnings = [], []
    trace["chunk_align_texts"] = {str(a.chunk_index): a.align_text for a in assignments}
    trace["chunk_assignments"] = [
        {
            "chunk_index": a.chunk_index,
            "line_indices": list(a.line_indices),
            "token_start": a.token_start,
            "token_end": a.token_end,
            "method": a.method,
            "match_ratio": a.match_ratio,
            "warnings": list(a.warnings),
        }
        for a in assignments
    ]
    trace["assignment_warnings"] = warnings
    trace["alignment_plan_ready"] = True
    settled = list(trace.get("completed_stages") or [])
    for a in assignments:
        key = f"align_chunk:{a.chunk_index}"
        if not a.align_text and key not in settled:
            settled.append(key)  # nothing to align in this chunk: settled without a model call
    trace["completed_stages"] = settled
    return trace


def plan_next_stage(trace: dict[str, Any], chunks: list[AudioChunkSpec]) -> str:
    """The one bounded stage a task runs next, from its checkpoints alone."""
    completed = set(trace.get("completed_stages") or [])
    enabled = set(trace.get("enabled_steps") or DEFAULT_ENABLED_STEPS)
    if "separate" in enabled and "separate" not in completed:
        return "separate"
    lyrics_text = str(trace.get("lyrics_text") or "")
    language_ok = bool(trace.get("align_language_supported", True))
    need_asr = (
        "asr" in enabled
        and language_ok
        and ((not lyrics_text.strip()) or (len(chunks) > 1 and not trace.get("is_lrc")))
    )
    if need_asr:
        for ch in chunks:
            key = f"asr_chunk:{ch.chunk_index}"
            if key not in completed:
                return key
    if "align" in enabled and language_ok and str(trace.get("effective_lyrics_text") or "").strip():
        for ch in chunks:
            key = f"align_chunk:{ch.chunk_index}"
            if key not in completed:
                return key
    if "embedding" in enabled and "embed" not in completed:
        return "embed"
    return "finalize"


def _update_task(
    session_factory,
    *,
    task_id: str,
    worker_id: str,
    expected_version: int,
    status: str | None = None,
    error_code: str | None = None,
    clear_lease: bool = False,
    trace_patch: dict[str, Any] | None = None,
) -> int | None:
    """Write one task checkpoint under the claim this Worker still holds.

    Returns the new ``state_version`` when the write landed, or ``None`` when the task is no
    longer this Worker's to write (cancelled, released, taken over): then nothing is overwritten.
    """
    with session_factory.begin() as udb:
        row = udb.get(AgentTaskRecord, task_id)
        if row is None:
            return None
        if row.status != "RUNNING" or row.lease_owner != worker_id or int(row.state_version or 0) != expected_version:
            return None
        current = dict(row.trace or {})
        if trace_patch:
            current.update(trace_patch)
        row.trace = current
        if status is not None:
            row.status = status
        if error_code is not None:
            row.error_code = error_code
        if clear_lease:
            row.lease_owner = None
            row.lease_expires_at = None
        row.state_version = int(row.state_version or 0) + 1
        new_version = int(row.state_version)
    return new_version


# ---------------------------------------------------------------------------
# Analysis audio: where the models read from, on the master clock
# ---------------------------------------------------------------------------


class _AnalysisSource:
    """The audio the analysis models hear, with its clock offset against the master."""

    def __init__(
        self,
        *,
        path: Path,
        sample_rate: int,
        samples: int,
        delay_samples: int,
        kind: str,
        vocals_rel_path: str | None = None,
    ) -> None:
        self.path = path
        self.sample_rate = int(sample_rate)
        self.samples = int(samples)
        self.delay_samples = int(delay_samples)
        self.kind = kind
        self.vocals_rel_path = vocals_rel_path

    @property
    def is_vocals(self) -> bool:
        return self.kind == "separated_vocals"


def _separation_info(trace: dict[str, Any]) -> dict[str, Any]:
    step_results = trace.get("step_results") if isinstance(trace, dict) else None
    sep = step_results.get("separate") if isinstance(step_results, dict) else None
    return dict(sep) if isinstance(sep, dict) else {}


def _analysis_source(
    settings: Settings,
    master_abs: Path,
    *,
    master_sample_rate: int,
    master_decoded_samples: int,
    trace: dict[str, Any],
) -> _AnalysisSource:
    """The analysis audio for the later stages: separated vocals when a verified copy exists."""
    sep = _separation_info(trace)
    rel = sep.get("vocals_rel_path")
    if sep.get("status") == "completed" and rel:
        path = (settings.data_dir / str(rel)).resolve()
        if path.is_relative_to(settings.data_dir.resolve()) and path.is_file():
            return _AnalysisSource(
                path=path,
                sample_rate=int(sep.get("sample_rate") or master_sample_rate),
                samples=int(sep.get("samples") or master_decoded_samples),
                delay_samples=int(sep.get("effective_delay_samples") or 0),
                kind="separated_vocals",
                vocals_rel_path=str(rel),
            )
    return _AnalysisSource(
        path=master_abs,
        sample_rate=master_sample_rate,
        samples=master_decoded_samples,
        delay_samples=0,
        kind="master_fallback",
    )


def _ffmpeg_bin(settings: Settings) -> str | None:
    return shutil.which(settings.ffmpeg_path) or settings.ffmpeg_path


def _extract_analysis_chunk(
    ffmpeg: str,
    source: _AnalysisSource,
    out_wav: Path,
    *,
    start_sample: int,
    end_sample: int,
    master_sample_rate: int,
) -> int:
    """Cut one master-sample window out of the analysis audio on the master clock.

    Returns the leading padding, in analysis-rate samples, that the sample mapping removes.
    """
    cut = derived_audio_cut_window(
        start_sample,
        end_sample,
        master_sample_rate=master_sample_rate,
        derived_sample_rate=source.sample_rate,
        delay_samples=source.delay_samples,
        derived_samples=source.samples,
    )
    if not cut["usable"]:
        raise RuntimeError("MV_AUDIO_CHUNK_OUT_OF_RANGE")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_wav.with_suffix(".tmp.wav")
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(source.path),
        "-map",
        "0:a:0",
        "-af",
        f"atrim=start_sample={cut['cut_start_sample']}:end_sample={cut['cut_end_sample']},asetpts=PTS-STARTPTS",
        "-ac",
        "1",
        "-ar",
        str(ANALYSIS_SAMPLE_RATE),
        "-acodec",
        "pcm_s16le",
        str(tmp),
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=180, check=False)
    if proc.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(
            "MV_AUDIO_CHUNK_EXTRACT_FAILED:" + proc.stderr.decode("utf-8", errors="replace")[:200]
        )
    tmp.replace(out_wav)
    return int(round(cut["leading_pad_samples"] * ANALYSIS_SAMPLE_RATE / float(source.sample_rate)))


def _compute_vocal_energy_frames(
    ffmpeg: str,
    source: _AnalysisSource,
    *,
    master_sample_rate: int,
    decoded_samples: int,
    hop_s: float = 0.04,
) -> list[dict[str, Any]]:
    """RMS frames of the analysis audio, indexed on the master sample clock."""
    if not source.path.is_file():
        return []
    probe_rate = 8000
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-i",
        str(source.path),
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        str(probe_rate),
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []
    samples = array.array("h")
    raw_len = len(proc.stdout) - (len(proc.stdout) % 2)
    samples.frombytes(proc.stdout[:raw_len])
    total = len(samples)
    if total == 0:
        return []
    hop = max(1, int(probe_rate * hop_s))
    scale = Fraction(source.sample_rate, probe_rate)
    delay = source.delay_samples
    frames: list[dict[str, Any]] = []
    for idx in range(0, total, hop):
        end = min(total, idx + hop)
        sq = sum((samples[j] / 32768.0) ** 2 for j in range(idx, end))
        rms = math.sqrt(sq / float(max(1, end - idx)))
        derived_start = int(idx * scale) - delay
        derived_end = int(end * scale) - delay
        s_master = int(round(Fraction(derived_start * master_sample_rate, source.sample_rate)))
        e_master = int(round(Fraction(derived_end * master_sample_rate, source.sample_rate)))
        s_master = max(0, min(decoded_samples, s_master))
        e_master = max(s_master + 1, min(decoded_samples, e_master))
        frames.append({"start_sample": s_master, "end_sample": e_master, "rms": round(rms, 6)})
    return frames


# ---------------------------------------------------------------------------
# Separation: one result per master, published once and reused by every lyrics edit
# ---------------------------------------------------------------------------


def _delay_policy(*, delay_samples: int, sample_rate: int, reliable: bool) -> dict[str, Any]:
    """Turn a measured separation offset into the compensation the later stages apply."""
    rate = max(1, int(sample_rate))
    delay_ms = abs(int(delay_samples)) * 1000.0 / rate
    if not reliable:
        effective, needs_manual = 0, True
        note = f"分离人声相对母带的时间偏移无法可靠测量（估计 {delay_ms:.1f} 毫秒），试听与时间建议请人工核对。"
    elif delay_ms <= DELAY_TOLERANCE_MS:
        effective, needs_manual = 0, False
        note = f"分离人声与母带时间对齐（实测偏移 {delay_ms:.1f} 毫秒）。"
    else:
        effective, needs_manual = int(delay_samples), False
        note = f"分离人声相对母带有 {delay_ms:.1f} 毫秒偏移，分析已按实测值补偿。"
    return {
        "measured_delay_samples": int(delay_samples),
        "delay_ms": round(delay_ms, 3),
        "effective_delay_samples": effective,
        "needs_manual_sync": needs_manual,
        "delay_note": note,
    }


def _separation_result(meta: dict[str, Any], vocals_rel_path: str) -> dict[str, Any]:
    sample_rate = int(meta.get("sample_rate") or 44100)
    return {
        "status": "completed",
        "vocals_rel_path": vocals_rel_path,
        "vocals_sha256": meta.get("vocals_sha256"),
        "sample_rate": sample_rate,
        "channels": int(meta.get("channels") or 2),
        "samples": int(meta.get("samples") or 0),
        "device": meta.get("device"),
        "separator_revision": meta.get("separator_revision"),
        "delay_confidence": meta.get("delay_confidence"),
        "delay_reliable": bool(meta.get("delay_reliable")),
        **_delay_policy(
            delay_samples=int(meta.get("measured_delay_samples") or 0),
            sample_rate=sample_rate,
            reliable=bool(meta.get("delay_reliable")),
        ),
    }


def _load_separation_cache(settings: Settings, sep_dir: Path) -> dict[str, Any] | None:
    """The published separation for one master, only while its bytes still hash to what was recorded."""
    meta_path = sep_dir / "vocals.meta.json"
    wav_path = sep_dir / "vocals.wav"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict) or not wav_path.is_file():
        return None
    try:
        if _sha256_file(wav_path) != meta.get("vocals_sha256"):
            return None  # corrupted or replaced: never reused, never trusted for timing
    except OSError:
        return None
    return _separation_result(meta, _rel(wav_path, settings))


def _publish_separation(
    settings: Settings,
    sep_dir: Path,
    staged_vocals: Path,
    child_result: dict[str, Any],
    *,
    master_sha256: str,
    separator_revision: str | None,
) -> dict[str, Any]:
    """Publish one master's separation under its own name; the first complete result wins."""
    sep_dir.mkdir(parents=True, exist_ok=True)
    meta_path = sep_dir / "vocals.meta.json"
    if meta_path.is_file():
        existing = _load_separation_cache(settings, sep_dir)
        if existing is not None:
            staged_vocals.unlink(missing_ok=True)
            return {**existing, "cached": True}
    sample_rate = int(child_result.get("sample_rate") or 44100)
    meta = {
        "master_sha256": master_sha256,
        "vocals_sha256": child_result.get("output_sha256"),
        "sample_rate": sample_rate,
        "channels": int(child_result.get("channels") or 2),
        "samples": int(child_result.get("samples") or 0),
        "device": child_result.get("device"),
        "measured_delay_samples": int(child_result.get("measured_delay_samples") or 0),
        "delay_reliable": bool(child_result.get("delay_reliable")),
        "delay_confidence": child_result.get("delay_confidence"),
        "separator_revision": separator_revision,
    }
    wav_path = sep_dir / "vocals.wav"
    staged_vocals.replace(wav_path)
    tmp_meta = sep_dir / "vocals.meta.json.tmp"
    tmp_meta.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    tmp_meta.replace(meta_path)
    return {**_separation_result(meta, _rel(wav_path, settings)), "cached": False}


# ---------------------------------------------------------------------------
# Stage executor: one real local model call per stage
# ---------------------------------------------------------------------------


def _default_stage_executor(
    *,
    stage: str,
    db: Session,
    settings: Settings,
    master_abs: Path,
    work_dir: Path,
    trace: dict[str, Any],
    on_child_started: Callable[[int, str, str | None], None],
) -> dict[str, Any]:
    """Execute one real local model stage using pinned models and ``sdk_child.py``."""
    readiness = mv_audio_analysis_readiness(settings)
    python_exe = _resolve_managed_python(db, settings)
    if python_exe is None:
        raise RuntimeError("MV_AUDIO_PYTHON_UNAVAILABLE")
    ffmpeg = _ffmpeg_bin(settings)
    if not ffmpeg:
        raise RuntimeError("MV_AUDIO_FFMPEG_UNAVAILABLE")

    review_dir = Path(str(readiness["review_runtime_dir"]))
    mv_overlay_dir = Path(str(readiness["mv_audio_runtime_dir"]))
    pkg_dirs = [d for d in (mv_overlay_dir, review_dir) if d.is_dir()]
    mv_catalog = load_deployment_catalog(MV_AUDIO_CATALOG)
    default_catalog = load_default_catalog()

    sample_rate = int(trace["sample_rate"])
    decoded_samples = int(trace["decoded_samples"])
    lang = str(trace.get("song_language") or "Chinese")
    chunks = plan_audio_chunks(decoded_samples, sample_rate)
    cpu_threads = min(8, os.cpu_count() or 4)
    job_name = str(trace.get("stage_job_name") or "") or None

    def child(role: str, method: str, *, root: Path, pkg: dict, versions: dict, kwargs: dict,
              execution: dict, timeout: int) -> dict[str, Any]:
        return _run_sdk_child_owned(
            python_exe=python_exe,
            package_dirs=pkg_dirs,
            request_body={
                "role": role,
                "root": str(root),
                "method": method,
                "kwargs": kwargs,
                "versions": versions,
                "package": pkg,
                "execution": execution,
            },
            timeout_s=timeout,
            on_child_started=on_child_started,
            work_dir=work_dir,
            job_name=job_name,
        )

    if stage == "separate":
        if not (
            readiness["components"].get("melband-roformer-vocals", {}).get("ready")
            and readiness.get("mv_overlay_ready")
        ):
            return {"status": "not_run", "reason": "MV_SEPARATOR_NOT_INSTALLED"}
        sep_dir = _separation_dir(settings, str(trace["project_id"]), str(trace["master_sha256"]))
        cached = _load_separation_cache(settings, sep_dir)
        if cached is not None:
            return {**cached, "cached": True}
        root, pkg = _component_package_dict(settings, mv_catalog, "melband-roformer-vocals")
        versions = _probe_versions(python_exe, pkg_dirs, ["torch"])
        staged_vocals = work_dir / "separation" / "vocals.wav"
        res = child(
            "separate",
            "separate_vocals",
            root=root,
            pkg=pkg,
            versions=versions,
            kwargs={"audio_path": str(master_abs), "output_vocals_path": str(staged_vocals)},
            execution={"device": "cuda:0", "cpu_threads": 4},
            timeout=STAGE_TIMEOUT_S["separate"],
        )
        return _publish_separation(
            settings,
            sep_dir,
            staged_vocals,
            res,
            master_sha256=str(trace["master_sha256"]),
            separator_revision=str(pkg["revision"]),
        )

    if stage.startswith("asr_chunk:") or stage.startswith("align_chunk:"):
        is_asr = stage.startswith("asr_chunk:")
        chunk_index = int(stage.split(":", 1)[1])
        if not readiness.get("review_overlay_ready"):
            return {"status": "not_run", "reason": "MV_ASR_RUNTIME_NOT_INSTALLED", "chunk_index": chunk_index}
        if is_asr and not readiness.get("asr_reused_ready"):
            return {"status": "not_run", "reason": "MV_ASR_NOT_INSTALLED", "chunk_index": chunk_index}
        if not is_asr and not readiness["components"].get("qwen3-forced-aligner-0.6b", {}).get("ready"):
            return {"status": "not_run", "reason": "MV_ALIGNER_NOT_INSTALLED", "chunk_index": chunk_index}
        source = _analysis_source(
            settings,
            master_abs,
            master_sample_rate=sample_rate,
            master_decoded_samples=decoded_samples,
            trace=trace,
        )
        chunk = chunks[chunk_index]
        # Cut afresh every time: the chunk and its clock offset never depend on an earlier stage.
        leading_pad = _extract_analysis_chunk(
            ffmpeg,
            source,
            work_dir / f"chunk_{chunk_index:03d}_16k.wav",
            start_sample=chunk.start_sample,
            end_sample=chunk.end_sample,
            master_sample_rate=sample_rate,
        )
        if is_asr:
            root, pkg = _component_package_dict(settings, default_catalog, "qwen3-asr-0.6b")
            versions = _probe_versions(python_exe, pkg_dirs, ["qwen-asr", "torch", "transformers"])
            res = child(
                "asr",
                "transcribe",
                root=root,
                pkg=pkg,
                versions=versions,
                kwargs={"audio_path": str(work_dir / f"chunk_{chunk_index:03d}_16k.wav"), "language": lang},
                execution={"device": "cpu", "dtype": "float32", "cpu_threads": cpu_threads},
                timeout=STAGE_TIMEOUT_S["asr"],
            )
            return {
                "status": "completed",
                "chunk_index": chunk_index,
                "text": str((res.get("transcript") or {}).get("text") or ""),
                "language": str((res.get("transcript") or {}).get("language") or lang),
                "audio_source": source.kind,
                "leading_pad_samples": leading_pad,
            }
        align_text = str((trace.get("chunk_align_texts") or {}).get(str(chunk_index)) or "")
        root, pkg = _component_package_dict(settings, mv_catalog, "qwen3-forced-aligner-0.6b")
        versions = _probe_versions(python_exe, pkg_dirs, ["qwen-asr", "torch", "transformers"])
        res = child(
            "align",
            "align",
            root=root,
            pkg=pkg,
            versions=versions,
            kwargs={
                "audio_path": str(work_dir / f"chunk_{chunk_index:03d}_16k.wav"),
                "text": align_text,
                "language": lang,
            },
            execution={"device": "cpu", "dtype": "float32", "cpu_threads": cpu_threads},
            timeout=STAGE_TIMEOUT_S["align"],
        )
        return {
            "status": "completed",
            "chunk_index": chunk_index,
            "words": res.get("words") or [],
            "audio_source": source.kind,
            "leading_pad_samples": leading_pad,
        }

    if stage == "embed":
        if not readiness["components"].get("campplus-cn-common", {}).get("ready"):
            return {"status": "not_run", "reason": "MV_EMBEDDER_NOT_INSTALLED"}
        windows = trace.get("embedding_windows") or []
        if not windows:
            return {"status": "completed", "observations": []}
        source = _analysis_source(
            settings,
            master_abs,
            master_sample_rate=sample_rate,
            master_decoded_samples=decoded_samples,
            trace=trace,
        )
        root, pkg = _component_package_dict(settings, mv_catalog, "campplus-cn-common")
        versions = _probe_versions(python_exe, pkg_dirs, ["torch"])
        res = child(
            "embed",
            "extract_embeddings",
            root=root,
            pkg=pkg,
            versions=versions,
            kwargs={
                "audio_path": str(source.path),
                "master_path": str(master_abs),
                "sample_rate": sample_rate,
                "windows": windows,
                "delay_samples": source.delay_samples,
            },
            execution={"device": "cpu", "cpu_threads": 4},
            timeout=STAGE_TIMEOUT_S["embed"],
        )
        return {
            "status": "completed",
            "observations": res.get("observations") or [],
            "audio_source": source.kind,
        }

    raise ValueError(f"UNKNOWN_MV_ANALYSIS_STAGE:{stage}")


# ---------------------------------------------------------------------------
# Result: turn the stage checkpoints into one immutable report
# ---------------------------------------------------------------------------


def _aligned_tokens(
    trace: dict[str, Any],
    doc: Any,
    chunks: list[AudioChunkSpec],
    *,
    master_sha256: str,
    master_sample_rate: int,
    master_decoded_samples: int,
) -> list[dict[str, Any]]:
    """All chunk alignments mapped onto exact lyrics tokens on the master sample clock."""
    align_chunks = trace.get("align_chunks") or {}
    per_chunk: list[list[dict[str, Any]]] = []
    for raw in trace.get("chunk_assignments") or []:
        stored = align_chunks.get(str(raw["chunk_index"])) or {}
        words = stored.get("words") if isinstance(stored, dict) else stored
        if not words or not raw.get("line_indices"):
            continue
        chunk = chunks[int(raw["chunk_index"])]
        assignment = ChunkLyricsAssignment(
            chunk_index=chunk.chunk_index,
            line_indices=tuple(raw["line_indices"]),
            token_start=int(raw["token_start"]),
            token_end=int(raw["token_end"]),
            align_text=str((trace.get("chunk_align_texts") or {}).get(str(chunk.chunk_index), "")),
            method=str(raw.get("method") or "chunk"),
            match_ratio=raw.get("match_ratio"),
            warnings=tuple(raw.get("warnings") or ()),
        )
        mapping = AudioSampleMapping(
            master_sha256=master_sha256,
            master_sample_rate=master_sample_rate,
            master_decoded_samples=master_decoded_samples,
            analysis_sample_rate=ANALYSIS_SAMPLE_RATE,
            analysis_channels=1,
            analysis_samples=int(round(chunk.duration_s(master_sample_rate) * ANALYSIS_SAMPLE_RATE)),
            master_start_sample=chunk.start_sample,
            master_end_sample=chunk.end_sample,
            leading_pad_samples=int(stored.get("leading_pad_samples") or 0) if isinstance(stored, dict) else 0,
            chunk_index=chunk.chunk_index,
            keep_start_sample=chunk.keep_start_sample,
            keep_end_sample=chunk.keep_end_sample,
        )
        per_chunk.append(match_chunk_words_to_tokens(words, doc, assignment, mapping))
    return merge_chunk_word_alignments(per_chunk)


def _embedding_window_specs(
    trace: dict[str, Any],
    chunks: list[AudioChunkSpec],
    *,
    master: MVMusicMaster,
    mv_proj: MVProject,
    settings: Settings,
    source: _AnalysisSource,
) -> list[dict[str, Any]]:
    """Short candidate windows over aligned lyric lines and over unaligned vocal activity."""
    sample_rate, decoded_samples = master.sample_rate, master.decoded_samples
    doc = normalize_lyrics_for_alignment(
        str(trace.get("effective_lyrics_text") or ""), sample_rate=sample_rate, decoded_samples=decoded_samples
    )
    aggregate = aggregate_words_to_lines(
        doc,
        _aligned_tokens(
            trace, doc, chunks, master_sha256=master.sha256, master_sample_rate=sample_rate,
            master_decoded_samples=decoded_samples,
        ),
        sample_rate=sample_rate,
        decoded_samples=decoded_samples,
        fps_num=mv_proj.fps_num,
        fps_den=mv_proj.fps_den,
    )
    ffmpeg = _ffmpeg_bin(settings)
    frames = _compute_vocal_energy_frames(
        ffmpeg, source, master_sample_rate=sample_rate, decoded_samples=decoded_samples
    ) if ffmpeg else []
    vocal_activity = detect_vocal_activity_intervals(frames, sample_rate=sample_rate, decoded_samples=decoded_samples)
    specs = build_embedding_windows(
        lyric_lines=aggregate["lines"],
        vocal_activity_intervals=vocal_activity,
        sample_rate=sample_rate,
        decoded_samples=decoded_samples,
    )
    return [
        {
            "window_id": w.window_id,
            "start_sample": w.start_sample,
            "end_sample": w.end_sample,
            "line_id": w.line_id,
            "source_kind": w.source_kind,
        }
        for w in specs
    ]


def _build_report(
    trace: dict[str, Any],
    *,
    task_id: str,
    master: MVMusicMaster,
    mv_proj: MVProject,
    chunks: list[AudioChunkSpec],
    source: _AnalysisSource,
    settings: Settings,
    work_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    sample_rate = master.sample_rate
    decoded_samples = master.decoded_samples
    step_results = _task_step_results(trace)
    lyrics_text = str(trace.get("lyrics_text") or "")
    effective = str(trace.get("effective_lyrics_text") or "")
    asr_chunks = trace.get("asr_chunks") or {}
    asr_draft = merge_chunk_transcripts(
        [str((asr_chunks.get(str(c.chunk_index)) or {}).get("text") or "") for c in chunks]
    )

    ffmpeg = _ffmpeg_bin(settings)
    frames = _compute_vocal_energy_frames(ffmpeg, source, master_sample_rate=sample_rate,
                                          decoded_samples=decoded_samples) if ffmpeg else []
    vocal_activity = detect_vocal_activity_intervals(frames, sample_rate=sample_rate, decoded_samples=decoded_samples)

    doc = normalize_lyrics_for_alignment(effective, sample_rate=sample_rate, decoded_samples=decoded_samples)
    tokens = _aligned_tokens(
        trace, doc, chunks, master_sha256=master.sha256, master_sample_rate=sample_rate,
        master_decoded_samples=decoded_samples,
    )
    aggregate = aggregate_words_to_lines(
        doc,
        tokens,
        sample_rate=sample_rate,
        decoded_samples=decoded_samples,
        vocal_activity_intervals=vocal_activity,
        fps_num=mv_proj.fps_num,
        fps_den=mv_proj.fps_den,
        origin="forced_alignment" if tokens else ("lrc_anchor_only" if doc.lines and doc.is_lrc else "unaligned"),
    )
    clustering = cluster_singer_embeddings(
        trace.get("embedding_observations") or [],
        sample_rate=sample_rate,
        model_id="campplus-cn-common",
        preprocess_version=CAMPPLUS_PREPROCESS_VERSION,
        identity_namespace=task_id,
    )

    final_path = work_dir / "final_report.json"
    derived_files = [final_path]
    if source.is_vocals:
        derived_files.extend([source.path, source.path.parent / "vocals.meta.json"])
    derived: dict[str, Any] = {
        "analysis_dir": _rel(work_dir, settings),
        "vocals_path": source.vocals_rel_path,
        "final_report_path": _rel(final_path, settings),
        "files": sorted({_rel(p, settings) for p in derived_files if p is not None and p.is_file()}),
    }
    sep = _separation_info(trace)
    derived.update(
        {
            "vocals_sha256": sep.get("vocals_sha256"),
            "vocals_sample_rate": sep.get("sample_rate"),
            "measured_delay_samples": sep.get("measured_delay_samples"),
            "effective_delay_samples": sep.get("effective_delay_samples"),
            "needs_manual_sync": bool(sep.get("needs_manual_sync")),
        }
    )

    report: dict[str, Any] = {
        "schema_version": MV_ANALYSIS_SCHEMA_VERSION,
        "input_sha256": None,  # filled by the caller with the task's own input identity
        "source_task_id": task_id,
        "master_sha256": master.sha256,
        "sample_rate": sample_rate,
        "decoded_samples": decoded_samples,
        "lyrics_origin": "user_lyrics" if lyrics_text.strip() else "asr_draft",
        "lyrics_source_text": effective,
        "asr_draft_text": asr_draft or None,
        "chunks": [c.to_dict(sample_rate) for c in chunks],
        "steps": step_results,
        "lyric_lines": aggregate["lines"],
        "alignment_summary": aggregate["summary"],
        "alignment_warnings": [*doc.lrc_warnings, *(trace.get("assignment_warnings") or []), *aggregate["warnings"]],
        "vocal_activity_intervals": [
            {
                "start_sample": s,
                "end_sample": e,
                "start_s": master_sample_to_seconds(s, sample_rate),
                "end_s": master_sample_to_seconds(e, sample_rate),
            }
            for s, e in vocal_activity
        ],
        "embedding_model": {
            "model_id": clustering["model_id"],
            "preprocess_version": clustering["preprocess_version"],
        },
        "clusters": clustering["clusters"],
        "cluster_centroids": clustering["cluster_centroids"],
        "vocal_spans": clustering["vocal_spans"],
        "clustering_summary": clustering["summary"],
        "clustering_thresholds": clustering["thresholds"],
        "audio_source": source.kind,
        "separation_delay": {
            "measured_delay_samples": sep.get("measured_delay_samples"),
            "delay_ms": sep.get("delay_ms"),
            "effective_delay_samples": sep.get("effective_delay_samples"),
            "delay_reliable": sep.get("delay_reliable"),
            "needs_manual_sync": bool(sep.get("needs_manual_sync")),
            "note": sep.get("delay_note"),
        },
        "needs_manual_sync": bool(sep.get("needs_manual_sync")),
        "advisory": True,
        "note": "分析结果仅作创作建议，不会自动采用或改动已锁定片段。",
    }
    return report, derived


def _cleanup_intermediates(work_dir: Path) -> None:
    """Remove the per-stage chunk extracts; only the report and the shared vocals stay owned."""
    for pattern in ("chunk_*.wav", "*.tmp.wav", "chunk_*.wav.tmp.wav"):
        for path in work_dir.glob(pattern):
            path.unlink(missing_ok=True)
    staging = work_dir / "separation"
    if staging.is_dir():
        shutil.rmtree(staging, ignore_errors=True)


def _has_suggestions(report: dict[str, Any]) -> bool:
    lines_with_time = [ln for ln in report.get("lyric_lines") or [] if ln.get("start_sample") is not None]
    return bool(lines_with_time or report.get("vocal_spans"))


def _persist_final_analysis(
    db: Session,
    *,
    task: AgentTaskRecord,
    master: MVMusicMaster,
    report: dict[str, Any],
    derived: dict[str, Any],
) -> MVMusicAnalysis:
    """Persist one immutable ``MVMusicAnalysis`` row for ``task`` idempotently."""
    existing = db.scalar(select(MVMusicAnalysis).where(MVMusicAnalysis.source_task_id == task.id))
    if existing is not None:
        return existing

    # The waveform / energy / beats of the lightweight analysis stay the ones the workbench
    # already shows for this master; the enhanced row only adds the structured suggestions.
    base_light = db.scalar(
        select(MVMusicAnalysis)
        .where(MVMusicAnalysis.master_id == master.id, MVMusicAnalysis.analyzer_name == "ffmpeg_energy_v1")
        .order_by(MVMusicAnalysis.created_at.desc())
        .limit(1)
    )
    row = MVMusicAnalysis(
        project_id=task.project_id,
        master_id=master.id,
        analyzer_name="mv_lyrics_singer_v1",
        analyzer_version=MV_ANALYSIS_ADAPTER_VERSION,
        status="READY",
        waveform_peaks_json=list(base_light.waveform_peaks_json) if base_light else [],
        energy_curve_json=list(base_light.energy_curve_json) if base_light else [],
        candidate_silences_json=list(base_light.candidate_silences_json) if base_light else [],
        candidate_beats_json=list(base_light.candidate_beats_json) if base_light else [],
        candidate_sections_json=list(base_light.candidate_sections_json) if base_light else [],
        lyrics_cues_json=parse_lrc_lyrics(
            str((task.trace or {}).get("lyrics_text") or ""),
            sample_rate=master.sample_rate,
            decoded_samples=master.decoded_samples,
        ),
        estimated_bpm=base_light.estimated_bpm if base_light else None,
        source_task_id=task.id,
        input_sha256=task.input_hash,
        schema_version=MV_ANALYSIS_SCHEMA_VERSION,
        report_json=report,
        derived_artifacts_json=derived,
        created_at=utcnow(),
    )
    db.add(row)
    db.flush()
    return row


def _try_commit_final_artifact(db: Session, task: AgentTaskRecord, settings: Settings) -> bool:
    """The report file was finished but the database write was not: verify it, then commit it once."""
    trace = dict(task.trace or {})
    final_file = _analysis_dir(settings, task.project_id, task.input_hash) / "final_report.json"
    try:
        cached = json.loads(final_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(cached, dict) or cached.get("input_sha256") != task.input_hash:
        return False
    report, derived = cached.get("report"), dict(cached.get("derived") or {})
    master = db.get(MVMusicMaster, trace.get("master_id"))
    if not isinstance(report, dict) or master is None:
        return False
    vocals_rel = derived.get("vocals_path")
    if vocals_rel:
        vocals = settings.data_dir / str(vocals_rel)
        # A derived file that is gone or no longer hashes right is dropped, never claimed.
        if not vocals.is_file() or _sha256_file(vocals) != derived.get("vocals_sha256"):
            derived["vocals_path"] = None
            derived["files"] = [p for p in derived.get("files") or [] if p != vocals_rel]
            derived["vocals_available"] = False
    row = _persist_final_analysis(db, task=task, master=master, report=report, derived=derived)
    for key in ("child_pid", "child_birth", "child_job_name", "stage_lease_id", "stage_job_name"):
        trace.pop(key, None)
    trace.update(
        {
            "stage": "COMPLETED",
            "analysis_id": row.id,
            "recovery_note": "committed_from_verified_artifact",
            "progress_message": "已从本地校验过的结果恢复完成分析，没有重新运行模型。",
        }
    )
    task.trace = trace
    task.status = "COMPLETED"
    task.lease_owner = None
    task.lease_expires_at = None
    task.state_version = int(task.state_version or 0) + 1
    db.flush()
    return True


def _retire(db: Session, task: AgentTaskRecord, *, status: str, code: str, message: str) -> None:
    trace = dict(task.trace or {})
    for key in ("child_pid", "child_birth", "child_job_name", "stage_lease_id", "stage_job_name"):
        trace.pop(key, None)
    trace["stage"] = status
    trace["progress_message"] = message
    task.trace = trace
    task.status = status
    task.error_code = code
    task.lease_owner = None
    task.lease_expires_at = None
    task.state_version = int(task.state_version or 0) + 1
    db.flush()


def _finalize_task(
    session_factory,
    settings: Settings,
    *,
    task_id: str,
    worker_id: str,
    input_sha: str,
    trace: dict[str, Any],
    chunks: list[AudioChunkSpec],
    master: MVMusicMaster,
    master_abs: Path,
    mv_proj: MVProject,
    work_dir: Path,
    write: Callable[..., bool],
    version: int,
) -> str | None:
    """Build the one immutable report of a task and commit it with the task's own status."""
    work_dir.mkdir(parents=True, exist_ok=True)
    source = _analysis_source(
        settings, master_abs, master_sample_rate=master.sample_rate,
        master_decoded_samples=master.decoded_samples, trace=trace,
    )
    report, derived = _build_report(
        trace, task_id=task_id, master=master, mv_proj=mv_proj, chunks=chunks, source=source,
        settings=settings, work_dir=work_dir,
    )
    report["input_sha256"] = input_sha
    step_results = dict(report["steps"])
    child_keys = {"child_pid": None, "child_birth": None, "child_job_name": None}

    if not any(r.get("status") == "completed" for r in step_results.values()) and not _has_suggestions(report):
        _cleanup_intermediates(work_dir)
        write(
            status="FAILED",
            error_code="MV_AUDIO_ANALYSIS_NO_RESULT",
            clear_lease=True,
            trace_patch={
                **child_keys,
                "master_verified": True,
                "stage": "FAILED",
                "progress_message": "没有可用的分析结果：本机模型未安装或未能识别这段音频。仍可手动排片与拍摄。",
            },
        )
        return f"mv-audio-analysis:no-result:{task_id}"

    final_path = work_dir / "final_report.json"
    pending = work_dir / "final_report.json.tmp"
    pending.write_text(
        json.dumps({"input_sha256": input_sha, "report": report, "derived": derived}, ensure_ascii=False),
        encoding="utf-8",
    )
    pending.replace(final_path)
    _cleanup_intermediates(work_dir)

    if _has_suggestions(report):
        message = "已完成歌词时间与演唱者簇建议，请在排片页试听、修正并按需采用。"
    else:
        message = "分析已结束，但没有得到可用的歌词时间或声部建议（请检查歌词内容或模型安装）。仍可手动排片与拍摄。"

    # The analysis row and the task's final status commit together, under the claim still held.
    with session_factory.begin() as fdb:
        row = fdb.get(AgentTaskRecord, task_id)
        still_owned = (
            row is not None
            and row.status == "RUNNING"
            and row.lease_owner == worker_id
            and int(row.state_version or 0) == version
        )
        if not still_owned:
            return None  # cancelled or released while the report was being written: leave the file for recovery
        analysis = _persist_final_analysis(fdb, task=row, master=master, report=report, derived=derived)
        done = dict(row.trace or {})
        done.update({**child_keys, "master_verified": True, "stage": "COMPLETED", "analysis_id": analysis.id,
                     "progress_message": message})
        row.trace = done
        row.status = "COMPLETED"
        row.lease_owner = None
        row.lease_expires_at = None
        row.state_version = int(row.state_version or 0) + 1
    return f"mv-audio-analysis:completed:{task_id}"


def _cancel_requested(session_factory, task_id: str) -> bool:
    with session_factory() as db:
        row = db.get(AgentTaskRecord, task_id)
        return bool((row.trace or {}).get("cancel_requested")) if row is not None else True


def advance_mv_audio_analysis(
    session_factory,
    settings: Settings,
    worker_id: str,
    *,
    stage_executor: StageExecutor | None = None,
) -> str | None:
    """Advance ONE bounded stage of ONE queued/resumable MV audio analysis task.

    Called from the resident Worker's pre-runtime tick, so analysis works without an H3 runtime.
    Always yields after one bounded stage or chunk, so H3 and the other queues are never starved.
    """
    now = utcnow()

    # 1. Settle tasks whose owning Worker is provably gone: never preempt a live or unreadable child.
    with session_factory() as db:
        for stale in db.scalars(
            select(AgentTaskRecord).where(
                AgentTaskRecord.role_id == MV_AUDIO_ANALYSIS_ROLE,
                AgentTaskRecord.status == "RUNNING",
            )
        ).all():
            if stale.id in _IN_FLIGHT:
                continue
            trace = dict(stale.trace or {})
            lease_live = stale.lease_expires_at is not None and stale.lease_expires_at > now
            if lease_live and not _owner_process_gone(trace):
                continue
            alive, detail = _check_owned_child_alive(trace)
            if alive:
                note = f"child_alive_or_unverifiable:{detail}"
                if trace.get("recovery_note") != note:
                    trace["recovery_note"] = note
                    stale.trace = trace
                    db.commit()
                continue
            if _try_commit_final_artifact(db, stale, settings):
                db.commit()
                return f"mv-audio-analysis:recovered:{stale.id}"
            for key in ("child_pid", "child_birth", "child_job_name", "stage_lease_id", "stage_job_name"):
                trace.pop(key, None)
            trace.update(
                {
                    "stage": "QUEUED",
                    "recovery_note": "resumed_from_checkpoint",
                    "progress_message": "检测到上次任务中断，已确认子进程退出并从断点续跑。",
                }
            )
            stale.trace = trace
            stale.status = "QUEUED"
            stale.lease_owner = None
            stale.lease_expires_at = None
            stale.state_version = int(stale.state_version or 0) + 1
            db.commit()
            return f"mv-audio-analysis:resumed:{stale.id}"

    # 2. Claim the oldest queued task for exactly one stage.
    with session_factory.begin() as db:
        task = db.scalar(
            select(AgentTaskRecord)
            .where(
                AgentTaskRecord.role_id == MV_AUDIO_ANALYSIS_ROLE,
                AgentTaskRecord.status == "QUEUED",
            )
            .order_by(AgentTaskRecord.created_at.asc())
            .limit(1)
        )
        if task is None:
            return None
        task_id, project_id, input_sha = task.id, task.project_id, task.input_hash
        trace = dict(task.trace or {})
        if trace.get("cancel_requested"):
            _retire(db, task, status="CANCELLED", code="CANCELLED_BY_USER", message="已取消本机音频分析。")
            return f"mv-audio-analysis:cancelled:{task_id}"
        master = db.get(MVMusicMaster, trace.get("master_id"))
        mv_proj = db.get(MVProject, project_id)
        if master is None or mv_proj is None:
            _retire(
                db, task, status="FAILED", code="MV_MASTER_NOT_FOUND",
                message="母带或作品已不存在，本机音频分析已结束；手动排片与拍摄不受影响。",
            )
            return f"mv-audio-analysis:failed:{task_id}"
        current_sha = _analysis_input_sha256(
            db,
            settings,
            project_id=project_id,
            master=master,
            lyrics_text=mv_proj.lyrics_text or "",
            song_language=mv_proj.song_language or "Chinese",
            enabled_steps=trace.get("enabled_steps") or None,
        )
        if current_sha != input_sha:
            _retire(
                db, task, status="CANCELLED", code=SUPERSEDED_CODE,
                message="歌词或母带已更新，本次分析对应的输入已不是当前输入。",
            )
            return f"mv-audio-analysis:superseded:{task_id}"
        # Queued work for inputs that are no longer current never spends a local model stage.
        for sibling in db.scalars(
            select(AgentTaskRecord).where(
                AgentTaskRecord.role_id == MV_AUDIO_ANALYSIS_ROLE,
                AgentTaskRecord.project_id == project_id,
                AgentTaskRecord.status == "QUEUED",
                AgentTaskRecord.input_hash != current_sha,
            )
        ).all():
            _retire(
                db, sibling, status="CANCELLED", code=SUPERSEDED_CODE,
                message="歌词或母带已更新，本次排队中的分析已被当前输入取代。",
            )

        chunks = plan_audio_chunks(master.decoded_samples, master.sample_rate)
        trace = _refresh_alignment_plan(
            trace, chunks=chunks, sample_rate=master.sample_rate, decoded_samples=master.decoded_samples
        )
        stage = plan_next_stage(trace, chunks)
        if stage != "finalize" and _any_active_resource_lease(db):
            return None  # the local model ledger is busy: stay queued, never a failure
        owner_pid = os.getpid()
        try:
            owner_birth = process_identity(owner_pid)
        except Exception:  # noqa: BLE001
            owner_birth = None
        trace["owner"] = {
            "worker_id": worker_id,
            "pid": owner_pid,
            "birth": str(owner_birth) if owner_birth else None,
        }
        trace["stage"] = stage
        claimed_version = int(task.state_version or 0) + 1
        task.status = "RUNNING"
        task.lease_owner = worker_id
        task.lease_expires_at = now + timedelta(
            seconds=STAGE_TIMEOUT_S[_stage_family(stage)] + LEASE_MARGIN_S
        )
        task.state_version = claimed_version
        task.trace = trace

    _IN_FLIGHT.add(task_id)
    version = claimed_version

    def write(**kwargs: Any) -> bool:
        nonlocal version
        new_version = _update_task(
            session_factory, task_id=task_id, worker_id=worker_id, expected_version=version, **kwargs
        )
        if new_version is None:
            return False  # no longer this Worker's task (cancelled, released or taken over)
        version = new_version
        return True

    try:
        work_dir = _analysis_dir(settings, project_id, input_sha)
        master_abs = (settings.data_dir / master.storage_path).resolve()
        if not trace.get("master_verified"):
            if not master_abs.is_file() or _sha256_file(master_abs) != master.sha256:
                write(
                    status="FAILED",
                    error_code="MV_MASTER_HASH_MISMATCH",
                    clear_lease=True,
                    trace_patch={
                        "stage": "FAILED",
                        "progress_message": "母带文件与登记的内容不一致，分析未启动。仍可手动排片与拍摄。",
                    },
                )
                return f"mv-audio-analysis:failed:{task_id}"

        if stage == "finalize":
            return _finalize_task(
                session_factory,
                settings,
                task_id=task_id,
                worker_id=worker_id,
                input_sha=input_sha,
                trace=trace,
                chunks=chunks,
                master=master,
                master_abs=master_abs,
                mv_proj=mv_proj,
                work_dir=work_dir,
                write=write,
                version=version,
            )

        family = _stage_family(stage)
        executor = stage_executor or _default_stage_executor

        def _on_child_started(pid: int, birth: str, job_name: str | None) -> None:
            write(trace_patch={"child_pid": pid, "child_birth": birth, "child_job_name": job_name})

        try:
            with resource_slot(
                session_factory,
                f"{LEASE_OWNER_PREFIX}:{task_id}:{stage}",
                STAGE_BUDGET_MB[family],
                wait_seconds=0,
            ) as lease_id:
                # The lease id and the job name go on record before any child exists.
                if not write(
                    trace_patch={
                        "stage_lease_id": lease_id,
                        "stage_job_name": mv_audio_stage_job_name(task_id, lease_id),
                        "master_verified": True,
                    }
                ):
                    return None
                if _cancel_requested(session_factory, task_id):
                    return None  # the cancel itself settles the task; no child is started
                work_dir.mkdir(parents=True, exist_ok=True)
                if stage == "embed":
                    # Windows are planned from the checkpoints so far, on the master clock.
                    trace["embedding_windows"] = _embedding_window_specs(
                        trace,
                        chunks,
                        master=master,
                        mv_proj=mv_proj,
                        settings=settings,
                        source=_analysis_source(
                            settings, master_abs, master_sample_rate=master.sample_rate,
                            master_decoded_samples=master.decoded_samples, trace=trace,
                        ),
                    )
                with session_factory() as edb:
                    result = executor(
                        stage=stage,
                        db=edb,
                        settings=settings,
                        master_abs=master_abs,
                        work_dir=work_dir,
                        trace=trace,
                        on_child_started=_on_child_started,
                    )
        except HTTPException as exc:
            if exc.status_code == 409 and "GPU_BUSY" in str(exc.detail):
                write(
                    status="QUEUED",
                    clear_lease=True,
                    trace_patch={
                        "progress_message": "本机显卡正忙于其他任务，排队等待空闲后继续分析。",
                        "child_pid": None,
                        "child_birth": None,
                        "child_job_name": None,
                    },
                )
                return None
            raise
        except Exception as exc:  # noqa: BLE001 - a failed stage is recorded as what it is
            logger.warning("mv_audio_analysis_stage_failed task=%s stage=%s error=%s", task_id, stage, exc)
            error = f"{type(exc).__name__}: {str(exc)[:300]}"
            step_results = _task_step_results(trace)
            if stage == "separate":
                # Separation is an input refinement, not the analysis itself: say it failed and
                # continue on the declared master-audio route, with the source shown as such.
                completed = list(trace.get("completed_stages") or []) + ["separate"]
                step_results["separate"] = {"status": "failed", "error": error[:400]}
                write(
                    status="QUEUED",
                    clear_lease=True,
                    trace_patch={
                        "completed_stages": completed,
                        "step_results": step_results,
                        "stage": "separate_failed_fallback",
                        "progress_message": "人声分离失败，已改用原母带继续分析（分离人声不可用于试听）。",
                        "child_pid": None,
                        "child_birth": None,
                        "child_job_name": None,
                    },
                )
                return f"mv-audio-analysis:separate-fallback:{task_id}"
            settled_chunks = [
                key for key in trace.get("completed_stages") or [] if key.startswith(f"{family}_chunk:")
            ]
            if family in {"asr", "align"} and not settled_chunks:
                write(
                    status="FAILED",
                    error_code=f"MV_{family.upper()}_STAGE_FAILED",
                    clear_lease=True,
                    trace_patch={
                        "stage": "FAILED",
                        "error_detail": error[:400],
                        "progress_message": f"本机音频分析失败（{type(exc).__name__}），仍可手动排片与拍摄。",
                        "child_pid": None,
                        "child_birth": None,
                        "child_job_name": None,
                    },
                )
                return f"mv-audio-analysis:failed:{task_id}"
            # A later chunk that fails leaves the others usable: record it and keep going.
            chunk_index = stage.split(":", 1)[1] if ":" in stage else None
            step_results[family] = {"status": "failed", "chunk_index": chunk_index, "error": error[:400]}
            completed = list(trace.get("completed_stages") or []) + [stage]
            write(
                status="QUEUED",
                clear_lease=True,
                trace_patch={
                    "completed_stages": completed,
                    "step_results": step_results,
                    "stage": f"{stage}_failed_partial",
                    "progress_message": "其中一段音频未能完成本机分析，其余部分继续；仍可手动排片与拍摄。",
                    "child_pid": None,
                    "child_birth": None,
                    "child_job_name": None,
                },
            )
            return f"mv-audio-analysis:{stage}-partial:{task_id}"

        # 4. Checkpoint the stage outcome and return the task to the queue for the next tick.
        completed = list(trace.get("completed_stages") or []) + [stage]
        step_results = _task_step_results(trace)
        asr_chunks = dict(trace.get("asr_chunks") or {})
        align_chunks = dict(trace.get("align_chunks") or {})
        patch: dict[str, Any] = {"child_pid": None, "child_birth": None, "child_job_name": None}
        total_chunks = len(chunks)

        if stage == "separate":
            step_results["separate"] = dict(result)
            if result.get("status") == "completed":
                message = "已完成人声分离，正在准备歌词对齐。"
            else:
                message = "未启用或未安装人声分离，将继续使用原母带进行候选分析。"
        elif stage.startswith("asr_chunk:"):
            index = str(result.get("chunk_index", stage.split(":", 1)[1]))
            asr_chunks[index] = {"text": str(result.get("text") or ""), "audio_source": result.get("audio_source")}
            step_results["asr"] = {
                "status": str(result.get("status") or "completed"),
                "chunks_done": len(asr_chunks),
                "audio_source": result.get("audio_source"),
                **({"reason": result["reason"]} if result.get("reason") else {}),
            }
            message = f"正在转写歌词草稿（第 {int(index) + 1}/{total_chunks} 段）。"
        elif stage.startswith("align_chunk:"):
            index = str(result.get("chunk_index", stage.split(":", 1)[1]))
            align_chunks[index] = {
                "words": result.get("words") or [],
                "leading_pad_samples": int(result.get("leading_pad_samples") or 0),
                "audio_source": result.get("audio_source"),
            }
            step_results["align"] = {
                "status": str(result.get("status") or "completed"),
                "chunks_done": len(align_chunks),
                "audio_source": result.get("audio_source"),
                **({"reason": result["reason"]} if result.get("reason") else {}),
            }
            message = f"正在对齐歌词时间（第 {int(index) + 1}/{total_chunks} 段）。"
        else:
            patch["embedding_observations"] = result.get("observations") or []
            patch["embedding_windows"] = trace.get("embedding_windows")
            step_results["embedding"] = {
                "status": str(result.get("status") or "completed"),
                "window_count": len(result.get("observations") or []),
                "audio_source": result.get("audio_source"),
                **({"reason": result["reason"]} if result.get("reason") else {}),
            }
            message = "已提取演唱者声纹候选，正在汇总建议。"

        cancel_requested = _cancel_requested(session_factory, task_id)
        patch.update(
            {
                "completed_stages": completed,
                "step_results": step_results,
                "asr_chunks": asr_chunks,
                "align_chunks": align_chunks,
                "stage": "CANCELLED" if cancel_requested else stage,
                "progress_message": "已取消本机音频分析。" if cancel_requested else message,
            }
        )
        write(
            status="CANCELLED" if cancel_requested else "QUEUED",
            error_code="CANCELLED_BY_USER" if cancel_requested else None,
            clear_lease=True,
            trace_patch=patch,
        )
        return f"mv-audio-analysis:{stage}:{task_id}"
    finally:
        _IN_FLIGHT.discard(task_id)


# ---------------------------------------------------------------------------
# Read projections: the one ``audio_analysis`` block every surface shows
# ---------------------------------------------------------------------------


def audio_analysis_overview(
    db: Session,
    *,
    project_id: str,
    mv_proj: MVProject,
    master: MVMusicMaster | None,
    tl: Any,
    settings: Settings | None,
) -> dict[str, Any]:
    """Capability, the task of the *current* input, the current result, and cast migration hints.

    A result or task for another master or another lyrics version is never shown as current:
    the input identity is recomputed here on every read.
    """
    capability: dict[str, Any] = {"status": "UNKNOWN", "optional": True, "missing": []}
    enhanced: MVMusicAnalysis | None = None
    input_sha: str | None = None
    task: AgentTaskRecord | None = None
    if settings is not None:
        try:
            readiness = mv_audio_analysis_readiness(settings)
            capability = {
                "status": readiness.get("status"),
                "optional": True,
                "code": readiness.get("code"),
                "missing": [str(m) for m in readiness.get("missing") or []],
                "model_files_present": readiness.get("model_files_present", 0),
                "model_files_expected": readiness.get("model_files_expected", 0),
                "asr_reused_ready": bool(readiness.get("asr_reused_ready")),
            }
        except Exception:  # noqa: BLE001 - readiness is advisory; never break the workbench overview
            logger.warning("mv_audio_readiness_unavailable")
    if master is not None and settings is not None:
        try:
            enhanced, input_sha = current_mv_analysis_for_input(
                db,
                project_id=project_id,
                master=master,
                lyrics_text=mv_proj.lyrics_text or "",
                song_language=mv_proj.song_language or "Chinese",
                settings=settings,
            )
            if input_sha:
                task = active_mv_audio_task(db, project_id, input_sha256=input_sha)
        except Exception:  # noqa: BLE001
            logger.warning("mv_audio_current_analysis_unavailable")
            enhanced, input_sha, task = None, None, None

    adopted = tl.music_performance_json if (tl is not None and isinstance(tl.music_performance_json, dict)) else None
    migration: dict[str, Any] = {}
    report = enhanced.report_json if enhanced is not None and isinstance(enhanced.report_json, dict) else None
    if report is not None and adopted is not None and adopted.get("source_analysis_id") != enhanced.id:
        from shine.mv.singer_analysis import suggest_cast_map_migration

        migration = suggest_cast_map_migration(
            previous_vocal_spans=adopted.get("vocal_spans") or [],
            previous_cast_map=adopted.get("singer_cast_map") or {},
            new_vocal_spans=report.get("vocal_spans") or [],
        )

    vocals_url = None
    vocals_offset_s = 0.0
    derived = enhanced.derived_artifacts_json if enhanced is not None else None
    if isinstance(derived, dict) and derived.get("vocals_path"):
        vocals_url = f"/api/v1/mv/projects/{project_id}/analyses/{enhanced.id}/vocals"
        if derived.get("vocals_sample_rate"):
            vocals_offset_s = int(derived.get("effective_delay_samples") or 0) / int(derived["vocals_sample_rate"])
    return {
        "capability_ready": capability.get("status") == "READY",
        "capability_readiness": capability,
        "current_input_sha256": input_sha,
        "lyrics_sha256": hashlib.sha256((mv_proj.lyrics_text or "").encode("utf-8")).hexdigest(),
        "task": (
            {
                "id": task.id,
                "status": task.status,
                "input_sha256": task.input_hash,
                "stage": (task.trace or {}).get("stage"),
                "progress_message": (task.trace or {}).get("progress_message"),
                "step_results": (task.trace or {}).get("step_results") or {},
                "error_code": task.error_code,
                "error_detail": (task.trace or {}).get("error_detail"),
                "analysis_id": (task.trace or {}).get("analysis_id"),
                "created_at": task.created_at.isoformat() + "Z",
            }
            if task is not None
            else None
        ),
        "current_analysis": (
            {
                "id": enhanced.id,
                "source_task_id": enhanced.source_task_id,
                "input_sha256": enhanced.input_sha256,
                "schema_version": enhanced.schema_version,
                "status": enhanced.status,
                "report": report,
                "vocals_media_url": vocals_url,
                "vocals_offset_s": vocals_offset_s,
                "created_at": enhanced.created_at.isoformat() + "Z",
            }
            if enhanced is not None
            else None
        ),
        "cast_migration_suggestions": migration,
    }


def suggest_singer_anchor(
    db: Session,
    *,
    project_id: str,
    analysis_id: str,
    start_sample: int,
    end_sample: int,
) -> dict[str, Any]:
    """Compare one user-chosen stretch of this song with the analysis' singer clusters.

    The stretch is the user's own reference ("this is singer A here").  Its embedding is the mean
    of the analysis windows that fall inside it, so no model runs and nothing leaves the machine.
    A cosine score is a candidate hint, never a probability or an identity.
    """
    analysis = db.get(MVMusicAnalysis, analysis_id)
    if analysis is None or analysis.project_id != project_id or not isinstance(analysis.report_json, dict):
        raise HTTPException(404, {"code": "MV_ANALYSIS_NOT_FOUND", "message": "未找到对应的歌词与声部分析结果。"})
    if end_sample <= start_sample or start_sample < 0:
        raise HTTPException(400, {"code": "MV_ANCHOR_SPAN_INVALID", "message": "参考片段的起止时间无效。"})
    task = db.get(AgentTaskRecord, analysis.source_task_id) if analysis.source_task_id else None
    observations = (task.trace or {}).get("embedding_observations") or [] if task is not None else []
    inside = [
        obs
        for obs in observations
        if isinstance(obs, dict)
        and obs.get("embedding")
        and start_sample <= (int(obs.get("start_sample", 0)) + int(obs.get("end_sample", 0))) // 2 < end_sample
    ]
    if not inside:
        raise HTTPException(
            409,
            {
                "code": "MV_ANCHOR_NO_EMBEDDING",
                "message": "这一段没有可用的声纹窗口，请选择更长、或已被识别为演唱的区间作为参考片段。",
            },
        )
    dim = len(inside[0]["embedding"])
    vectors = [obs["embedding"] for obs in inside if len(obs["embedding"]) == dim]
    mean = [sum(vec[i] for vec in vectors) / float(len(vectors)) for i in range(dim)]
    model = analysis.report_json.get("embedding_model") or {}
    comparison = compare_anchor_reference(
        mean,
        analysis.report_json.get("cluster_centroids") or {},
        anchor_model_id=str(model.get("model_id") or "campplus-cn-common"),
        anchor_preprocess_version=str(
            model.get("preprocess_version") or CAMPPLUS_PREPROCESS_VERSION
        ),
    )
    return {
        "analysis_id": analysis.id,
        "start_sample": int(start_sample),
        "end_sample": int(end_sample),
        "window_count": len(vectors),
        "scores": comparison["scores"],
        "note": comparison["note"],
    }

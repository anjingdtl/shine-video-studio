"""MV Native ComfyUI Driver — single execution adapter for music-driven H3 Ref2VA segments.

Shares Shine's sole ComfyUI client, submit/reconcile protocol, UNet family guard,
and LowVRAM attention heuristic; never spawns a second GPU scheduler or bypasses
submit-intent persistence.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shine.comfy.client import (
    ComfyError,
    ComfyPromptRejected,
    ComfySubmissionUncertain,
    ComfyUIClient,
    ComfyUnavailable,
    ComfyWorkflowError,
)
from shine.comfy.graph_compiler import (
    H3_CONTEXT_WINDOWS_NODE,
    INT8_VARIANT_ID,
    MV_TAIL_LATENT_PREFIX,
    PIKA_ACCELERATOR_ID,
    ContextWindowSpec,
    MotionLoraSpec,
    StyleLoraSpec,
    compile_mv_ref2va_workflow,
)
from shine.comfy.provider import (
    ComfySubmission,
    PreparedSubmission,
    reconcile_submission,
    submit_prepared_prompt,
)
from shine.comfy.vram_guard import (
    DEFAULT_LOW_VRAM_ATTENTION_TOKEN_THRESHOLD,
    comfy_history_error_code,
    decide_low_vram_attention,
    extract_comfy_history_error,
    format_comfy_history_error,
    is_cuda_oom_error,
    video_latent_frames,
)
from shine.comfy.workflow import apply_parameters, graph_hash, normalize_graph_model_paths
from shine.foundation.h3 import (
    H3ExecutionError,
    H3ReferenceInput,
    extract_video_output,
    prepare_renderer_unet_family,
    record_renderer_unet_family,
)
from shine.media.seam import analyze_continuity_seam
from shine.mv.timeline import (
    MV_CONTEXT_CARRY_FRAMES,
    MV_CONTEXT_OVERLAP_FRAMES,
    MV_CONTEXT_SEQUENTIAL_STEPS,
    MV_CONTEXT_WINDOW_FRAMES,
    MV_LATENT_HOLD_FRAMES,
    MVRenderWindowPlan,
    latent_tail_rows,
    trim_and_strip_h3_video,
)

logger = logging.getLogger("shine.mv.driver")


def _context_window_spec(plan: MVRenderWindowPlan) -> ContextWindowSpec | None:
    """The windows a windowed take is sampled through (``None`` for one plain pass)."""
    if not plan.context_window:
        return None
    return ContextWindowSpec(
        context_length=MV_CONTEXT_WINDOW_FRAMES,
        context_overlap=MV_CONTEXT_OVERLAP_FRAMES,
        sequential_steps=MV_CONTEXT_SEQUENTIAL_STEPS,
        carry_frames=MV_CONTEXT_CARRY_FRAMES,
    )


def _find_submission_by_identity(client: ComfyUIClient, graph_sha: str, idempotency_key: str) -> str | None:
    """Find an already-queued MV prompt by the identity persisted before ``/prompt``.

    Used only when the acknowledgement was lost.  It reads ComfyUI's history and queue and
    never submits; ``None`` means the submission could not be matched and stays unknown.
    """
    try:
        matched_id, state, _record = reconcile_submission(
            client,
            prompt_id=None,
            prompt_graph_sha256=graph_sha,
            idempotency_key=idempotency_key,
        )
    except ComfyError as exc:
        logger.warning("mv_submission_identity_lookup_unavailable err=%s", exc.code)
        return None
    if matched_id is None or state == "ambiguous" or str(state).startswith("unavailable"):
        return None
    return str(matched_id)


@dataclass(frozen=True)
class MVSegmentRenderSpec:
    """Frozen input contract for rendering one MV segment on ComfyUI."""

    prompt_text: str
    prompt_sha256: str
    window_plan: MVRenderWindowPlan
    width: int
    height: int
    seed: int
    references: list[H3ReferenceInput] = field(default_factory=list)
    audio_lock_mode: str = "latent_mask"  # "latent_mask" | "add_guide" | "none"
    driving_audio_path: Path | None = None
    driving_audio_sha256: str | None = None
    first_frame_guide_slot: int | None = None
    continuity_mode: str = "independent"
    prev_video_path: Path | None = None
    planned_pre_roll_s: float = 0.0
    #: ``latent_hold`` only: the upstream take's own final latent rows, kept as they are.
    hold_latent: H3ReferenceInput | None = None
    #: Names the folder the take's own final latent rows are saved under.
    job_id: str | None = None
    variant_id: str = INT8_VARIANT_ID
    accelerator_id: str = "pdd8"
    idempotency_key: str = ""
    extra_data: dict[str, Any] | None = None
    low_vram_attention_token_threshold: int = DEFAULT_LOW_VRAM_ATTENTION_TOKEN_THRESHOLD
    force_low_vram_attention: bool | None = None
    retry_on_oom_with_low_vram: bool = True
    style_loras: tuple[StyleLoraSpec, ...] = ()
    motion_loras: tuple[MotionLoraSpec, ...] = ()
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    tela_runtime: dict[str, Any] | None = None
    tela_recipe_sha256: str | None = None
    workflow_recipe_sha256: str | None = None


@dataclass(frozen=True)
class MVSegmentRenderReceipt:
    """Authoritative execution receipt for one MV render attempt."""

    status: str  # "completed" | "failed" | "timeout"
    prompt_id: str | None
    prompt_graph_sha256: str
    workflow_recipe_sha256: str
    raw_video_path: Path | None = None
    raw_video_sha256: str | None = None
    trimmed_video_path: Path | None = None
    trimmed_video_sha256: str | None = None
    tail_latent_path: Path | None = None
    tail_latent_sha256: str | None = None
    measured_frames: int | None = None
    measured_width: int | None = None
    measured_height: int | None = None
    measured_fps: float | None = None
    measured_duration_s: float | None = None
    model_identity: dict[str, Any] | None = None
    error_code: str | None = None
    error: str | None = None
    error_details: dict[str, Any] | None = None
    elapsed_seconds: float = 0.0
    low_vram_attention_used: bool | None = None
    oom_fallback_triggered: bool = False
    seam_analysis: dict[str, Any] | None = None


def _resolve_internal_cut_trim(
    *,
    prev_video_path: Path,
    raw_video_path: Path,
    planned_start_frame: int,
    planned_pre_roll_s: float,
    render_duration_s: float,
    fps_float: float,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
) -> tuple[int, dict[str, Any]]:
    """Measure the real hard cut of an MV ``internal_cut`` opening next to the frozen trim.

    The frozen music timeline is the only time fact: the driving WAV is sliced so the
    segment's first master sample lands exactly on frame ``planned_start_frame``, and the
    final cut muxes that master untouched.  The measured cut is therefore advisory and
    never moves the trim start: advancing the trim would slide the kept video against an
    unmoved master and offset every lip movement in the segment.

    A cut that lands late only leaves a few inherited pre-roll frames at the head of the
    kept window, and an undetected cut leaves the whole pre-roll.  Both are reported for
    review; neither is auto-corrected (no speed change, no padding, no master shift).
    """
    seam = analyze_continuity_seam(
        prev_video_path,
        raw_video_path,
        # The shared seam analyzer's own selector for "there is a hard cut to look for"
        # (``shine/media/seam.py``, used by every line); it is not an MV continuation mode.
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=planned_pre_roll_s,
        curr_duration_s=render_duration_s,
        curr_fps=fps_float,
        ffmpeg_path=ffmpeg_path,
    )
    detected = (
        seam.detected_cut_frame
        if seam.preroll_status == "trimmed_at_detected_cut" and seam.detected_cut_frame is not None
        else None
    )
    preroll_residual_frames = max(0, detected - planned_start_frame) if detected is not None else None
    review_note: str | None = None
    if detected is None:
        review_note = "未检出可靠镜内硬切，片段开头可能保留上一镜的预热画面；音画映射未改变，请审片后决定是否重拍。"
    elif preroll_residual_frames:
        residual_s = preroll_residual_frames / fps_float if fps_float > 0 else 0.0
        review_note = (
            f"实测镜内硬切比计划点晚 {preroll_residual_frames} 帧（约 {residual_s:.3f} 秒），"
            "片段开头保留了等量的上一镜画面；音画映射未改变，请审片后决定是否重拍。"
        )
    seam_payload = {
        "preroll_status": seam.preroll_status,
        "planned_pre_roll_s": seam.planned_pre_roll_s,
        "detected_cut_frame": seam.detected_cut_frame,
        "detected_cut_s": seam.detected_cut_s,
        "cut_deviation_s": seam.cut_deviation_s,
        "cut_confidence": seam.cut_confidence,
        "boundary_mae_raw": seam.boundary_mae_raw,
        "boundary_mae_trimmed": seam.boundary_mae_trimmed,
        "delta_luma_raw": seam.delta_luma_raw,
        "delta_luma_trimmed": seam.delta_luma_trimmed,
        "delta_warmth_raw": seam.delta_warmth_raw,
        "delta_warmth_trimmed": seam.delta_warmth_trimmed,
        "planned_trim_start_frame": planned_start_frame,
        "effective_trim_start_frame": planned_start_frame,
        # The audio<->frame mapping is frozen with the request; a measured cut never edits it.
        "audio_video_mapping_locked": True,
        "preroll_residual_frames": preroll_residual_frames,
        "review_note": review_note,
    }
    return planned_start_frame, seam_payload


def prepare_mv_submission(
    compiled,
    *,
    prompt: str,
    render_frames: int,
    fps: float,
    width: int,
    height: int,
    seed: int,
    uploaded_refs: dict[str, str],
) -> PreparedSubmission:
    """Materialize the exact MV API graph with deterministic integer frame count and audio lock slot."""
    values: dict[str, Any] = {
        "positive_prompt": prompt,
        "frame_count": int(render_frames),
        "fps": float(fps),
        "width": int(width),
        "height": int(height),
        "seed": int(seed),
        **uploaded_refs,
    }
    missing = sorted(set(compiled.parameter_map) - set(values))
    if missing:
        raise H3ExecutionError(
            "PENDING_WORKFLOW_MAPPING",
            f"MV 工作流缺少必要参数映射值：{', '.join(missing)}",
            {"missing_parameters": missing},
        )
    extra = sorted(set(values) - set(compiled.parameter_map))
    if extra:
        raise H3ExecutionError(
            "PENDING_WORKFLOW_MAPPING",
            f"MV 请求包含未映射到工作流的参考槽位：{', '.join(extra)}",
            {"unmapped_parameters": extra},
        )
    graph = apply_parameters(compiled.graph, compiled.parameter_map, values)
    graph = normalize_graph_model_paths(graph)
    return PreparedSubmission(
        prompt=graph,
        prompt_graph_sha256=graph_hash(graph),
        workflow_hash=graph_hash(compiled.graph),
        uploaded_references=len(uploaded_refs),
    )


def _upload_media_bytes(
    client: ComfyUIClient,
    transfer: dict[str, Any],
    *,
    filename: str,
    raw: bytes,
    content_type: str,
) -> str:
    # A transfer may name the input root on purpose (``""``: a node that lists only that folder),
    # which is a declared choice, not a missing one.
    subfolder = str(transfer["subfolder"]) if "subfolder" in transfer else "shine"
    if hasattr(client, "upload_file"):
        res = client.upload_file(
            filename,
            raw,
            upload_path=str(transfer.get("upload_path") or "/upload/image"),
            field_name=str(transfer.get("field_name") or "image"),
            subfolder=subfolder,
            content_type=content_type or "application/octet-stream",
            style=str(transfer.get("style") or "multipart"),
        )
    else:
        res = client.upload_image(
            filename,
            raw,
            upload_path=str(transfer.get("upload_path") or "/upload/image"),
            field_name=str(transfer.get("field_name") or "image"),
            subfolder=subfolder,
            content_type=content_type or "application/octet-stream",
        )
    remote_name = str(res.get("name") or filename)
    if res.get("subfolder"):
        remote_name = f"{res['subfolder']}/{remote_name}"
    return remote_name


def _safe_name(value: str) -> str:
    """``value`` reduced to characters a folder name may hold (a job id or an idempotency key)."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")[:80] or "take"


def _save_tail_latent(
    client: ComfyUIClient, history_record: dict[str, Any], out_dir: Path
) -> tuple[Path | None, str | None]:
    """Fetch the take's own final latent rows (``SaveLatent``) into its candidate folder.

    They are what a ``latent_hold`` continuation holds.  A take whose tail was not saved with
    the expected shape is still a valid take; it just cannot be continued from, so ``None`` is
    returned and the continuation refuses by name.
    """
    for node_output in (history_record.get("outputs") or {}).values():
        for item in node_output.get("latents") or []:
            data = client.view(
                str(item["filename"]),
                subfolder=str(item.get("subfolder") or ""),
                file_type=str(item.get("type") or "output"),
            )
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / "tail_latent.latent"
            tmp_path = out_dir / "tail_latent.tmp"
            tmp_path.write_bytes(data)
            if latent_tail_rows(tmp_path) != video_latent_frames(MV_LATENT_HOLD_FRAMES):
                tmp_path.unlink(missing_ok=True)
                logger.warning("mv_tail_latent_unexpected_shape bytes=%s", len(data))
                return None, None
            tmp_path.replace(out_path)
            return out_path, hashlib.sha256(data).hexdigest()
    logger.warning("mv_tail_latent_not_saved")
    return None, None


class MVNativeDriver:
    """Execute one frozen MV segment render through ComfyUI and produce a video-only trimmed clip."""

    def execute(
        self,
        client: ComfyUIClient,
        spec: MVSegmentRenderSpec,
        *,
        raw_output_path: Path,
        trimmed_output_path: Path,
        on_before_submit: Callable[[str, str, dict[str, Any]], None] | None = None,
        on_submitted: Callable[[str], None] | None = None,
        on_heartbeat: Callable[[], None] | None = None,
        object_info: dict[str, Any] | None = None,
        poll_timeout_s: float = 1200.0,
        poll_interval_s: float = 1.0,
        should_cancel: Callable[[], bool] | None = None,
    ) -> MVSegmentRenderReceipt:
        from shine.tela.mie_graph import MIE_TELA_PROTOCOL, compile_mie_ref2va_graph

        mie = (spec.tela_runtime or {}).get("protocol") == MIE_TELA_PROTOCOL
        pika = spec.accelerator_id == PIKA_ACCELERATOR_ID
        t0 = time.monotonic()
        actual_prompt_sha = hashlib.sha256(spec.prompt_text.encode("utf-8")).hexdigest()
        if actual_prompt_sha != spec.prompt_sha256:
            raise H3ExecutionError(
                "PROMPT_HASH_MISMATCH",
                "MV 提交前校验发现提示词哈希与冻结快照不一致。",
                {"expected": spec.prompt_sha256, "actual": actual_prompt_sha},
            )

        images = [r for r in spec.references if r.family == "image"]
        videos = [r for r in spec.references if r.family == "video"]
        if not images and not videos:
            raise H3ExecutionError(
                "PROJECT_REQUIRES_REF2VA",
                "MV Ref2VA 要求每一段至少绑定 1 张真实参考图或 1 段真实参考视频，禁止纯文本 T2VA。",
            )

        lock_mode = str(spec.audio_lock_mode or "latent_mask").strip().lower()
        driving_bytes: bytes | None = None
        if lock_mode in {"latent_mask", "add_guide"}:
            if spec.driving_audio_path is None or not spec.driving_audio_path.is_file():
                raise H3ExecutionError("MV_DRIVING_AUDIO_MISSING", "音频锁定模式缺少已切片的驱动音频文件。")
            driving_bytes = spec.driving_audio_path.read_bytes()
            actual_audio_sha = hashlib.sha256(driving_bytes).hexdigest()
            if spec.driving_audio_sha256 and actual_audio_sha != spec.driving_audio_sha256:
                raise H3ExecutionError(
                    "MV_DRIVING_AUDIO_SHA_MISMATCH",
                    "驱动音频切片校验和与冻结快照不一致，拒绝提交。",
                )

        # Verify all reference files BEFORE touching ComfyUI.
        loaded_refs: list[tuple[H3ReferenceInput, bytes]] = []
        for ref in [*images, *videos]:
            if not ref.path.is_file():
                raise H3ExecutionError("REFERENCE_FILE_MISSING", f"参考素材文件缺失：{ref.filename}")
            raw = ref.path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if digest != ref.sha256:
                raise H3ExecutionError("REFERENCE_SHA_MISMATCH", f"参考素材校验和变化：{ref.filename}")
            loaded_refs.append((ref, raw))

        if object_info is None:
            object_info = client.object_info()

        fps_float = spec.window_plan.fps_num / float(spec.window_plan.fps_den)
        window_spec = _context_window_spec(spec.window_plan)
        # The held tail is always the upstream's last MV_LATENT_HOLD_FRAMES rendered frames.  The
        # window plan's pre-roll only says how many of them precede this segment's first master
        # sample; the rest are the upstream's undelivered padding, which lies inside this span.
        hold_inputs: dict[str, Any] = (
            {"hold_latent_frames": MV_LATENT_HOLD_FRAMES, "render_frames": spec.window_plan.render_frames}
            if spec.hold_latent is not None
            else {}
        )
        if pika and not hold_inputs:
            hold_inputs["render_frames"] = spec.window_plan.render_frames
        # Per-step VRAM is bounded by the window, not by the whole take.
        attention_duration_s = (
            window_spec.context_length / fps_float
            if window_spec is not None
            else spec.window_plan.render_duration_s
        )
        decision = decide_low_vram_attention(
            width=spec.width,
            height=spec.height,
            duration_s=attention_duration_s,
            image_count=len(images),
            audio_count=1 if lock_mode == "add_guide" else 0,
            video_count=len(videos),
            guide_frame_count=1 if spec.first_frame_guide_slot is not None else 0,
            threshold=spec.low_vram_attention_token_threshold,
            force_low_vram_attention=False if pika else spec.force_low_vram_attention,
        )
        if mie:
            if (
                lock_mode != "latent_mask" or spec.variant_id != INT8_VARIANT_ID or spec.accelerator_id != "native20"
                or spec.motion_loras or spec.style_loras or window_spec is not None
            ):
                raise H3ExecutionError("TELA_MV_RECIPE_UNSUPPORTED", "冻结的 MV 配方不属于 Mie-Tela 锁音单窗。")
            try:
                compiled = compile_mie_ref2va_graph(
                    spec.tela_runtime or {}, image_count=len(images), video_count=len(videos),
                    render_frames=spec.window_plan.render_frames, fps=fps_float,
                    fixed_audio=True, hold_tail=spec.hold_latent is not None,
                    save_tail=spec.window_plan.render_frames >= MV_LATENT_HOLD_FRAMES,
                    frame_pin=spec.first_frame_guide_slot,
                    object_info=object_info,
                )
            except ComfyWorkflowError as exc:
                raise H3ExecutionError(str(exc.details.get("code") or "TELA_MIE_GRAPH_INVALID"),
                                       str(exc), exc.details) from exc
            if spec.tela_recipe_sha256 != compiled.recipe_sha256:
                raise H3ExecutionError("WORKFLOW_IDENTITY_CHANGED", "MV 的 Mie-Tela 实际配方与冻结计划不一致。")
        else:
            compiled = compile_mv_ref2va_workflow(
                image_count=len(images),
                video_count=len(videos),
                audio_lock_mode=lock_mode,
                first_frame_guide_slot=spec.first_frame_guide_slot,
                variant_id=spec.variant_id,
                accelerator_id=spec.accelerator_id,
                fps=fps_float,
                object_info=object_info,
                low_vram_attention=decision.enabled,
                low_vram_decision=decision,
                style_loras=spec.style_loras,
                motion_loras=spec.motion_loras,
                context_window=window_spec,
                **hold_inputs,
            )
        if pika and spec.workflow_recipe_sha256 != compiled.recipe_sha256:
            raise H3ExecutionError("WORKFLOW_IDENTITY_CHANGED", "Pika MV 实际配方与冻结计划不一致。")
        validation = compiled.validated_against or {}
        if validation.get("missing_nodes") or validation.get("missing_inputs"):
            # The sequential inputs only exist from 0.48.0; an older renderer is short of the
            # same capability, not of an unrelated node.
            window_short = window_spec is not None and (
                H3_CONTEXT_WINDOWS_NODE in validation.get("missing_nodes", [])
                or any(
                    item.get("class_type") == H3_CONTEXT_WINDOWS_NODE
                    for item in validation.get("missing_inputs", [])
                )
            )
            if window_short:
                raise H3ExecutionError(
                    "STRATEGY_BLOCKED",
                    (
                        "本机 ComfyUI 的 MiniMaxH3ContextWindows 节点或其逐窗续接输入不可用："
                        "超过一次采样上限的长镜头段需要 ComfyUI 0.48.0 或更高版本。"
                        "请升级 ComfyUI，或把该段拆分到 10 秒以内。"
                    ),
                    {
                        "missing_nodes": validation.get("missing_nodes"),
                        "missing_inputs": validation.get("missing_inputs"),
                    },
                )
            raise H3ExecutionError(
                "H3_WORKFLOW_NODES_UNAVAILABLE",
                f"本机 ComfyUI 缺少 MV 执行所需节点或输入：{validation}",
                {"validation": validation},
            )

        uploaded_refs: dict[str, str] = {}
        if "tail_latent_prefix" in compiled.parameter_map:
            take = _safe_name(spec.job_id or spec.idempotency_key)
            uploaded_refs["tail_latent_prefix"] = f"{MV_TAIL_LATENT_PREFIX}/{take}"
        img_idx = 0
        vid_idx = 0
        for ref, raw in loaded_refs:
            transfer = compiled.media_transfers.get(ref.family)
            if not isinstance(transfer, dict):
                raise H3ExecutionError("PENDING_WORKFLOW_MAPPING", f"缺少 {ref.family} 上传适配器配置。")
            remote_name = _upload_media_bytes(
                client, transfer, filename=ref.filename, raw=raw, content_type=ref.content_type
            )
            if ref.family == "image":
                img_idx += 1
                uploaded_refs[f"reference_image_{img_idx}"] = remote_name
            elif ref.family == "video":
                vid_idx += 1
                uploaded_refs[f"reference_video_{vid_idx}"] = remote_name

        if driving_bytes is not None and spec.driving_audio_path is not None:
            audio_transfer = compiled.media_transfers.get("audio")
            if not isinstance(audio_transfer, dict):
                raise H3ExecutionError("PENDING_WORKFLOW_MAPPING", "缺少驱动音频上传适配器配置。")
            remote_audio = _upload_media_bytes(
                client,
                audio_transfer,
                filename=spec.driving_audio_path.name,
                raw=driving_bytes,
                content_type="audio/wav",
            )
            uploaded_refs["driving_audio"] = remote_audio

        if spec.hold_latent is not None:
            latent = spec.hold_latent
            if not latent.path.is_file():
                raise H3ExecutionError("REFERENCE_FILE_MISSING", f"钉住续写的上游尾段潜变量缺失：{latent.filename}")
            raw = latent.path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != latent.sha256:
                raise H3ExecutionError(
                    "REFERENCE_SHA_MISMATCH", f"钉住续写的上游尾段潜变量校验和变化：{latent.filename}"
                )
            transfer = compiled.media_transfers.get("latent")
            if not isinstance(transfer, dict):
                raise H3ExecutionError("PENDING_WORKFLOW_MAPPING", "缺少钉住续写尾段潜变量的上传适配器配置。")
            uploaded_refs["hold_latent"] = _upload_media_bytes(
                client, transfer, filename=latent.filename, raw=raw, content_type="application/octet-stream"
            )

        current_compiled = compiled
        current_decision = decision
        current_idempotency_key = spec.idempotency_key
        fallback_triggered = False
        prompt_id = ""
        final_graph_sha = ""
        history_rec: dict[str, Any] | None = None

        while True:
            try:
                prepared = prepare_mv_submission(
                    current_compiled,
                    prompt=spec.prompt_text,
                    render_frames=spec.window_plan.render_frames,
                    fps=fps_float,
                    width=spec.width,
                    height=spec.height,
                    seed=spec.seed,
                    uploaded_refs=uploaded_refs,
                )
            except ComfyWorkflowError as exc:
                raise H3ExecutionError("WORKFLOW_PARAMETER_ERROR", str(exc), details=exc.details) from exc

            if should_cancel is not None and should_cancel():
                return MVSegmentRenderReceipt("cancelled", None, prepared.prompt_graph_sha256,
                                              current_compiled.recipe_sha256)
            if on_before_submit is not None:
                on_before_submit(prepared.prompt_graph_sha256, current_compiled.recipe_sha256, prepared.prompt)

            if not mie:
                prepare_renderer_unet_family(client, "Ref2VA")
            final_graph_sha = prepared.prompt_graph_sha256
            try:
                submission = submit_prepared_prompt(
                    client,
                    prepared,
                    idempotency_key=current_idempotency_key,
                    prompt_sha256=spec.prompt_sha256,
                    extra_data=spec.extra_data,
                    **({"render_provider": "tela"} if mie else {}),
                )
            except ComfySubmissionUncertain:
                # The ACK was lost, not necessarily the prompt.  The submit intent (graph hash
                # and idempotency key) was persisted before the call, which is enough to find the
                # original task in ComfyUI's queue or history - so the prompt is never sent twice.
                # An ACK that cannot be recovered by identity stays unknown and is raised.
                recovered_id = _find_submission_by_identity(client, final_graph_sha, current_idempotency_key)
                if recovered_id is None:
                    raise
                logger.info("mv_submission_ack_recovered_by_identity prompt_id=%s", recovered_id)
                submission = ComfySubmission(
                    prompt_id=recovered_id,
                    workflow_hash=current_compiled.recipe_sha256,
                    uploaded_references=len(uploaded_refs),
                    prompt_graph_sha256=final_graph_sha,
                    idempotency_key=current_idempotency_key,
                )
            except (ComfyPromptRejected, ComfyUnavailable, ComfyError) as exc:
                return MVSegmentRenderReceipt(
                    status="failed",
                    prompt_id=None,
                    prompt_graph_sha256=final_graph_sha,
                    workflow_recipe_sha256=current_compiled.recipe_sha256,
                    model_identity=dict(current_compiled.model_identity),
                    error_code=getattr(exc, "code", "COMFY_SUBMIT_FAILED"),
                    error=str(exc),
                    elapsed_seconds=round(time.monotonic() - t0, 2),
                    low_vram_attention_used=None if mie else current_decision.enabled,
                    oom_fallback_triggered=fallback_triggered,
                )

            if not mie:
                record_renderer_unet_family(client, "Ref2VA")
            prompt_id = submission.prompt_id
            if on_submitted is not None:
                on_submitted(prompt_id)

            deadline = time.monotonic() + poll_timeout_s
            outcome = "running"
            cancelled = False
            while time.monotonic() < deadline:
                if not cancelled and should_cancel is not None and should_cancel():
                    client.interrupt()
                    cancelled = True
                if on_heartbeat is not None:
                    on_heartbeat()
                _, state, rec = reconcile_submission(
                    client,
                    prompt_id=prompt_id,
                    prompt_graph_sha256=final_graph_sha,
                    idempotency_key=current_idempotency_key,
                )
                if state in {"completed", "completed_without_output", "failed"}:
                    if cancelled:
                        return MVSegmentRenderReceipt("cancelled", prompt_id, final_graph_sha,
                                                      current_compiled.recipe_sha256)
                    outcome = state
                    history_rec = rec
                    break
                time.sleep(poll_interval_s)
            else:
                return MVSegmentRenderReceipt(
                    status="cancelled" if cancelled else "timeout",
                    prompt_id=prompt_id,
                    prompt_graph_sha256=final_graph_sha,
                    workflow_recipe_sha256=current_compiled.recipe_sha256,
                    model_identity=dict(current_compiled.model_identity),
                    error_code="COMFY_RENDER_TIMEOUT",
                    error=f"ComfyUI MV 渲染在 {int(poll_timeout_s)} 秒内未完成，需对账确认。",
                    elapsed_seconds=round(time.monotonic() - t0, 2),
                    low_vram_attention_used=None if mie else current_decision.enabled,
                    oom_fallback_triggered=fallback_triggered,
                )

            if outcome == "failed":
                err_info = extract_comfy_history_error(history_rec or {})
                err_code = comfy_history_error_code(err_info)
                err_msg = format_comfy_history_error(err_info) or "ComfyUI MV 渲染失败。"
                if (
                    not mie
                    and not pika
                    and spec.retry_on_oom_with_low_vram
                    and not current_decision.enabled
                    and not fallback_triggered
                    and is_cuda_oom_error(err_info)
                ):
                    fallback_triggered = True
                    current_decision = decide_low_vram_attention(
                        width=spec.width,
                        height=spec.height,
                        duration_s=attention_duration_s,
                        image_count=len(images),
                        audio_count=1 if lock_mode == "add_guide" else 0,
                        video_count=len(videos),
                        guide_frame_count=1 if spec.first_frame_guide_slot is not None else 0,
                        force_low_vram_attention=True,
                    )
                    current_compiled = compile_mv_ref2va_workflow(
                        image_count=len(images),
                        video_count=len(videos),
                        audio_lock_mode=lock_mode,
                        first_frame_guide_slot=spec.first_frame_guide_slot,
                        variant_id=spec.variant_id,
                        accelerator_id=spec.accelerator_id,
                        fps=fps_float,
                        object_info=object_info,
                        low_vram_attention=True,
                        low_vram_decision=current_decision,
                        style_loras=spec.style_loras,
                        motion_loras=spec.motion_loras,
                        context_window=window_spec,
                        **hold_inputs,
                    )
                    current_idempotency_key = f"{spec.idempotency_key}:lowvram-fallback"
                    continue
                return MVSegmentRenderReceipt(
                    status="failed",
                    prompt_id=prompt_id,
                    prompt_graph_sha256=final_graph_sha,
                    workflow_recipe_sha256=current_compiled.recipe_sha256,
                    model_identity=dict(current_compiled.model_identity),
                    error_code=err_code,
                    error=err_msg,
                    error_details=err_info,
                    elapsed_seconds=round(time.monotonic() - t0, 2),
                    low_vram_attention_used=None if mie else current_decision.enabled,
                    oom_fallback_triggered=fallback_triggered,
                )
            break

        if not history_rec:
            return MVSegmentRenderReceipt(
                status="failed",
                prompt_id=prompt_id,
                prompt_graph_sha256=final_graph_sha,
                workflow_recipe_sha256=current_compiled.recipe_sha256,
                model_identity=dict(current_compiled.model_identity),
                error_code="COMFY_VIDEO_OUTPUT_MISSING",
                error="ComfyUI 返回完成但缺少历史输出记录。",
                elapsed_seconds=round(time.monotonic() - t0, 2),
                low_vram_attention_used=None if mie else current_decision.enabled,
                oom_fallback_triggered=fallback_triggered,
            )

        filename, subfolder, file_type = extract_video_output(history_rec)
        raw_bytes = client.view(filename, subfolder=subfolder, file_type=file_type)
        raw_output_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_raw = raw_output_path.with_suffix(".tmp.mp4")
        tmp_raw.write_bytes(raw_bytes)
        tmp_raw.replace(raw_output_path)
        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        tail_latent_path, tail_latent_sha = _save_tail_latent(client, history_rec, raw_output_path.parent)

        # The frozen window plan owns the trim: frame ``trim_start_frame`` of the raw clip
        # is where the segment's first master sample sits in the driving WAV.
        effective_trim_start = spec.window_plan.trim_start_frame
        seam_payload: dict[str, Any] | None = None
        if (
            spec.continuity_mode == "internal_cut"
            and spec.prev_video_path is not None
            and spec.prev_video_path.is_file()
            and spec.planned_pre_roll_s > 0.0
        ):
            effective_trim_start, seam_payload = _resolve_internal_cut_trim(
                prev_video_path=spec.prev_video_path,
                raw_video_path=raw_output_path,
                planned_start_frame=spec.window_plan.trim_start_frame,
                planned_pre_roll_s=spec.planned_pre_roll_s,
                render_duration_s=spec.window_plan.render_duration_s,
                fps_float=fps_float,
                ffmpeg_path=spec.ffmpeg_path,
                ffprobe_path=spec.ffprobe_path,
            )

        trimmed = trim_and_strip_h3_video(
            raw_output_path,
            trimmed_output_path,
            trim_start_frame=effective_trim_start,
            target_frames=spec.window_plan.trim_frame_count,
            fps_num=spec.window_plan.fps_num,
            fps_den=spec.window_plan.fps_den,
            ffmpeg_path=spec.ffmpeg_path,
            ffprobe_path=spec.ffprobe_path,
        )
        return MVSegmentRenderReceipt(
            status="completed",
            prompt_id=prompt_id,
            prompt_graph_sha256=final_graph_sha,
            workflow_recipe_sha256=current_compiled.recipe_sha256,
            raw_video_path=raw_output_path,
            raw_video_sha256=raw_sha,
            trimmed_video_path=trimmed_output_path,
            trimmed_video_sha256=str(trimmed["sha256"]),
            tail_latent_path=tail_latent_path,
            tail_latent_sha256=tail_latent_sha,
            measured_frames=int(trimmed["frames"]),
            measured_width=int(trimmed["width"]),
            measured_height=int(trimmed["height"]),
            measured_fps=float(trimmed["fps"]),
            measured_duration_s=float(trimmed["duration_s"]),
            model_identity=dict(current_compiled.model_identity),
            elapsed_seconds=round(time.monotonic() - t0, 2),
            low_vram_attention_used=None if mie else current_decision.enabled,
            oom_fallback_triggered=fallback_triggered,
            seam_analysis=seam_payload,
        )

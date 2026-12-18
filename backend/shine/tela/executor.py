"""Unified Tela execution adapters for RelayVSR X2 (M1) and H3 Ref2VA (M2/M3).

Both adapters strictly obey Shine's external-submission safety contract:
1. Build deterministic request evidence (``intent_sha256``) and invoke
   ``on_before_submit(evidence)`` so SQLite commits intent *before* HTTP POST.
2. Never hold a SQLite write transaction across any network call.
3. Persist the upstream ``vid_...`` immediately via ``on_submitted(video_id)``.
4. Any post-send ambiguous error raises ``TelaSubmissionUncertain`` so the
   caller records ``UNKNOWN`` and never blindly resubmits.
5. Stream download to a temp file, verify hash, persist locally, then best-effort
   ``DELETE /v1/videos/{id}`` to clean remote server work-dir.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from shine.comfy.vram_guard import align_h3_frame_count
from shine.foundation.h3 import (
    H3ExecutionError,
    H3ExecutionReceipt,
    H3ExecutionRequest,
    H3ReferenceInput,
)
from shine.tela.client import TelaClient, TelaClientError, TelaSubmissionUncertain

TELA_PROTOCOL_VERSION = "tela-http-v1"
TELA_BASE_RECIPE_ID = "native20"
_POLL_INTERVAL_S = 1.0


def canonical_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _strip_audio_for_silent_video_ref(source_path: Path, work_dir: Path, *, ffmpeg_path: str = "ffmpeg") -> Path:
    """Create a silent derivative for a video reference whose soundtrack is NOT enabled."""
    out_path = work_dir / f"silent_{source_path.stem}_{hashlib.sha256(str(source_path).encode()).hexdigest()[:8]}.mp4"
    proc = subprocess.run(
        [
            ffmpeg_path, "-nostdin", "-y", "-v", "error",
            "-i", str(source_path),
            "-map", "0:v:0", "-an",
            "-c:v", "copy",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not out_path.is_file():
        # Re-encode fallback if container does not support stream copy into mp4.
        proc2 = subprocess.run(
            [
                ffmpeg_path, "-nostdin", "-y", "-v", "error",
                "-i", str(source_path),
                "-map", "0:v:0", "-an",
                "-c:v", "libx264", "-crf", "16", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc2.returncode != 0 or not out_path.is_file():
            raise H3ExecutionError(
                "TELA_VIDEO_REF_SILENT_DERIVATIVE_FAILED",
                f"无法为静音视频参考生成无声派生件：{proc2.stderr[:240]}",
            )
    return out_path


def _unknown_after_ack(video_id: str, exc: TelaClientError, *, not_found_reason: str) -> TelaSubmissionUncertain:
    """A query/download that cannot be read after a 202 never proves "not executed"."""
    missing = exc.status_code == 404 or exc.code in {"TELA_JOB_NOT_FOUND", "TELA_CONTENT_NOT_FOUND"}
    return TelaSubmissionUncertain(
        (
            f"已受理的 Tela 任务 {video_id} 在原实例上查不到或已过期（{exc.code}），"
            "无法证明未执行；原提交保留，禁止重投。"
            if missing
            else f"已受理的 Tela 任务 {video_id} 状态无法核实（{exc.code}）；原提交保留，禁止重投。"
        ),
        reason=not_found_reason if missing else "TELA_ACKED_OUTCOME_UNVERIFIED",
        status_code=exc.status_code,
    )


def _persist_ack(on_submitted: Callable[[str], None] | None, video_id: str) -> None:
    """The upstream id must land in the ledger; losing it turns the outcome unknown."""
    if on_submitted is None:
        return
    try:
        on_submitted(video_id)
    except Exception as exc:
        raise TelaSubmissionUncertain(
            f"Tela 已受理任务 {video_id}，但回执写入失败；原提交保留，禁止重投。",
            reason="TELA_ACK_PERSIST_FAILED",
        ) from exc


def _download_after_ack(
    client: TelaClient, video_id: str, out_file: Path, *, not_found_reason: str
) -> tuple[str, int]:
    try:
        _, out_sha, out_bytes = client.download_video(video_id, out_file)
    except TelaClientError as exc:
        raise _unknown_after_ack(video_id, exc, not_found_reason=not_found_reason) from exc
    return out_sha, out_bytes


def cleanup_remote_video(client: TelaClient, video_id: str) -> int | None:
    """Delete the remote result **only after** the local artifact, its SHA and the receipt are durable.

    A caller that cannot prove durability must not call this: the remote copy is
    the last evidence of an acknowledged submission.
    """
    try:
        status, _ = client.delete_video(video_id)
    except Exception:
        return None
    return status


def _poll_until_done(
    client: TelaClient,
    video_id: str,
    *,
    timeout_s: float = 3600.0,
    on_heartbeat: Callable[[], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    poll_interval_s: float = _POLL_INTERVAL_S,
    not_found_reason: str = "TELA_ACKED_JOB_NOT_FOUND",
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_hb = time.monotonic()
    while True:
        if should_cancel is not None and should_cancel():
            try:
                code, receipt = client.delete_video(video_id)
                accepted = code == 200 and receipt.get("deleted") is True
            except Exception:
                accepted = False
            message = (
                "Tela 已接收取消请求；受管实例退出后再交还资源。"
                if accepted else
                "未确认 Tela 收到取消请求；由受管实例退出核对资源，不继续发布。"
            )
            raise H3ExecutionError("TELA_JOB_CANCELLED", message)
        try:
            job = client.get_video(video_id)
        except TelaClientError as exc:
            # After a 202 the task is acknowledged: a 404/timeout/5xx on the
            # query says nothing about whether it ran, so it stays UNKNOWN.
            raise _unknown_after_ack(video_id, exc, not_found_reason=not_found_reason) from exc
        status = str(job.get("status") or "").lower()
        if status == "completed":
            if on_heartbeat is not None:
                _pulse_ownership(on_heartbeat)
            return job
        if status == "failed":
            err = job.get("error")
            msg = err.get("message") if isinstance(err, dict) else str(err or "Tela 推理失败")
            raise H3ExecutionError("TELA_RENDER_FAILED", f"Tela 任务失败：{str(msg)[:300]}", {"upstream": job})
        if time.monotonic() >= deadline:
            raise TelaSubmissionUncertain(
                f"等待 Tela 任务 {video_id} 超时（>{int(timeout_s)}s），结果未知。",
                reason="TELA_POLL_TIMEOUT_UNKNOWN",
            )
        if on_heartbeat is not None and (time.monotonic() - last_hb) >= 10.0:
            _pulse_ownership(on_heartbeat)
            last_hb = time.monotonic()
        time.sleep(poll_interval_s)


def _pulse_ownership(on_heartbeat: Callable[[], None]) -> None:
    """Lost ownership stops the run without deleting the remote copy of the submission."""
    try:
        on_heartbeat()
    except Exception as exc:
        raise TelaSubmissionUncertain(
            "受管实例所有权在执行期间丢失，已停止后续提交与发布；原提交保留待对账。",
            reason="TELA_OWNERSHIP_LOST",
        ) from exc


def run_tela_relayvsr_x2(
    client: TelaClient,
    source_bytes: bytes,
    *,
    work_dir: Path,
    idempotency_key: str,
    instance_startup_id: str,
    config_sha256: str,
    detail: float = 1.0,
    interval: int = 15,
    seed: int = 0,
    on_before_submit: Callable[[dict[str, Any]], None] | None = None,
    on_submitted: Callable[[str], None] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    timeout_s: float = 1800.0,
) -> tuple[bytes, dict[str, Any]]:
    """Run one standalone RelayVSR X2 segment via managed ``tela serve`` HTTP API."""
    source_sha = _sha256_bytes(source_bytes)
    detail_tok = int(detail) if float(detail).is_integer() else float(detail)
    upscaler_spec = f"relayvsr:x2:detail={detail_tok}:interval={int(interval)}:seed={int(seed)}"
    intent_payload = {
        "protocol": TELA_PROTOCOL_VERSION,
        "backend": "tela",
        "kind": "standalone_relayvsr_x2",
        "idempotency_key": idempotency_key,
        "source_sha256": source_sha,
        "upscaler": upscaler_spec,
        "config_sha256": config_sha256,
    }
    intent_sha = canonical_digest(intent_payload)
    evidence: dict[str, Any] = {
        "backend": "tela",
        "protocol": TELA_PROTOCOL_VERSION,
        "intent_sha256": intent_sha,
        "idempotency_key": idempotency_key,
        "instance_startup_id": instance_startup_id,
        "config_sha256": config_sha256,
        "upscaler": upscaler_spec,
        "source_sha256": source_sha,
    }

    if on_before_submit is not None:
        on_before_submit(evidence)

    # Multipart upload avoids base64 overhead (plan §5).
    receipt = client.submit_video_multipart(
        fields=[("upscaler", upscaler_spec)],
        files=[("videos", ("input.mp4", source_bytes, "video/mp4"))],
    )
    _persist_ack(on_submitted, receipt.video_id)

    job = _poll_until_done(
        client,
        receipt.video_id,
        timeout_s=timeout_s,
        on_heartbeat=on_heartbeat,
        should_cancel=should_cancel,
        poll_interval_s=0.5,
    )
    out_file = work_dir / f"tela-x2-{receipt.video_id}.mp4"
    out_sha, out_bytes_len = _download_after_ack(
        client, receipt.video_id, out_file, not_found_reason="TELA_ACKED_CONTENT_NOT_FOUND"
    )
    rendered = out_file.read_bytes()

    # The remote copy is deleted by the caller through cleanup_remote_video(),
    # and only after the segment bytes, their SHA and the receipt are durable.
    final_evidence = {
        **evidence,
        "prompt_id": receipt.video_id,
        "tela_video_id": receipt.video_id,
        "output_sha256": out_sha,
        "output_bytes": out_bytes_len,
        "tela_perf": job.get("tela"),
        "remote_cleanup_pending": True,
    }
    return rendered, final_evidence


def reconcile_tela_video_job(
    client: TelaClient,
    *,
    video_id: str | None,
    expected_instance_startup_id: str | None,
    current_instance_startup_id: str | None,
    work_dir: Path,
    timeout_s: float = 1800.0,
    on_heartbeat: Callable[[], None] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Read-only reconciliation for a previously submitted Tela video_id on the SAME instance."""
    if not video_id:
        raise TelaSubmissionUncertain(
            "提交结果未知且未记录 Tela 任务 ID，无法自动核实，禁止重投。",
            reason="TELA_RECONCILE_NO_ID",
        )
    if (
        expected_instance_startup_id
        and current_instance_startup_id
        and expected_instance_startup_id != current_instance_startup_id
    ):
        raise TelaSubmissionUncertain(
            "原受管 Tela 实例已切换，无法跨实例认领原任务，请人工核对。",
            reason="TELA_RECONCILE_INSTANCE_CHANGED",
        )
    job = _poll_until_done(
        client,
        video_id,
        timeout_s=timeout_s,
        on_heartbeat=on_heartbeat,
        not_found_reason="TELA_RECONCILE_404_EXPIRED",
    )
    out_file = work_dir / f"tela-reconciled-{video_id}.mp4"
    out_sha, out_bytes_len = _download_after_ack(
        client, video_id, out_file, not_found_reason="TELA_RECONCILE_404_EXPIRED"
    )
    rendered = out_file.read_bytes()
    return rendered, {
        "backend": "tela",
        "tela_video_id": video_id,
        "prompt_id": video_id,
        "output_sha256": out_sha,
        "output_bytes": out_bytes_len,
        "tela_perf": job.get("tela"),
        "reconciled": True,
        "remote_cleanup_pending": True,
    }


def validate_tela_h3_request(request: H3ExecutionRequest) -> list[dict[str, Any]]:
    """Validate that an ``H3ExecutionRequest`` stays strictly within verified Tela M2/M3 scope."""
    blockers: list[dict[str, Any]] = []
    if request.generation_mode != "Ref2VA":
        blockers.append({
            "code": "TELA_MODE_UNSUPPORTED",
            "message": f"Tela 当前仅开放独立 Ref2VA 模式，不支持 {request.generation_mode}。",
        })
    if request.hold_latent is not None or request.tail_latent:
        blockers.append({
            "code": "TELA_CONTINUITY_UNSUPPORTED",
            "message": (
                "当前镜头需要原始潜变量跨镜接续（读前镜或为后镜保存尾段），"
                "Tela v0.5.23 暂不支持，请选用 ComfyUI。"
            ),
        })
    if request.first_frame_guide_slot is not None or request.last_frame_reference is not None:
        blockers.append({
            "code": "TELA_KEYFRAME_UNSUPPORTED",
            "message": "Tela 当前仅开放独立 Ref2VA，不支持首/尾关键帧引导。",
        })
    if request.accelerator_id != TELA_BASE_RECIPE_ID:
        blockers.append({
            "code": "TELA_ACCELERATOR_UNSUPPORTED",
            "message": f"Tela 当前基础配方仅支持 native20（20 步 Euler），不支持 {request.accelerator_id}。",
        })
    if request.second_pass is not None:
        blockers.append({
            "code": "TELA_SECOND_PASS_UNSUPPORTED",
            "message": "Tela 当前不支持二次采样精修（second_pass）。",
        })
    if request.style_loras or request.motion_loras:
        blockers.append({
            "code": "TELA_LORA_UNSUPPORTED",
            "message": "Tela 首期基础配方暂未开放风格或动作 LoRA，请关闭 LoRA 或改选 ComfyUI。",
        })
    real_refs = [r for r in request.references if r.family in {"image", "audio", "video"}]
    if not real_refs:
        blockers.append({
            "code": "PROJECT_REQUIRES_REF2VA",
            "message": "禁止纯文本 T2VA：缺少真实参考媒体。",
        })
    img_n = sum(1 for r in real_refs if r.family == "image")
    aud_n = sum(1 for r in real_refs if r.family == "audio")
    vid_n = sum(1 for r in real_refs if r.family == "video")
    if img_n > 9 or aud_n > 3 or vid_n > 3 or len(real_refs) > 12:
        blockers.append({
            "code": "H3_REF_LIMIT_EXCEEDED",
            "message": f"参考数量超限（图 {img_n}/9、音 {aud_n}/3、视 {vid_n}/3、总计 {len(real_refs)}/12）。",
        })
    return blockers


def run_tela_h3_ref2va(
    client: TelaClient,
    request: H3ExecutionRequest,
    *,
    work_dir: Path,
    instance_startup_id: str,
    config_sha256: str,
    model_identity: dict[str, Any] | None = None,
    on_before_submit: Callable[[dict[str, Any]], None] | None = None,
    on_submitted: Callable[[str], None] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    timeout_s: float = 3600.0,
) -> H3ExecutionReceipt:
    """Execute one standalone Ref2VA shot via managed ``tela serve`` and return unified ``H3ExecutionReceipt``."""
    blockers = validate_tela_h3_request(request)
    if blockers:
        first = blockers[0]
        raise H3ExecutionError(str(first["code"]), str(first["message"]), {"blockers": blockers})

    frames = align_h3_frame_count(request.duration_s)
    size_str = f"{int(request.width)}x{int(request.height)}"
    work_dir.mkdir(parents=True, exist_ok=True)

    # Preserve exact reference order per modality (H4).
    ordered_refs: list[tuple[str, H3ReferenceInput, Path]] = []
    ref_digests: list[dict[str, Any]] = []
    for ref in request.references:
        if ref.family not in {"image", "audio", "video"}:
            continue
        actual_path = Path(ref.path)
        if not actual_path.is_file():
            raise H3ExecutionError("H3_REF_FILE_MISSING", f"参考文件不存在：{ref.filename}")
        field_name = "refs" if ref.family == "image" else ("audios" if ref.family == "audio" else "videos")
        upload_path = actual_path
        if ref.family == "video" and not ref.soundtrack:
            upload_path = _strip_audio_for_silent_video_ref(
                actual_path, work_dir, ffmpeg_path=request.ffmpeg_path or "ffmpeg"
            )
        ordered_refs.append((field_name, ref, upload_path))
        ref_digests.append({
            "family": ref.family,
            "role_label": ref.role_label,
            "sha256": ref.sha256,
            "soundtrack": bool(ref.soundtrack) if ref.family == "video" else False,
        })

    params_summary = {
        "protocol": TELA_PROTOCOL_VERSION,
        "backend": "tela",
        "mode": request.generation_mode,
        "recipe": TELA_BASE_RECIPE_ID,
        "prompt_sha256": request.prompt_sha256,
        "size": size_str,
        "frames": frames,
        "seed": int(request.seed),
        "sampler": "euler",
        "steps": 20,
        "cfg": 1.0,
        "shift": "12/3",
        "audio": "generate",
        "lora": "none",
        "spark": "off",
        "spectral": "off",
        "step_cache": "off",
        "ref_cache": "off",
        "config_sha256": config_sha256,
        "runtime": model_identity or {},
        "references": ref_digests,
        "idempotency_key": request.idempotency_key,
    }
    request_digest = canonical_digest(params_summary)
    evidence: dict[str, Any] = {
        "backend": "tela",
        "protocol": TELA_PROTOCOL_VERSION,
        "request_digest": request_digest,
        "intent_sha256": request_digest,
        "prompt_graph_sha256": f"tela:{request_digest}",
        "idempotency_key": request.idempotency_key,
        "instance_startup_id": instance_startup_id,
        "config_sha256": config_sha256,
        "frames": frames,
        "size": size_str,
        "seed": int(request.seed),
        "references": ref_digests,
    }
    if on_before_submit is not None:
        on_before_submit(evidence)

    fields: list[tuple[str, str]] = [
        ("prompt", request.prompt_text),
        ("size", size_str),
        ("frames", str(frames)),
        ("seed", str(int(request.seed))),
        ("sampler", "euler"),
        ("steps", "20"),
        ("cfg", "1.0"),
        ("shift", "12/3"),
        ("options", "audio=generate"),
        ("lora", "none"),
        ("spark", "off"),
        ("spectral", "off"),
        ("step-cache", "off"),
        ("ref-cache", "off"),
    ]
    opened_handles = []
    files_payload: list[tuple[str, tuple[str, Any, str]]] = []
    try:
        for field_name, ref, upload_path in ordered_refs:
            fh = upload_path.open("rb")
            opened_handles.append(fh)
            ctype = ref.content_type or (
                "image/png" if ref.family == "image" else ("audio/wav" if ref.family == "audio" else "video/mp4")
            )
            files_payload.append((field_name, (ref.filename or upload_path.name, fh, ctype)))
        receipt = client.submit_video_multipart(fields=fields, files=files_payload)
    finally:
        for fh in opened_handles:
            try:
                fh.close()
            except Exception:
                pass

    _persist_ack(on_submitted, receipt.video_id)

    job = _poll_until_done(
        client,
        receipt.video_id,
        timeout_s=timeout_s,
        on_heartbeat=on_heartbeat,
        should_cancel=should_cancel,
    )
    out_file = work_dir / f"tela-h3-{receipt.video_id}.mp4"
    out_sha, _ = _download_after_ack(
        client, receipt.video_id, out_file, not_found_reason="TELA_ACKED_CONTENT_NOT_FOUND"
    )
    output_bytes = out_file.read_bytes()

    return H3ExecutionReceipt(
        status="completed",
        prompt_id=receipt.video_id,
        prompt_graph_sha256=f"tela:{request_digest}",
        output_filename=f"{receipt.video_id}.mp4",
        output_bytes=output_bytes,
        output_sha256=out_sha,
        model_identity={
            **(model_identity or {}),
            "backend": "tela",
            "protocol": TELA_PROTOCOL_VERSION,
            "request_digest": request_digest,
            "tela_video_id": receipt.video_id,
            "tela_perf": job.get("tela"),
            "frames": frames,
            "size": size_str,
        },
        low_vram_attention_used=False,
        oom_fallback_triggered=False,
    )

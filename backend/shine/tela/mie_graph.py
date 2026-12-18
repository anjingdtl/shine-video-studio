"""Compile the pinned Mie-Tela dialect for the existing managed H3 submitter.

A compiled graph uses the standard ComfyUI transport and output ledger. The
execution engine is selected by the frozen workflow, not inferred from HTTP or
from the fact that ComfyUI hosts its nodes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from shine.comfy.graph_compiler import AUDIO_TRANSFER, IMAGE_TRANSFER, CompiledWorkflow
from shine.comfy.latent_tail import (
    H3_HARD_MAX_FRAMES,
    LATENT_TRANSFER,
    TAIL_LATENT_FRAMES,
    TAIL_LATENT_ROWS,
    PinnedContinuationWindow,
)
from shine.comfy.vram_guard import H3_FRAME_GRID, H3_FRAME_GRID_OFFSET
from shine.comfy.workflow import ComfyWorkflowError, graph_hash, validate_against_object_info, validate_graph

MIE_TELA_PROTOCOL = "tela-mie-v1"
MIE_COMPILER = "shine.tela.mie_graph.v1"
TELA_HTTP_PROTOCOL = "tela-http-v1"
MODEL_ROLES = ("dit", "text_encoder", "video_vae", "audio_vae")
_VIDEO_TRANSFER = {
    "upload_path": "/upload/image",
    "field_name": "image",
    "subfolder": "shine",
    "style": "multipart",
    "required_node_classes": ["LoadVideo"],
}


def is_mie_tela_protocol(runtime: object) -> bool:
    """Read the native Mie dialect from a frozen render request, not from a UI preference."""
    return isinstance(runtime, Mapping) and runtime.get("protocol") == MIE_TELA_PROTOCOL


def _error(code: str, message: str) -> None:
    raise ComfyWorkflowError(message, details={"code": code})


def compile_mie_ref2va_graph(
    identity: dict[str, Any],
    *,
    image_count: int,
    audio_count: int = 0,
    video_count: int = 0,
    render_frames: int,
    hold_tail: bool = False,
    save_tail: bool = False,
    fixed_audio: bool = False,
    frame_pin: int | None = None,
    fps: float = 24.0,
    object_info: dict[str, Any] | None = None,
) -> CompiledWorkflow:
    """Reuse a real tail; optionally keep encoded MV audio while sampling video."""
    if identity.get("protocol") != MIE_TELA_PROTOCOL:
        _error("TELA_MIE_FROZEN_IDENTITY_REQUIRED", "缺少已冻结的 Mie-Tela 执行身份。")
    if not (0 <= image_count <= 9 and 0 <= audio_count <= 3 and 0 <= video_count <= 1):
        _error("TELA_MIE_REFERENCE_COUNT_UNSUPPORTED", "Mie-Tela Ref2VA 支持最多 9 图、3 音、1 视频。")
    if image_count + video_count == 0:
        _error("PROJECT_REQUIRES_REF2VA", "Ref2VA 至少需要一张参考图或一段参考视频。")
    if fixed_audio and audio_count:
        _error("TELA_MIE_AUDIO_ROLE_CONFLICT", "MV 母带驱动和短剧声音参考不可同时占用该图。")
    if (
        render_frames < H3_FRAME_GRID_OFFSET
        or (render_frames - H3_FRAME_GRID_OFFSET) % H3_FRAME_GRID
        or render_frames > H3_HARD_MAX_FRAMES
        or fps != 24.0
    ):
        _error("TELA_MIE_FRAME_GRID_UNSUPPORTED", "Mie-Tela 当前只支持 24 fps 单窗 H3 帧格，接续须保留完整尾段。")
    if save_tail and render_frames < TAIL_LATENT_FRAMES:
        _error("TELA_MIE_TAIL_WINDOW_TOO_SHORT", "当前窗口短于后续接拍所需的 39 帧原始尾段。")
    hold_window = None
    if hold_tail:
        try:
            hold_window = PinnedContinuationWindow.resolve(
                held_frames=TAIL_LATENT_FRAMES, window_frames=render_frames,
                has_first_frame_guide=frame_pin is not None,
            )
        except ValueError:
            if frame_pin is not None:
                _error("TELA_MIE_INVALID_FRAME_PIN", "实际首帧绑定不可与跨镜尾段锁定混用。")
            _error("TELA_MIE_FRAME_GRID_UNSUPPORTED", "接拍需要在原始尾段之后保留足够的新帧。")
    if frame_pin is not None and not 1 <= frame_pin <= image_count:
        _error("TELA_MIE_INVALID_FRAME_PIN", "实际首帧绑定没有对应的图片参考。")

    weights = identity.get("weights") or {}
    model_names: dict[str, str] = {}
    for role in MODEL_ROLES:
        bound = weights.get(role) or {}
        name = bound.get("filename")
        if (
            not isinstance(name, str)
            or not name.endswith(".safetensors")
            or "/" in name
            or "\\" in name
            or not bound.get("expected_sha256")
        ):
            _error("TELA_MIE_WEIGHT_IDENTITY_INVALID", f"Mie-Tela 冻结缺少 {role} 权重身份。")
        model_names[role] = name

    graph: dict[str, Any] = {}
    parameters: dict[str, str] = {}

    def add(node: str, class_type: str, **inputs: Any) -> None:
        graph[node] = {"class_type": class_type, "inputs": inputs}

    add(
        "1", "MieTelaH3Models",
        checkpoint=model_names["dit"], text_encoder=model_names["text_encoder"],
        video_vae=model_names["video_vae"], audio_vae=model_names["audio_vae"],
    )
    add("2", "EmptyMiniMaxH3LatentAV", width=672, height=384, length=render_frames)
    parameters.update(width="2.inputs.width", height="2.inputs.height")
    reference_inputs: dict[str, Any] = {}
    for index in range(image_count):
        slot = str(100 + index)
        add(slot, "LoadImage", image=f"shine-mie-{index + 1}.png")
        reference_inputs[f"reference_images.ref_image_{index}"] = [slot, 0]
        parameters[f"reference_image_{index + 1}"] = f"{slot}.inputs.image"
    for index in range(audio_count):
        slot = str(120 + index)
        add(slot, "LoadAudio", audio=f"shine-mie-{index + 1}.wav")
        key = "reference_audio" if index == 0 else f"additional_reference_audio.audio_{index - 1}"
        reference_inputs[key] = [slot, 0]
        parameters[f"reference_audio_{index + 1}"] = f"{slot}.inputs.audio"
    if video_count:
        add("130", "LoadVideo", file="shine-mie-video.mp4")
        reference_inputs["reference_video"] = ["130", 0]
        parameters["reference_video_1"] = "130.inputs.file"
    if frame_pin is not None:
        reference_inputs["lock_first_frame"] = [str(99 + frame_pin), 0]
    add("3", "MieTelaRef2VAReferences", **reference_inputs)

    transfers: dict[str, Any] = {}
    if image_count:
        transfers["image"] = dict(IMAGE_TRANSFER)
    if audio_count or fixed_audio:
        transfers["audio"] = {**AUDIO_TRANSFER, "subfolder": "", "required_node_classes": ["LoadAudio"]}
    if video_count:
        transfers["video"] = dict(_VIDEO_TRANSFER)
    if hold_tail:
        add("20", "LoadLatent", latent="shine-mie-hold.latent")
        parameters["hold_latent"] = "20.inputs.latent"
        transfers["latent"] = dict(LATENT_TRANSFER)

    samples: list[Any] = ["2", 0]
    runtime_inputs: dict[str, Any] = {}
    start_from = "empty latent"
    if fixed_audio:
        # Encode the exact existing driving-audio window into the frozen AV
        # condition. Replay masks those audio latents at zero; original_audio
        # carries the matching PCM without substituting a generated soundtrack.
        add("10", "LoadAudio", audio="shine-mie-driving.wav")
        parameters["driving_audio"] = "10.inputs.audio"
        add("11", "VAELoader", vae_name=model_names["audio_vae"])
        add("12", "VAEEncodeAudio", vae=["11", 0], audio=["10", 0])
        add("13", "LTXVSeparateAVLatent", av_latent=["2", 0])
        add("14", "LTXVConcatAVLatent", video_latent=["13", 0], audio_latent=["12", 0])
        samples = ["14", 0]
        if hold_window is not None:
            add(
                "21", "MieTelaPrepareContinuation", previous=["20", 0],
                history_frames=hold_window.frames, new_frames=hold_window.total_frames - hold_window.frames,
                target_av=samples, keep_target_video=False,
            )
            samples = ["21", 0]
        start_from = "input latent"
        runtime_inputs["original_audio"] = ["10", 0]
    elif hold_window is not None:
        # Same original video rows, but generate dialogue/ambience for the new section.
        runtime_inputs.update(previous=["20", 0], history_frames=hold_window.frames)

    add(
        "30", "MieTelaSegmentSamplerV1",
        model=["1", 0], mode="Ref2VA", prompt="", samples=samples,
        start_from=start_from, sampler="euler", steps=20, denoise=1.0, seed=0, references=["3", 0],
        scheduler="default", video_shift=12.0, audio_shift=3.0,
        continuation_mode="video_only", **runtime_inputs,
    )
    parameters.update(positive_prompt="30.inputs.prompt", seed="30.inputs.seed")
    if save_tail:
        add("31", "LatentCut", samples=["30", 0], dim="t", index=-TAIL_LATENT_ROWS, amount=TAIL_LATENT_ROWS)
        add("32", "SaveLatent", samples=["31", 0], filename_prefix="shine/tela-tail")
        parameters["tail_latent_prefix"] = "32.inputs.filename_prefix"
    add("35", "VAELoader", vae_name=model_names["video_vae"])
    add("36", "VAEDecode", samples=["30", 0], vae=["35", 0])
    add(
        "37", "CreateVideo", images=["36", 0], audio=["30", 1], fps=fps, color_space="sRGB",
        bit_depth="auto", codec="h264",
    )
    add("38", "SaveVideo", video=["37", 0], filename_prefix="shine/tela-mie", format="mp4", codec={"codec": "h264"})
    if fixed_audio:
        parameters.update(frame_count="2.inputs.length", fps="37.inputs.fps")

    # This identity is independent of the install location, user output path or
    # actual prompt text. Those existing values are frozen separately as before.
    recipe = graph_hash({
        "compiler": MIE_COMPILER,
        "runtime": identity,
        "graph": graph,
        "parameters": parameters,
    })
    validate_graph(graph)
    return CompiledWorkflow(
        graph=graph, parameter_map=parameters, media_transfers=transfers,
        required_nodes=sorted({node["class_type"] for node in graph.values()}),
        mode="Ref2VA", checkpoint_id=model_names["dit"],
        variant_id="h3-ref2va-int8-convrot", accelerator_id="native20", second_pass=None,
        graph_sha256=graph_hash(graph), recipe_sha256=recipe,
        model_identity={
            **identity, "backend": "tela", "generation_mode": "Ref2VA",
            "recipe_sha256": recipe, "delivery_audio": "locked_pcm" if fixed_audio else "native",
            "continuity_mode": "latent_hold" if hold_tail else ("first_frame" if frame_pin else "cut"),
            **({"pinned_continuation": hold_window.evidence(
                audio_policy="locked_pcm" if fixed_audio else "generate",
            )} if hold_window is not None else {}),
        },
        reference_counts={"image": image_count, "audio": audio_count, "video": video_count},
        validated_against=(
            validate_against_object_info(graph, parameters, object_info) if object_info is not None else None
        ),
        compiler_version=MIE_COMPILER,
    )

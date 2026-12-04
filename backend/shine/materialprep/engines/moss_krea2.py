"""Native ComfyUI API graphs for MOSS-Image and Krea 2 Turbo."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from shine.comfy.workflow import graph_hash, validate_against_object_info, validate_graph
from shine.materialprep.engines.base import GraphStage, ImageEngineSpec
from shine.materialprep.qwen_image_standard import strip_quality_slogans

SPEC = ImageEngineSpec("moss_krea2", "MOSS + Krea 2 电影质感", ("T2I", "I2I"), "single_lease_two_stage")
STAGE1 = GraphStage("moss_stage1", "阶段 1/2 · MOSS 构图起底", "561", "553", "554")
STAGE2 = GraphStage("krea2_refine", "阶段 2/2 · Krea 2 质感精修", "661", "653", "654")
OUTPUT_NODE = STAGE2.output_node
OUTPUT_CLASS_TYPE = "SaveImage"
INTERMEDIATE_PURPOSE = "intermediate_stage1"
ADAPTER_REVISION = "moss-krea2-api-v1"
MANIFEST_PATH = Path(__file__).resolve().parents[4] / "config/deployment/moss-krea2-windows-x64.json"
DEFAULT_DENOISE = 0.35
DENOISE_MIN, DENOISE_MAX = 0.15, 0.60
DEFAULT_PARAMS = {"refiner_denoise": DEFAULT_DENOISE, "moss_variant": "sft", "use_moss_fast_lora": False}
SETUP_VARIANT_PARAMS = {
    "moss_krea2": DEFAULT_PARAMS,
    "moss_fast_lora": {**DEFAULT_PARAMS, "use_moss_fast_lora": True},
    "moss_base": {**DEFAULT_PARAMS, "moss_variant": "base"},
}
SETUP_CAPABILITIES = frozenset(SETUP_VARIANT_PARAMS)
CAPABILITY_KEYS = {"T2I": "MOSS_KREA2_T2I", "I2I": "MOSS_KREA2_I2I_REFINE"}
REQUIRED_NODES = {
    STAGE1.key: ("UNETLoader", "ModelSamplingAuraFlow", "CLIPLoader", "VAELoader", "CLIPTextEncode",
                 "EmptyFlux2LatentImage", "KSampler", "VAEDecode", OUTPUT_CLASS_TYPE),
    STAGE2.key: ("UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "LoadImage", "ImageScale",
                 "VAEEncode", "KSampler", "VAEDecode", OUTPUT_CLASS_TYPE),
}


def manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _required_roles(mode: str, params: dict) -> set[str]:
    roles = {"krea_unet", "krea_clip", "krea_vae"}
    if mode == "T2I":
        roles.update({f"moss_{params['moss_variant']}", "moss_clip", "moss_vae"})
        if params["use_moss_fast_lora"]:
            roles.add("moss_fast_lora")
    return roles


def required_components(catalog: dict, mode: str, params: dict) -> list[dict]:
    by_role = {row["role"]: row for row in catalog["components"]}
    return [by_role[role] for role in sorted(_required_roles(mode, params))]


def component_ids_for_params(catalog: dict, params: dict[str, Any]) -> set[str]:
    """The catalog components one MOSS parameter set really loads."""
    roles = _required_roles("T2I", {**DEFAULT_PARAMS, **params})
    return {row["component_id"] for row in catalog["components"] if row.get("role") in roles}


def setup_component_ids(catalog: dict, capability: str) -> set[str]:
    return component_ids_for_params(catalog, SETUP_VARIANT_PARAMS[capability])


def setup_capability_for_params(params: dict[str, Any]) -> str:
    """The setup card that owns one MOSS parameter set.

    The basic-config cards are the only readiness verdict, so a request is
    answered by its own card - never by a second ladder computed elsewhere.
    """
    merged = {**DEFAULT_PARAMS, **params}
    if merged["moss_variant"] == "base":
        return "moss_base"
    return "moss_fast_lora" if merged["use_moss_fast_lora"] else "moss_krea2"


def adapt_prompt(prompt: str, family: str, *, refine: bool) -> str:
    cleaned = strip_quality_slogans(prompt).strip()
    if family in {"character", "prop"} and "#e8eaed" not in cleaned.lower():
        return f"{cleaned}\nNeutral #E8EAED seamless studio backdrop. Even soft diffused lighting."
    if family == "scene" and refine:
        return f"{cleaned}\nPreserve the composition and lighting. Refine natural surface textures and fine detail."
    return cleaned


def _node(class_type: str, **inputs) -> dict[str, Any]:
    return {"class_type": class_type, "inputs": inputs}


def moss_stage1_graph(*, names: dict[str, str], params: dict, prompt: str, negative_prompt: str,
                      width: int, height: int, seed: int) -> dict[str, Any]:
    fast = params["use_moss_fast_lora"]
    graph = {
        "551": _node("UNETLoader", unet_name=names[f"moss_{params['moss_variant']}"], weight_dtype="default"),
        "552": _node("CLIPLoader", clip_name=names["moss_clip"], type="moss_image", device="default"),
        "553": _node("CLIPTextEncode", clip=["552", 0], text=prompt),
        "554": _node("CLIPTextEncode", clip=["552", 0], text=negative_prompt),
        "555": _node("VAELoader", vae_name=names["moss_vae"]),
        "556": _node("EmptyFlux2LatentImage", width=width, height=height, batch_size=1),
        "557": _node("ModelSamplingAuraFlow", model=["559" if fast else "551", 0], shift=5.0),
        "558": _node("KSampler", model=["557", 0], positive=["553", 0], negative=["554", 0],
                     latent_image=["556", 0], seed=seed, steps=4 if fast else 50, cfg=1.0 if fast else 3.0,
                     sampler_name="euler", scheduler="simple", denoise=1.0),
        "560": _node("VAEDecode", samples=["558", 0], vae=["555", 0]),
        STAGE1.output_node: _node(OUTPUT_CLASS_TYPE, images=["560", 0], filename_prefix="shine-moss-stage1"),
    }
    if fast:
        graph["559"] = _node("LoraLoaderModelOnly", model=["551", 0], lora_name=names["moss_fast_lora"],
                             strength_model=1.0)
    return graph


def krea2_refine_graph(*, names: dict[str, str], params: dict, prompt: str, negative_prompt: str,
                       width: int, height: int, seed: int, uploaded_name: str, style_loras=()) -> dict[str, Any]:
    graph = {
        "651": _node("UNETLoader", unet_name=names["krea_unet"], weight_dtype="default"),
        "652": _node("CLIPLoader", clip_name=names["krea_clip"], type="krea2", device="default"),
        "653": _node("CLIPTextEncode", clip=["652", 0], text=prompt),
        "654": _node("CLIPTextEncode", clip=["652", 0], text=negative_prompt),
        "655": _node("VAELoader", vae_name=names["krea_vae"]),
        "656": _node("LoadImage", image=uploaded_name),
        "657": _node("VAEEncode", pixels=["659", 0], vae=["655", 0]),
        "658": _node("KSampler", model=["651", 0], positive=["653", 0], negative=["654", 0],
                     latent_image=["657", 0], seed=seed, steps=8, cfg=1.0, sampler_name="euler",
                     scheduler="simple", denoise=params["refiner_denoise"]),
        "659": _node("ImageScale", image=["656", 0], upscale_method="lanczos", width=width, height=height,
                     crop="center"),
        "660": _node("VAEDecode", samples=["658", 0], vae=["655", 0]),
        STAGE2.output_node: _node(OUTPUT_CLASS_TYPE, images=["660", 0], filename_prefix="shine-krea2-refine"),
    }
    model = ["651", 0]
    for index, lora in enumerate(style_loras, start=1):
        node_id = f"651{index}"
        graph[node_id] = _node("LoraLoaderModelOnly", model=model, lora_name=lora.lora_name,
                               strength_model=lora.strength_model)
        model = [node_id, 0]
    graph["658"]["inputs"]["model"] = model
    return graph


def contract_graphs(mode: str, names: dict[str, str], params: dict) -> list[tuple[GraphStage, dict]]:
    probe = dict(names=names, params={**params, "refiner_denoise": DEFAULT_DENOISE}, prompt="validation probe",
                 negative_prompt="", width=1024, height=1024, seed=0)
    stages = [(STAGE1, moss_stage1_graph(**probe))] if mode == "T2I" else []
    return [*stages, (STAGE2, krea2_refine_graph(**probe, uploaded_name="shine-validation.png"))]


def runtime_fingerprint(config, catalog: dict, components: list[dict], graphs: list[tuple[GraphStage, dict]]) -> str:
    return graph_hash({
        "engine_id": SPEC.engine_id,
        "adapter": ADAPTER_REVISION,
        "renderer": {"installation_id": config.installation_id, "instance_id": config.instance_id,
                     "base_url": config.base_url, "recipe": config.recipe_sha256,
                     "comfyui_revision": catalog["dependency_policy"]["comfyui_revision"]},
        "models": [{"role": row["role"], "revision": row["origin_revision"], "files": row["files"]}
                   for row in components],
        "graphs": [graph for _, graph in graphs],
    })


def verify_graph(stage: GraphStage, graph: dict, object_info: dict) -> dict[str, Any]:
    validate_graph(graph, required_nodes=REQUIRED_NODES[stage.key])
    report = validate_against_object_info(graph, {}, object_info)
    invalid_options = []
    for node_id, node in graph.items():
        definition = (object_info.get(node["class_type"]) or {}).get("input") or {}
        inputs = {**definition.get("required", {}), **definition.get("optional", {})}
        for key, value in node["inputs"].items():
            schema = inputs.get(key) or []
            if not schema and node["class_type"] in object_info:
                missing = {"node_id": node_id, "class_type": node["class_type"], "input": key}
                if missing not in report["missing_inputs"]:
                    report["missing_inputs"].append(missing)
            # Upload names are validated by LoadImage at submit time.
            elif key != "image" and schema:
                values = schema[0] if isinstance(schema[0], list) else (
                    schema[1].get("options")
                    if schema[0] == "COMBO" and len(schema) > 1 and isinstance(schema[1], dict)
                    else None
                )
                if values is not None and value not in values:
                    invalid_options.append({"node_id": node_id, "input": key, "value": value})
    report["invalid_options"] = invalid_options
    report["complete"] = not any(report.values())
    return report

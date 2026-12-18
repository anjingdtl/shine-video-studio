"""Single authoritative Tela external binary binding & read-only weight projection.

Design invariants (AGENTS.md §1, plan §3.2):
- One stored fact: ``AppSetting`` key ``setup-tela-binding``.
- Never downloads bytes, never starts ``tela serve`` during read/summary calls,
  never scans arbitrary drives, and never degrades global ComfyUI ``READY`` when
  Tela is unbound.
- Reuses already-bound ComfyUI / Shine model weights read-only without copying
  or moving a single byte.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from shine.comfyops import deployment, relayvsr
from shine.comfyops.existing_installation import declared_model_family_roots, model_family_directories
from shine.models import AppSetting, utcnow

TELA_BINDING_SETTING_KEY = "setup-tela-binding"

# Pinned component metadata (reused from Shine's deployment catalogs).
H3_TELA_WEIGHT_SPECS: tuple[dict[str, Any], ...] = (
    {
        "role": "dit",
        "component_id": "minimax-h3-diffusion",
        "filename": "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        "families": ("diffusion_models", "unet"),
        "expected_size": 20970379616,
        "expected_sha256": "9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779",
        "label": "Ref2VA INT8 主模型",
    },
    {
        "role": "text_encoder",
        "component_id": "minimax-h3-text-encoder",
        "filename": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        "families": ("text_encoders", "clip"),
        "expected_size": 15687142551,
        "expected_sha256": "35a88d51044231fe332301d7a62aa81e3f2cba62febeb446e2c1e3e0ef76f2c6",
        "label": "Qwen3-VL 32B 文本编码器（NVFP4 AWQ）",
    },
    {
        "role": "video_vae",
        "component_id": "minimax-h3-vae",
        "filename": "minimax_h3_video_vae_fp16.safetensors",
        "families": ("vae",),
        "expected_size": 5207808496,
        "expected_sha256": "7c1f131492e7eddacaac9069a61b81bdd39de5cc96561e677c5eab1cdce5e522",
        "label": "H3 视频 VAE（FP16）",
    },
    {
        "role": "audio_vae",
        "component_id": "minimax-h3-vae",
        "filename": "minimax_h3_audio_vae_fp32.safetensors",
        "families": ("vae",),
        "expected_size": 605254808,
        "expected_sha256": "8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48",
        "label": "H3 音频 VAE（FP32）",
    },
)

RELAYVSR_TELA_WEIGHT_SPECS: tuple[dict[str, Any], ...] = (
    {
        "role": "relayvsr_model",
        "component_id": "relayvsr-x2-diffusion",
        "filename": relayvsr.RELAYVSR_X2_MODEL,
        "families": ("diffusion_models", "upscale_models"),
        "expected_size": 5163295248,
        "expected_sha256": "240e75e0c17cf2845d559b25254a230ff7458f81449d7a8c5e7e3fb8275c7b3c",
        "label": "RelayVSR X2 主权重",
    },
    {
        "role": "relayvsr_vae",
        "component_id": "relayvsr-x2-flash-vae",
        "filename": relayvsr.RELAYVSR_X2_FLASH_VAE,
        "families": ("vae",),
        "expected_size": 127759464,
        "expected_sha256": "b5bb0339acb5b52545911ea29a51b4c5b805776a779222b5a14591571f42e21c",
        "label": "RelayVSR Flash VAE X2",
    },
)

_VERSION_RE = re.compile(r"tela\s+([0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9._-]+)?)", re.IGNORECASE)
_ABI_RE = re.compile(r"abi\s+v?([0-9]+)", re.IGNORECASE)


def resolve_tela_executable(raw_path: str | Path) -> Path:
    """Resolve a user-supplied directory or executable path to ``tela.exe`` (or ``tela``)."""
    candidate = Path(str(raw_path).strip().strip('"')).expanduser()
    if candidate.is_file():
        if candidate.name.lower() not in {"tela.exe", "tela"}:
            raise ValueError("TELA_EXECUTABLE_INVALID: 请选择 tela.exe 或其所在安装目录。")
        return candidate.resolve()
    if candidate.is_dir():
        for rel in ("bin/tela.exe", "tela.exe", "bin/tela", "tela"):
            found = candidate / rel
            if found.is_file():
                return found.resolve()
        raise ValueError("TELA_EXECUTABLE_NOT_FOUND: 所选目录下未找到 bin/tela.exe 或 tela.exe。")
    raise ValueError("TELA_PATH_NOT_FOUND: 指定的 Tela 路径不存在。")


def file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def probe_tela_binary(executable: Path, *, timeout: float = 30.0) -> dict[str, Any]:
    """Run isolated ``tela --version`` and ``tela doctor --json`` without touching user cache."""
    exe = resolve_tela_executable(executable)
    binary_sha = file_sha256(exe)
    env = dict(os.environ)
    for key in list(env):
        if key.upper() in {
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
            "TELA_LISTEN", "TELA_CORS_ORIGIN", "TELA_API_KEY",
            "TELA_WORK_DIR", "TELA_ALLOW_LOCAL_PATHS",
            "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "CIVITAI_TOKEN",
        }:
            env.pop(key, None)
    env["TELA_OFFLINE"] = "1"
    env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    env["no_proxy"] = "localhost,127.0.0.1,::1"
    if os.name != "nt":
        lib_dir = (exe.parent.parent / "lib") if exe.parent.name.lower() == "bin" else (exe.parent / "lib")
        if lib_dir.is_dir():
            existing_ld = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = f"{lib_dir}:{existing_ld}" if existing_ld else str(lib_dir)

    with tempfile.TemporaryDirectory(prefix="shine-tela-probe-") as tmp:
        tmp_path = Path(tmp)
        env["TELA_MODELS"] = str(tmp_path / "models")
        env["TELA_CACHE"] = str(tmp_path / "cache")
        env["TELA_SPILL_DIR"] = str(tmp_path / "spill")
        for sub in ("models", "cache", "spill"):
            (tmp_path / sub).mkdir(parents=True, exist_ok=True)
        ver_proc = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            cwd=str(exe.parent),
        )
        if ver_proc.returncode != 0:
            raise ValueError(
                f"TELA_VERSION_PROBE_FAILED: tela --version 退出码 {ver_proc.returncode}"
            )
        version_line = (ver_proc.stdout or ver_proc.stderr or "").strip().splitlines()[0] if (
            ver_proc.stdout or ver_proc.stderr
        ) else ""
        ver_match = _VERSION_RE.search(version_line)
        abi_match = _ABI_RE.search(version_line)
        version_str = ver_match.group(1) if ver_match else ""
        abi_int = int(abi_match.group(1)) if abi_match else 0

        doc_proc = subprocess.run(
            [str(exe), "doctor", "--json"],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            cwd=str(exe.parent),
        )
        doctor: dict[str, Any] = {}
        raw_out = (doc_proc.stdout or "").strip()
        if raw_out:
            try:
                parsed = json.loads(raw_out)
                if isinstance(parsed, dict):
                    doctor = parsed
            except json.JSONDecodeError:
                doctor = {}

    if not version_str and isinstance(doctor.get("version"), str):
        version_str = doctor["version"]
    if not abi_int and isinstance(doctor.get("abi_version"), int):
        abi_int = int(doctor["abi_version"])

    gpu = doctor.get("gpu") if isinstance(doctor.get("gpu"), dict) else {}
    build = doctor.get("build") if isinstance(doctor.get("build"), dict) else {}
    media = doctor.get("media") if isinstance(doctor.get("media"), dict) else {}
    root_dir = exe.parent.parent if exe.parent.name.lower() == "bin" else exe.parent
    return {
        "executable_path": str(exe),
        "install_dir": str(root_dir),
        "binary_sha256": binary_sha,
        "version": version_str or "unknown",
        "version_line": version_line[:200],
        "abi_version": abi_int,
        "cuda_toolkit": str(build.get("cuda_toolkit") or ""),
        "cuda_architectures": str(build.get("cuda_architectures") or ""),
        "gpu_name": str(gpu.get("name") or ""),
        "gpu_cc": int(gpu["cc"]) if isinstance(gpu.get("cc"), int) else None,
        "gpu_ok": bool(gpu.get("ok")),
        "gpu_support": str(gpu.get("support") or ""),
        "vram_total_mb": int(gpu["vram_total_mb"]) if isinstance(gpu.get("vram_total_mb"), int) else None,
        "ffmpeg_ok": bool(media.get("ffmpeg")),
        "ffprobe_ok": bool(media.get("ffprobe")),
        "checked_at": utcnow().isoformat(),
    }


def read_tela_binding(db) -> dict[str, Any] | None:
    if db is None:
        return None
    row = db.get(AppSetting, TELA_BINDING_SETTING_KEY)
    if row is None or not isinstance(row.value, dict) or not row.value.get("executable_path"):
        return None
    return dict(row.value)


def bind_tela_installation(
    db,
    path: str | Path,
    *,
    actor: str = "local-user",
    probe_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and store the user's explicit external Tela installation binding."""
    facts = dict(probe_result) if probe_result is not None else probe_tela_binary(Path(str(path)))
    facts["bound_by"] = actor
    facts["bound_at"] = utcnow().isoformat()
    row = db.get(AppSetting, TELA_BINDING_SETTING_KEY)
    if row is None:
        db.add(AppSetting(key=TELA_BINDING_SETTING_KEY, value=facts))
    else:
        row.value = facts
    db.flush()
    return facts


def clear_tela_binding(db) -> bool:
    row = db.get(AppSetting, TELA_BINDING_SETTING_KEY)
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True


def _locate_weight_in_roots(
    roots: list[tuple[Path, dict[str, list[Path]]]],
    spec: dict[str, Any],
) -> Path | None:
    leaf_lower = str(spec["filename"]).lower()
    for models_root, declared in roots:
        if not models_root.is_dir():
            continue
        for family in spec["families"]:
            dirs = model_family_directories(models_root, family, declared)
            for directory in dirs:
                if not directory.is_dir():
                    continue
                direct = directory / spec["filename"]
                if direct.is_file():
                    return direct
                try:
                    for candidate in directory.rglob("*.safetensors"):
                        if candidate.name.lower() == leaf_lower and candidate.is_file():
                            return candidate
                except OSError:
                    continue
    return None


def _candidate_model_roots(
    db, settings, installation: dict[str, Any] | None
) -> list[tuple[Path, dict[str, list[Path]]]]:
    roots: list[tuple[Path, dict[str, list[Path]]]] = []
    seen: set[str] = set()

    def _add(models_root: Path | None, comfy_root: Path | None = None) -> None:
        if models_root is None:
            return
        try:
            key = str(models_root.resolve()).lower()
        except OSError:
            key = str(models_root).lower()
        if key in seen or not models_root.is_dir():
            return
        seen.add(key)
        declared = declared_model_family_roots(comfy_root) if comfy_root and comfy_root.is_dir() else {}
        roots.append((models_root, declared))

    if isinstance(installation, dict) and not installation.get("is_mock"):
        root_val = installation.get("root")
        if root_val:
            comfy_root = Path(str(root_val))
            _add(comfy_root / "models", comfy_root)
    if settings is not None:
        from shine.comfyops.setup_summary import _effective_models_root

        for cap in ("h3", "relayvsr"):
            eff = _effective_models_root(settings, cap, installation)
            if eff:
                _add(Path(eff), None)
        isolated = Path(settings.comfyops_dir) / "isolated-packages"
        if isolated.is_dir():
            for pkg in ("relayvsr-x2-diffusion", "relayvsr-x2-flash-vae"):
                _add(isolated / pkg, None)
    return roots


def _inspect_weight_group(
    roots: list[tuple[Path, dict[str, list[Path]]]],
    specs: tuple[dict[str, Any], ...],
    *,
    verified_components: set[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], int]:
    found: dict[str, dict[str, Any]] = {}
    missing: list[dict[str, Any]] = []
    missing_bytes = 0
    for spec in specs:
        path = _locate_weight_in_roots(roots, spec)
        if path is None:
            missing.append({
                "role": spec["role"],
                "component_id": spec["component_id"],
                "filename": spec["filename"],
                "label": spec["label"],
                "expected_size": spec["expected_size"],
            })
            missing_bytes += int(spec["expected_size"])
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = -1
        size_matches = size == int(spec["expected_size"])
        receipt_verified = bool(verified_components and spec["component_id"] in verified_components)
        found[spec["role"]] = {
            "role": spec["role"],
            "component_id": spec["component_id"],
            "filename": spec["filename"],
            "label": spec["label"],
            "path": str(path),
            "size": size,
            "expected_size": int(spec["expected_size"]),
            "size_matches": size_matches,
            "expected_sha256": spec["expected_sha256"],
            # A matching name and size only proves a file of that size exists:
            # only the base-config verification receipt may say "verified".
            "verified": bool(receipt_verified),
            "verification": "receipt" if receipt_verified else "unverified",
            "reused_read_only": True,
        }
        if not size_matches:
            missing.append({
                "role": spec["role"],
                "component_id": spec["component_id"],
                "filename": spec["filename"],
                "label": f"{spec['label']}（字节数不匹配）",
                "expected_size": spec["expected_size"],
                "actual_size": size,
            })
    return found, missing, missing_bytes


def _verified_component_ids(db, settings, *, served_roots: list[str]) -> set[str]:
    """Components whose pinned bytes are provably here *now*, per the base-config receipts.

    This reuses the one file-verification adjudication of the base config: a
    name plus a byte size never proves a SHA-256, and a receipt that no longer
    reads the served location proves nothing either.
    """
    if db is None:
        return set()
    try:
        from shine.comfyops.setup_summary import _catalog_for, _verified_components
    except Exception:
        return set()
    verified: set[str] = set()
    wanted = {
        "h3": {str(spec["component_id"]) for spec in H3_TELA_WEIGHT_SPECS},
        "relayvsr": {str(spec["component_id"]) for spec in RELAYVSR_TELA_WEIGHT_SPECS},
    }
    for capability, component_ids in wanted.items():
        try:
            catalog = _catalog_for(capability)
            if not catalog:
                continue
            evidence = _verified_components(db, settings, catalog, component_ids, served_roots=served_roots)
        except Exception:
            continue
        verified |= {str(item) for item in (evidence.get("in_place") or ())}
    return verified


def _real_path(path: Path) -> Path:
    """The file a loader really opens: an alias name may point at another file."""
    try:
        return path.resolve()
    except OSError:
        return path


def _alias_targets(served_roots: list[tuple[Path, dict]], spec: dict[str, Any]) -> list[Path]:
    """Every real file a loader could pick for this alias name under the served roots."""
    leaf_lower = str(spec["filename"]).lower()
    found: list[Path] = []
    for models_root, declared in served_roots:
        if not models_root.is_dir():
            continue
        for family in spec["families"]:
            for directory in model_family_directories(models_root, family, declared):
                if not directory.is_dir():
                    continue
                direct = directory / spec["filename"]
                if direct.is_file():
                    found.append(direct)
                try:
                    for candidate in directory.rglob("*.safetensors"):
                        if candidate.is_file() and candidate.name.lower() == leaf_lower:
                            found.append(candidate)
                except OSError:
                    continue
    unique: dict[str, Path] = {}
    for path in found:
        real = _real_path(path)
        unique.setdefault(os.path.normcase(str(real)), real)
    return list(unique.values())


def _relayvsr_alias_proof(
    served_roots: list[tuple[Path, dict]], relay_weights: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Which file the ``relayvsr`` alias really loads for an instance served these roots.

    The request names the upscaler by alias (``relayvsr:x2``); the instance resolves that
    alias itself under the roots it is served.  Only one real file that is exactly the
    pinned one proves what gets loaded: a second same-named file in the same root, or no
    file at all, is a named stop instead of a silent guess.
    """
    roles: dict[str, dict[str, Any]] = {}
    blockers: list[dict[str, Any]] = []
    served = [str(models_root) for models_root, _declared in served_roots]
    for spec in RELAYVSR_TELA_WEIGHT_SPECS:
        role = str(spec["role"])
        filename = str(spec["filename"])
        row = relay_weights.get(role) or {}
        pinned_raw = row.get("path")
        if not pinned_raw:
            roles[role] = {
                "role": role,
                "filename": filename,
                "status": "MISSING",
                "pinned_path": None,
                "loaded_path": None,
                "candidates": [],
            }
            continue
        pinned = _real_path(Path(str(pinned_raw)))
        candidates = _alias_targets(served_roots, spec)
        names = [str(item) for item in candidates][:5]
        if not candidates:
            status = "UNRESOLVED"
            loaded: str | None = None
            blockers.append({
                "code": "TELA_RELAYVSR_ALIAS_UNRESOLVED",
                "role": role,
                "filename": filename,
                "served_roots": served,
                "detail": f"实例可读的模型根里找不到 {filename}，别名不会加载已钉住的权重。",
            })
        elif len(candidates) == 1 and os.path.normcase(str(candidates[0])) == os.path.normcase(str(pinned)):
            status = "PINNED"
            loaded = str(candidates[0])
        else:
            status = "AMBIGUOUS" if len(candidates) > 1 else "MISMATCH"
            loaded = None
            blockers.append({
                "code": (
                    "TELA_RELAYVSR_ALIAS_AMBIGUOUS" if status == "AMBIGUOUS" else "TELA_RELAYVSR_ALIAS_MISMATCH"
                ),
                "role": role,
                "filename": filename,
                "served_roots": served,
                "pinned_path": str(pinned),
                "candidates": names,
                "detail": (
                    f"{filename} 在实例可读的模型根里解析到多个不同文件，无法证明别名加载的是已钉住的那一份。"
                    if status == "AMBIGUOUS"
                    else f"{filename} 在实例可读的模型根里解析到的不是已钉住的文件。"
                ),
            })
        roles[role] = {
            "role": role,
            "filename": filename,
            "status": status,
            "pinned_path": str(pinned),
            "loaded_path": loaded,
            "candidates": names,
        }
    return {"served_roots": served, "roles": roles, "blockers": blockers, "proven": not blockers}


def _served_runtime_models_root(settings) -> Path | None:
    """The instance's own ``TELA_MODELS`` directory, which it is served as well."""
    data_dir = getattr(settings, "data_dir", None) if settings is not None else None
    if not data_dir:
        return None
    return Path(str(data_dir)) / "tela-runtime" / "models"


def tela_machine_readiness(
    db,
    settings=None,
    *,
    installation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Single read-only readiness projection for optional Tela local backend.

    Separately projects:
    - ``post_upscale``: standalone RelayVSR X2 post-delivery enhancement (M1)
    - ``ref2va_independent``: standalone single-pass Ref2VA shots (M2 / M3)
    - ``continuity``: raw latent-tail continuity (blocked on Tela v0.5.23)
    - ``mv``: MV production shooting (blocked pending latent continuity + audio proof)
    """
    from shine.comfyops.setup_summary import resolve_installation

    binding = read_tela_binding(db)
    if installation is None and db is not None:
        installation = resolve_installation(db, settings)["selected"]

    roots = _candidate_model_roots(db, settings, installation)
    verified_components = _verified_component_ids(
        db, settings, served_roots=[str(models_root) for models_root, _declared in roots]
    )
    relay_weights, relay_missing, relay_missing_bytes = _inspect_weight_group(
        roots, RELAYVSR_TELA_WEIGHT_SPECS, verified_components=verified_components
    )
    h3_weights, h3_missing, h3_missing_bytes = _inspect_weight_group(
        roots, H3_TELA_WEIGHT_SPECS, verified_components=verified_components
    )

    # The instance reads one read-only models root and resolves the ``relayvsr`` alias
    # itself, so serve the root where that alias provably loads the pinned files.
    default_root: Path | None = None
    if isinstance(installation, dict) and not installation.get("is_mock") and installation.get("root"):
        candidate = Path(str(installation["root"])) / "models"
        if candidate.is_dir():
            default_root = candidate
    if default_root is None and roots:
        default_root = roots[0][0]

    runtime_models_root = _served_runtime_models_root(settings)
    served: list[tuple[Path, dict]] = [(models_root, declared or {}) for models_root, declared in roots]
    if default_root is not None and not any(
        os.path.normcase(str(models_root)) == os.path.normcase(str(default_root))
        for models_root, _declared in served
    ):
        served.insert(0, (default_root, {}))
    proofs = [
        (
            models_root,
            _relayvsr_alias_proof(
                ([(runtime_models_root, {})] if runtime_models_root is not None else [])
                + [(models_root, declared)],
                relay_weights,
            ),
        )
        for models_root, declared in served
    ]
    chosen = next(((models_root, proof) for models_root, proof in proofs if proof["proven"]), None)
    if chosen is None:
        chosen = next(
            (
                (models_root, proof)
                for models_root, proof in proofs
                if default_root is not None
                and os.path.normcase(str(models_root)) == os.path.normcase(str(default_root))
            ),
            None,
        )
    if chosen is None:
        chosen = proofs[0] if proofs else (None, _relayvsr_alias_proof([], relay_weights))
    served_root, relayvsr_alias = chosen
    comfy_models_root = str(served_root) if served_root is not None else None

    if not binding:
        return {
            "bound": False,
            "status": "UNBOUND",
            "available": False,
            "binary": None,
            "comfy_models_root": comfy_models_root,
            "relayvsr_alias": relayvsr_alias,
            "capabilities": {
                "post_upscale": {
                    "available": False,
                    "status": "UNBOUND",
                    "blockers": [{"code": "TELA_NOT_BOUND", "detail": "未在基础配置绑定本机 Tela 可执行程序。"}],
                    "missing_bytes": relay_missing_bytes,
                },
                "ref2va_independent": {
                    "available": False,
                    "status": "UNBOUND",
                    "blockers": [{"code": "TELA_NOT_BOUND", "detail": "未在基础配置绑定本机 Tela 可执行程序。"}],
                    "missing_bytes": h3_missing_bytes,
                },
                "continuity": {
                    "available": False,
                    "status": "UNSUPPORTED",
                    "blockers": [{
                        "code": "TELA_CONTINUITY_UNSUPPORTED",
                        "detail": (
                            "Tela v0.5.23 HTTP 接口不支持原始尾段潜变量导出与按位回填，"
                            "跨镜接续仍由 ComfyUI 执行。"
                        ),
                    }],
                },
                "mv": {
                    "available": False,
                    "status": "UNSUPPORTED",
                    "blockers": [{
                        "code": "TELA_MV_UNSUPPORTED",
                        "detail": "MV 出镜需原始潜变量接续与驱动锁音证据，当前仅开放 ComfyUI；验收后高清化可选 Tela。",
                    }],
                },
            },
            "reused_weights": {
                "relayvsr": relay_weights,
                "h3": h3_weights,
            },
            "missing_weights": {
                "relayvsr": relay_missing,
                "h3": h3_missing,
            },
            "blockers": [{"code": "TELA_NOT_BOUND", "detail": "可选：在基础配置绑定本地 Tela 目录后可按需选用。"}],
        }

    exe_path = Path(str(binding["executable_path"]))
    binary_blockers: list[dict[str, Any]] = []
    if not exe_path.is_file():
        binary_blockers.append({
            "code": "TELA_BINARY_MISSING",
            "detail": f"已绑定的 Tela 程序不存在：{exe_path.name}",
        })
    elif binding.get("gpu_ok") is False:
        binary_blockers.append({
            "code": "TELA_GPU_UNSUPPORTED",
            "detail": f"Tela GPU 诊断未通过：{binding.get('gpu_support') or 'unsupported'}",
        })
    elif int(binding.get("abi_version") or 0) < 5:
        binary_blockers.append({
            "code": "TELA_ABI_UNSUPPORTED",
            "detail": f"需要 Tela ABI v5 及以上（当前：{binding.get('abi_version')}）。",
        })

    post_blockers = list(binary_blockers)
    post_blockers.extend(relayvsr_alias["blockers"])
    if relay_missing:
        post_blockers.append({
            "code": "TELA_RELAYVSR_WEIGHTS_MISSING",
            "missing_weights": [m["filename"] for m in relay_missing],
            "detail": "缺少 RelayVSR X2 权重：" + "、".join(m["filename"] for m in relay_missing),
        })
    # Tela v0.5.23 `tela serve` requires a non-upscaler primary checkpoint at startup
    # (even with `--preload-codecs off`); never claim standalone HTTP X2 without H3 DiT.
    if "dit" not in h3_weights or not h3_weights["dit"].get("size_matches"):
        dit_spec = H3_TELA_WEIGHT_SPECS[0]
        post_blockers.append({
            "code": "TELA_SERVE_PRIMARY_CHECKPOINT_MISSING",
            "missing_weights": [dit_spec["filename"]],
            "detail": f"Tela v0.5.23 HTTP 服务启动需复用本机 H3 主权重（{dit_spec['filename']}），不可纯超分免装 H3。",
        })

    h3_blockers = list(binary_blockers)
    if h3_missing:
        h3_blockers.append({
            "code": "TELA_H3_WEIGHTS_MISSING",
            "missing_weights": [m["filename"] for m in h3_missing],
            "detail": "缺少 H3 Ref2VA 权重：" + "、".join(m["filename"] for m in h3_missing),
        })

    # Determine text quantization based on GPU compute capability (Blackwell cc>=120 supports nvfp4a8).
    gpu_cc = binding.get("gpu_cc")
    text_quant = "nvfp4a8" if isinstance(gpu_cc, int) and gpu_cc >= 120 else "int8"

    from shine.tela.mie_runtime import mie_capability

    data_dir = getattr(settings, "data_dir", None)
    mie = (
        mie_capability(Path(data_dir), binding) if data_dir is not None else {
            "available": False, "status": "UNVERIFIED",
            "blockers": [{"code": "TELA_MIE_SETTINGS_UNKNOWN", "detail": "尚未提供这一运行实例的本机环境。"}],
        }
    )
    if h3_blockers:
        mie = {**mie, "available": False, "status": "BLOCKED",
               "blockers": [*h3_blockers, *(mie.get("blockers") or [])]}
    elif mie.get("available") and not (installation and installation.get("root") and not installation.get("is_mock")):
        mie = {**mie, "available": False, "status": "BLOCKED", "blockers": [{
            "code": "TELA_MIE_COMFY_HOST_REQUIRED", "detail": "Mie-Tela 需要已绑定且本机可运行的 ComfyUI 图宿主。",
        }]}

    post_ready = not post_blockers
    h3_ready = not h3_blockers
    overall_available = post_ready or h3_ready
    status = "READY" if (post_ready and h3_ready) else ("PARTIAL" if overall_available else "BLOCKED")

    return {
        "bound": True,
        "status": status,
        "available": overall_available,
        "binary": {
            "executable_path": str(exe_path),
            "install_dir": binding.get("install_dir"),
            "version": binding.get("version"),
            "abi_version": binding.get("abi_version"),
            "binary_sha256": binding.get("binary_sha256"),
            "cuda_toolkit": binding.get("cuda_toolkit"),
            "gpu_name": binding.get("gpu_name"),
            "gpu_cc": gpu_cc,
            "gpu_ok": bool(binding.get("gpu_ok")),
            "text_quant": text_quant,
            "checked_at": binding.get("checked_at"),
            "bound_at": binding.get("bound_at"),
        },
        "comfy_models_root": comfy_models_root,
        "relayvsr_alias": relayvsr_alias,
        "capabilities": {
            "post_upscale": {
                "available": post_ready,
                "status": "READY" if post_ready else "BLOCKED",
                "blockers": post_blockers,
                "missing_bytes": relay_missing_bytes,
            },
            "ref2va_independent": {
                "available": h3_ready,
                "status": "READY" if h3_ready else "BLOCKED",
                "blockers": h3_blockers,
                "missing_bytes": h3_missing_bytes,
            },
            "continuity": dict(mie),
            "mv": dict(mie),
        },
        "reused_weights": {
            "relayvsr": relay_weights,
            "h3": h3_weights,
        },
        "missing_weights": {
            "relayvsr": relay_missing,
            "h3": h3_missing,
        },
        "blockers": binary_blockers,
    }


H3_RUNTIME_ROLES: tuple[str, ...] = tuple(str(spec["role"]) for spec in H3_TELA_WEIGHT_SPECS)
"""The H3 weight roles a Tela plan freezes, in catalog order."""

TELA_H3_EFFECTIVE_RECIPE: dict[str, Any] = {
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
}


def frozen_h3_runtime(readiness: dict[str, Any] | None, *, mie: bool = False) -> dict[str, Any]:
    """The one frozen description of the H3 runtime a Tela plan must execute on.

    Program, version, the weights it really loads and the effective recipe are
    recorded once here.  A plan keeps this dict for its whole life, so a rebind
    only reaches plans created after it.
    """
    binary = (readiness or {}).get("binary") or {}
    weights = ((readiness or {}).get("reused_weights") or {}).get("h3") or {}
    runtime = {
        "protocol": "tela-http-v1",
        "purpose": "tela_h3",
        "tela_version": binary.get("version") or "unknown",
        "binary_sha256": binary.get("binary_sha256") or "",
        "abi_version": binary.get("abi_version"),
        "text_quant": binary.get("text_quant"),
        "weights": {
            role: {
                "filename": info.get("filename"),
                "expected_sha256": info.get("expected_sha256"),
                "verified": bool(info.get("verified")),
            }
            for role, info in sorted(weights.items())
        },
        "recipe": dict(TELA_H3_EFFECTIVE_RECIPE),
    }
    if mie:
        from shine.tela.mie_graph import MIE_TELA_PROTOCOL
        from shine.tela.mie_runtime import MIE_RECIPE

        capability = ((readiness or {}).get("capabilities") or {}).get("continuity") or {}
        runtime.update(
            protocol=MIE_TELA_PROTOCOL,
            plugin_commit=capability.get("plugin_commit"),
            archive_sha256=capability.get("archive_sha256"),
            library_sha256=capability.get("library_sha256"),
            recipe=dict(MIE_RECIPE),
        )
    return runtime


def preferred_frozen_h3_runtime(readiness: dict[str, Any] | None) -> dict[str, Any]:
    """New Tela plans share one native graph transport when available.

    Existing HTTP snapshots do not pass here: their exact original protocol is
    retained. An unprepared machine still has its existing independent option.
    """
    caps = (readiness or {}).get("capabilities") or {}
    return frozen_h3_runtime(readiness, mie=bool((caps.get("continuity") or {}).get("available")))


def h3_runtime_identity(runtime: dict[str, Any] | None) -> dict[str, Any]:
    """Project a frozen plan runtime or a live serve spec onto comparable facts.

    The plan freezes ``weights[role] = {filename, expected_sha256}``; the live
    ``model_identity`` of ``tela serve`` states the same facts flat.  Both are
    read here, so one comparison decides whether an instance is the frozen runtime.
    """
    data = dict(runtime or {})
    weights: dict[str, dict[str, str]] = {}
    nested = data.get("weights")
    if isinstance(nested, dict):
        for role, info in nested.items():
            if isinstance(info, dict):
                weights[str(role)] = {
                    "filename": str(info.get("filename") or ""),
                    "sha256": str(info.get("expected_sha256") or ""),
                }
    else:
        for role in H3_RUNTIME_ROLES:
            if role in data or f"{role}_sha256" in data:
                weights[role] = {
                    "filename": str(data.get(role) or ""),
                    "sha256": str(data.get(f"{role}_sha256") or ""),
                }
    quant = data.get("quant") if isinstance(data.get("quant"), dict) else {}
    return {
        "purpose": str(data.get("purpose") or ""),
        "tela_version": str(data.get("tela_version") or ""),
        "binary_sha256": str(data.get("binary_sha256") or ""),
        "text_quant": str(data.get("text_quant") or (quant or {}).get("text") or ""),
        "weights": weights,
    }


def h3_runtime_drift(frozen: dict[str, Any] | None, live: dict[str, Any] | None) -> list[str]:
    """Names of the runtime facts that differ; empty proves the same runtime.

    A fact that only one side states is a difference too: the frozen runtime
    cannot be proven by an instance that does not state it.
    """
    planned = h3_runtime_identity(frozen)
    running = h3_runtime_identity(live)
    drift = [
        key
        for key in ("purpose", "tela_version", "binary_sha256", "text_quant")
        if planned[key] != running[key]
    ]
    from shine.tela.mie_graph import MIE_TELA_PROTOCOL

    if any((data or {}).get("protocol") == MIE_TELA_PROTOCOL for data in (frozen, live)):
        for key in ("protocol", "plugin_commit", "archive_sha256", "library_sha256", "recipe"):
            if (frozen or {}).get(key) != (live or {}).get(key):
                drift.append(key)
    for role in sorted(set(planned["weights"]) | set(running["weights"])):
        if planned["weights"].get(role) != running["weights"].get(role):
            drift.append(f"weights.{role}")
    return drift


def tela_post_recipe_identity(
    readiness: dict[str, Any], *, fps: float, detail: float = 1.0, interval: int = 15, seed: int = 0
) -> dict[str, Any]:
    """Deterministic frozen recipe identity for Tela RelayVSR X2 post-enhancement (post-enhance-v2)."""
    binary = readiness.get("binary") or {}
    relay_w = (readiness.get("reused_weights") or {}).get("relayvsr") or {}
    return {
        "compiler": "shine.tela.relayvsr.v1",
        "backend": "tela",
        "engine": "relayvsr",
        "variant": "x2",
        "tela_version": binary.get("version") or "unknown",
        "tela_binary_sha256": binary.get("binary_sha256") or "",
        "model": relayvsr.RELAYVSR_X2_MODEL,
        "model_sha256": (relay_w.get("relayvsr_model") or {}).get("expected_sha256") or "",
        "vae": relayvsr.RELAYVSR_X2_FLASH_VAE,
        "vae_sha256": (relay_w.get("relayvsr_vae") or {}).get("expected_sha256") or "",
        "upscaler_spec": (
            f"relayvsr:x2:detail={int(detail) if float(detail).is_integer() else detail}"
            f":interval={interval}:seed={seed}"
        ),
        "detail": float(detail),
        "interval": int(interval),
        "seed": int(seed),
        "fps": fps,
        "weight_pins": deployment.RELAYVSR_COMPONENTS,
    }

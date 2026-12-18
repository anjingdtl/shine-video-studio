"""Pinned, optional Mie-Tela package within the existing machine Tela binding.

Only explicit setup fetches it. Status and running plans never install or update.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import tempfile
import urllib.request
import zipfile
from functools import lru_cache
from pathlib import Path, PurePosixPath

from shine.tela.mie_graph import MIE_TELA_PROTOCOL

MIE_COMMIT = "1785c3e0811a072240afa398c9c7b55adaf55144"
MIE_VERSION = "0.22.0"
MIE_ZIP_SHA256 = "e6cc2d59069e4d79a377747abd1a3951c6f5b307c01bbfb4e9f1a4054fd63b1e"
MIE_URL = f"https://codeload.github.com/MieMieeeee/ComfyUI-Mie-Tela/zip/{MIE_COMMIT}"
MIE_ZIP_MAX = 8 * 1024 * 1024
MIE_TELA_BUILD = "0.5.23"
MIE_TELA_CU134_EXE = "de655646f8d664f0b0ccfdbffcadc7fa3e480c412a0893065a11b4cd2dc87702"
MIE_TELA_CU134_DLL = "6a1861f2f01ef0b13649e1af1b8644ad59ba30ea89ae38b656679903bcb12643"
MIE_NODE_DIR = "Shine-Mie-Tela"
MIE_RECIPE = {
    "sampler": "euler", "steps": 20, "scheduler": "default",
    "shift": "12/3", "lora": "none", "second_pass": False,
}


def _package_root(data_dir: Path) -> Path:
    return Path(data_dir) / "tela-runtime" / "packages" / f"mie-{MIE_COMMIT}"


def _bytes_sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _plain(path: Path) -> os.stat_result:
    info = path.lstat()
    if path.is_symlink() or (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Mie-Tela package/runtime cannot contain a symbolic link or junction")
    return info


@lru_cache(maxsize=256)
def _file_sha(path: Path, mtime: int, ctime: int, size: int, inode: int) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def verified_file_sha(path: Path) -> str:
    st = _plain(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("Mie-Tela runtime component is not a regular file")
    return _file_sha(path, st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)


def _read_package(raw: bytes) -> dict[PurePosixPath, bytes]:
    if _bytes_sha(raw) != MIE_ZIP_SHA256:
        raise ValueError("TELA_MIE_PACKAGE_HASH_MISMATCH: Mie-Tela 安装包完整性校验失败。")
    contents: dict[PurePosixPath, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        if len(entries) > 500 or sum(entry.file_size for entry in entries) > 30 * 1024 * 1024:
            raise ValueError("Mie-Tela package exceeds its declared bounds")
        prefix = f"ComfyUI-Mie-Tela-{MIE_COMMIT}"
        known: set[str] = set()
        for entry in entries:
            if entry.is_dir():
                continue
            parts = PurePosixPath(entry.filename).parts
            if (
                len(parts) < 2 or parts[0] != prefix or "\\" in entry.filename
                or any(part in (".", "..") or ":" in part for part in parts)
                or stat.S_ISLNK(entry.external_attr >> 16)
                or "/".join(parts[1:]).casefold() in known
            ):
                raise ValueError("Mie-Tela package contains an unsafe member")
            known.add("/".join(parts[1:]).casefold())
            contents[PurePosixPath(*parts[1:])] = archive.read(entry)
    if PurePosixPath("__init__.py") not in contents:
        raise ValueError("Mie-Tela package entrypoint is missing")
    return contents


@lru_cache(maxsize=8)
def _manifest(path: Path, sha: str) -> dict[PurePosixPath, str]:
    return {rel: _bytes_sha(data) for rel, data in _read_package(path.read_bytes()).items()}


def installed_mie_package(data_dir: Path) -> tuple[Path, list[Path]]:
    root = _package_root(data_dir)
    for path in (root.parent.parent, root.parent, root):
        _plain(path)
    archive_path = root / "upstream.zip"
    archive_sha = verified_file_sha(archive_path)
    if archive_sha != MIE_ZIP_SHA256:
        raise ValueError("Mie-Tela package does not match the pinned commit")
    nodes = root / "custom_nodes" / MIE_NODE_DIR
    _plain(nodes.parent)
    _plain(nodes)
    manifest = _manifest(archive_path, archive_sha)
    files = [archive_path]
    actual = set()
    for parent, dirs, names in os.walk(nodes, followlinks=False):
        for name in dirs:
            _plain(Path(parent) / name)
        for name in names:
            path = Path(parent) / name
            rel = PurePosixPath(*path.relative_to(nodes).parts)
            if verified_file_sha(path) != manifest.get(rel):
                raise ValueError("Mie-Tela installed files differ from the pinned archive")
            actual.add(rel)
            files.append(path)
    if actual != manifest.keys():
        raise ValueError("Mie-Tela installed package is incomplete")
    return nodes, files


def install_mie_package(data_dir: Path, *, offline_archive: Path | None = None) -> Path:
    """Explicit setup: cap bytes, check digest, then publish atomically."""
    root = _package_root(data_dir)
    if root.exists():
        return installed_mie_package(data_dir)[0]
    if offline_archive is None:
        request = urllib.request.Request(MIE_URL, headers={"User-Agent": "Shine Video Studio"})
        with urllib.request.urlopen(request, timeout=35) as response:  # noqa: S310 - fixed HTTPS; pinned SHA
            raw = response.read(MIE_ZIP_MAX + 1)
    else:
        with offline_archive.open("rb") as file:
            raw = file.read(MIE_ZIP_MAX + 1)
    if len(raw) > MIE_ZIP_MAX:
        raise ValueError("Mie-Tela archive download exceeds its declared size limit")
    contents = _read_package(raw)
    root.parent.mkdir(parents=True, exist_ok=True)
    _plain(root.parent.parent)
    _plain(root.parent)
    with tempfile.TemporaryDirectory(prefix="mie-install-", dir=root.parent) as temp:
        staged = Path(temp) / "staged"
        nodes = staged / "custom_nodes" / MIE_NODE_DIR
        nodes.mkdir(parents=True)
        (staged / "upstream.zip").write_bytes(raw)
        for rel, data in contents.items():
            path = nodes.joinpath(*rel.parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if not root.exists():
            try:
                os.rename(staged, root)
            except OSError:
                if not root.exists():
                    raise
    return installed_mie_package(data_dir)[0]


def _tela_shared_library(executable: Path) -> Path | None:
    """Locate the native Tela shared library alongside ``executable`` (Win32 DLL or Linux .so)."""
    if not executable.name:
        return None
    if os.name == "nt":
        return executable.with_name("tela.dll")
    root = executable.parent.parent if executable.parent.name.lower() == "bin" else executable.parent
    for folder in (root / "lib", executable.parent):
        for name in ("libtela.so", "libh3.so"):
            candidate = folder / name
            if candidate.is_file():
                return candidate
    return None


def mie_capability(data_dir: Path, binding: dict) -> dict:
    """Read-only projection; no launch/download on a GET."""
    if not binding:
        code, detail = "TELA_NOT_BOUND", "请先在基础配置绑定本机 Tela。"
    else:
        executable = Path(str(binding.get("executable_path") or ""))
        library = _tela_shared_library(executable)
        if os.name == "nt":
            if (
                binding.get("version") != MIE_TELA_BUILD
                or binding.get("abi_version") != 5
                or binding.get("binary_sha256") != MIE_TELA_CU134_EXE
                or library is None
            ):
                code = "TELA_MIE_RUNTIME_UNSUPPORTED"
                detail = "原生接续使用已验证的 Tela 0.5.23 Windows CUDA 13.4（ABI 5）。"
            else:
                try:
                    if verified_file_sha(executable) != MIE_TELA_CU134_EXE:
                        raise ValueError("Tela executable drift")
                    if verified_file_sha(library) != MIE_TELA_CU134_DLL:
                        raise ValueError("Tela DLL drift")
                except (OSError, ValueError):
                    code, detail = "TELA_MIE_BINARY_MISMATCH", "Tela 程序和同目录 tela.dll 须与已验证发行包一致。"
                else:
                    try:
                        installed_mie_package(data_dir)
                    except (OSError, ValueError, zipfile.BadZipFile):
                        code = "TELA_MIE_PACKAGE_REQUIRED"
                        detail = "在基础配置点击「整备 Tela 接续」，安装校验过的 Mie-Tela。"
                    else:
                        return {
                            "available": True, "status": "READY", "blockers": [],
                            "protocol": MIE_TELA_PROTOCOL, "plugin_version": MIE_VERSION,
                            "plugin_commit": MIE_COMMIT, "archive_sha256": MIE_ZIP_SHA256,
                            "library_sha256": MIE_TELA_CU134_DLL,
                        }
        else:
            if (
                binding.get("version") != MIE_TELA_BUILD
                or binding.get("abi_version") != 5
                or not binding.get("binary_sha256")
                or library is None
            ):
                code = "TELA_MIE_RUNTIME_UNSUPPORTED"
                detail = "原生接续使用已验证的 Tela 0.5.23（ABI 5）及同安装目录 libtela.so。"
            else:
                try:
                    if verified_file_sha(executable) != binding.get("binary_sha256"):
                        raise ValueError("Tela executable drift")
                    lib_sha = verified_file_sha(library)
                except (OSError, ValueError):
                    code, detail = "TELA_MIE_BINARY_MISMATCH", "Tela 程序或 libtela.so 校验失败，请重新核验绑定。"
                else:
                    try:
                        installed_mie_package(data_dir)
                    except (OSError, ValueError, zipfile.BadZipFile):
                        code = "TELA_MIE_PACKAGE_REQUIRED"
                        detail = "请安装校验过的 Mie-Tela 社区适配器包。"
                    else:
                        return {
                            "available": True, "status": "READY", "blockers": [],
                            "protocol": MIE_TELA_PROTOCOL, "plugin_version": MIE_VERSION,
                            "plugin_commit": MIE_COMMIT, "archive_sha256": MIE_ZIP_SHA256,
                            "library_sha256": lib_sha,
                        }
    return {"available": False, "status": "BLOCKED", "blockers": [{"code": code, "detail": detail}]}


def resolve_mie_weights(readiness: dict) -> dict[str, Path]:
    """Locate the four exact catalog files; the owned launch verifies their pinned bytes."""
    from shine.tela.mie_graph import MODEL_ROLES

    weights = (readiness.get("reused_weights") or {}).get("h3") or {}
    paths = {}
    for role in MODEL_ROLES:
        info = weights.get(role) or {}
        if not info.get("path") or not info.get("expected_sha256"):
            raise ValueError(f"Mie-Tela weight not present: {role}")
        path = Path(str(info["path"])).resolve(strict=True)
        if path.name != info.get("filename") or not info.get("size_matches") or not stat.S_ISREG(_plain(path).st_mode):
            raise ValueError(f"Mie-Tela weight does not match the declared file: {role}")
        paths[role] = path
    return paths


def native_mie_launch_spec(db, settings, readiness, *, work_dir: Path, port: int, paths: dict, token: str) -> dict:
    """Use the existing safe Comfy launch spec, with one verified plugin and DLL."""
    from shine.foundation.environment import resolve_shared_comfy_launch
    from shine.tela.binding import frozen_h3_runtime
    from shine.tela.mie_graph import MODEL_ROLES

    host = resolve_shared_comfy_launch(db, settings, work_dir, port=port)
    if set(paths) != set(MODEL_ROLES):
        raise ValueError("Mie-Tela host requires the four verified H3 components")
    nodes, files = installed_mie_package(Path(settings.data_dir))
    executable = Path(readiness["binary"]["executable_path"]).resolve(strict=True)
    library = _tela_shared_library(executable)
    if library is None:
        raise ValueError("Mie-Tela native shared library is missing")
    live = frozen_h3_runtime(readiness, mie=True)
    if verified_file_sha(executable) != live["binary_sha256"] or verified_file_sha(library) != live["library_sha256"]:
        raise ValueError("Mie-Tela frozen program or DLL changed before launch")
    model_digests = {str(path): live["weights"][role]["expected_sha256"] for role, path in paths.items()}
    # A pre-existing community plugin is not an acceptable substitute for this
    # pinned source. The single whitelist allows only its exact managed folder.
    if (Path(host["root"]) / "custom_nodes" / MIE_NODE_DIR).exists():
        raise ValueError("Mie-Tela isolated managed node name collides with the external ComfyUI installation")
    overrides = work_dir / "mie-model-paths.json"
    overrides.write_text(json.dumps({"shine_mie": {
        "is_default": True,
        "custom_nodes": str(nodes.parent),
        "diffusion_models": str(paths["dit"].parent),
        "text_encoders": str(paths["text_encoder"].parent),
        "vae": "\n".join(dict.fromkeys((str(paths["video_vae"].parent), str(paths["audio_vae"].parent)))),
    }}, ensure_ascii=False), encoding="utf-8")
    argv = list(host["argv"])
    if "--whitelist-custom-nodes" in argv:
        i = argv.index("--whitelist-custom-nodes") + 1
        argv.insert(i, MIE_NODE_DIR)
    else:
        argv.extend(["--disable-all-custom-nodes", "--whitelist-custom-nodes", MIE_NODE_DIR])
    argv[1:1] = ["-B"]
    if "--offline" not in argv:
        argv.append("--offline")
    argv.extend(["--extra-model-paths-config", str(overrides)])

    inputs = {
        "runtime": live, "host_recipe_sha256": host["recipe_sha256"],
        "adapter_sha256": host["adapter_sha256"], "protocol": MIE_TELA_PROTOCOL,
    }
    env = {
        **host["env_base"], "TELA_EXECUTABLE": str(executable),
        "TELA_HOME": str(work_dir), "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        "PIP_NO_INDEX": "1", "UV_NO_INDEX": "1",
        "SHINE_COMFY_HANDOFF_TOKEN": token, "SHINE_COMFY_START_DRAINED": "1",
        "SHINE_COMFY_BOOTSTRAP_ROOT": host["root"],
        "SHINE_COMFY_ADAPTER_FILE": str(Path(host["adapter_dir"]) / "__init__.py"),
        "SHINE_COMFY_EXPECTED_ADAPTER_SHA256": host["adapter_sha256"],
        "SHINE_COMFY_LOG_FILE": host["log_file"],
    }
    for key in tuple(env):
        if key.upper() in {"TELA_CUDA_DYLIB", "TELA_REMOTE_URL", "TELA_RUNTIME_BIN", "TELA_RUNTIME_TAG"}:
            env.pop(key)
    return {
        **host, "argv": argv, "env_base": env, "model_identity": live,
        "config_sha256": _bytes_sha(json.dumps(inputs, sort_keys=True).encode("utf-8")),
        "expected_digests": model_digests,
        "pinned_files": list(dict.fromkeys([*host["pinned_files"], str(overrides), str(executable), str(library),
                                           *map(str, files), *map(str, paths.values())])),
    }

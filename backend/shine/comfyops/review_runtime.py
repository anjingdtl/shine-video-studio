"""Provision the optional review overlay from already verified, pinned wheels."""

from __future__ import annotations

import hashlib
import shutil
import stat
import subprocess
import tempfile
import zipfile
from functools import lru_cache
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

# The local ASR executor needs these support packages as well as the five
# top-level packages in the deployment catalog's review_runtime_wheels list.
WHEEL_NAMES = (
    "accelerate",
    "dynet38",
    "interegular",
    "lm_format_enforcer",
    "nagisa",
    "qwen_asr",
    "qwen_omni_utils",
    "soynlp",
    "tokenizers",
    "transformers",
)

# Pinned Windows x64 CPython 3.13 ABI equivalents for the two native wheels
# in WHEEL_NAMES whose catalog entries target CPython 3.12.
CP313_WHEEL_OVERRIDES: dict[str, dict[str, object]] = {
    "nagisa": {
        "dependency": "nagisa",
        "version": "0.2.11",
        "relative_path": "nagisa-0.2.11-cp313-cp313-win_amd64.whl",
        "size": 21352513,
        "sha256": "4ae21df165b31145353c011d78b20658fa8d0e5571ac77da5fbc005c58e0318f",
        "url": (
            "https://files.pythonhosted.org/packages/5a/55/"
            "6c328708ae081fffb8df200ba1f0e38d501a0ff2b66eadf0049018fb3471/"
            "nagisa-0.2.11-cp313-cp313-win_amd64.whl"
        ),
    },
    "dynet38": {
        "dependency": "dynet38",
        "version": "2.2",
        "relative_path": "dynet38-2.2-cp313-cp313-win_amd64.whl",
        "size": 1299290,
        "sha256": "96109717ee604eb18df6951c3a89b889b1a70c2938f8dddcdc16d54b5800c239",
        "url": (
            "https://files.pythonhosted.org/packages/5d/12/"
            "de2bf28637257739ce802b9221316777e207cb0355dbf91a0377d374decd/"
            "dynet38-2.2-cp313-cp313-win_amd64.whl"
        ),
    },
}


@lru_cache(maxsize=16)
def _probe_abi_tag(executable: str, mtime_ns: int, size: int) -> str | None:
    del mtime_ns, size
    try:
        completed = subprocess.run(
            [executable, "-c", "import sys; print(f'cp{sys.version_info.major}{sys.version_info.minor}')"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    tag = completed.stdout.strip()
    return tag if tag.startswith("cp") and tag[2:].isdigit() else None


def python_abi_tag(python_executable: str | Path | None) -> str | None:
    """Return the CPython ABI tag (e.g. ``cp313``) for an interpreter, or None."""
    if not python_executable:
        return None
    path = Path(python_executable)
    try:
        info = path.stat()
    except OSError:
        return None
    return _probe_abi_tag(str(path.resolve()), info.st_mtime_ns, info.st_size)


def review_wheel_specs(catalog: dict, *, python_abi: str | None = None) -> list[dict] | None:
    """Resolve the pinned review-runtime wheel specs for ``python_abi``."""
    component = next(
        (c for c in catalog.get("components", []) if c.get("component_id") == "comfy-runtime-wheels"), None
    )
    if not component:
        return None
    specs = component.get("files", [])
    resolved: list[dict] = []
    for name in WHEEL_NAMES:
        if python_abi == "cp313" and name in CP313_WHEEL_OVERRIDES:
            resolved.append(dict(CP313_WHEEL_OVERRIDES[name]))
            continue
        found = [entry for entry in specs if Path(entry.get("relative_path", "")).name.startswith(name + "-")]
        if len(found) != 1:
            return None
        resolved.append(dict(found[0]))
    return resolved


def ensure_review_runtime_wheels(
    settings,
    catalog: dict,
    *,
    python_executable: str | Path | None = None,
    downloader=None,
) -> list[dict]:
    """Download and hash-verify missing review-runtime wheels into isolated-packages."""
    from shine.comfyops.installer import (
        TRUSTED_DOWNLOAD_HOSTS,
        ControlledDownloader,
        HTTPTransport,
        PackageFile,
    )

    abi = python_abi_tag(python_executable)
    specs = review_wheel_specs(catalog, python_abi=abi)
    if not specs:
        raise HTTPException(409, "REVIEW_RUNTIME_WHEELS_MISSING")
    dest_root = settings.comfyops_dir / "isolated-packages" / "comfy-runtime-wheels"
    dest_root.mkdir(parents=True, exist_ok=True)
    cache_dir = settings.comfyops_dir / "isolated-packages" / ".cache"
    dl = downloader or ControlledDownloader(TRUSTED_DOWNLOAD_HOSTS, HTTPTransport())
    receipts: list[dict] = []
    for entry in specs:
        relative = PurePosixPath(entry["relative_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise HTTPException(409, "REVIEW_WHEEL_PATH_INVALID")
        target = dest_root / Path(*relative.parts)
        if target.is_file() and target.stat().st_size == entry["size"]:
            with target.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == entry["sha256"]:
                    receipts.append({
                        "relative_path": entry["relative_path"],
                        "status": "VERIFIED_EXISTING",
                        "size": entry["size"],
                    })
                    continue
        if not entry.get("url"):
            raise HTTPException(409, "REVIEW_WHEEL_URL_MISSING")
        pkg_file = PackageFile(
            url=entry["url"],
            relative_path=entry["relative_path"],
            sha256=entry["sha256"],
            size=int(entry["size"]),
        )
        cached = dl.download(pkg_file, cache_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cached, target)
        receipts.append({"relative_path": entry["relative_path"], "status": "DOWNLOADED", "size": entry["size"]})
    return receipts


def prepare_review_runtime(
    settings,
    catalog: dict,
    *,
    python_executable: str | Path | None = None,
) -> str:
    """Extract pinned wheels into a new overlay; never replace existing files.

    This operation does not access the network and runs outside a SQLite writer
    transaction. Missing optional wheels leave the renderer usable as before.
    """
    root = settings.comfyops_dir
    target = root / "setup" / "review-runtime"
    if target.exists() and any(target.iterdir()):
        return "EXISTING_UNCHANGED"
    specs = review_wheel_specs(catalog, python_abi=python_abi_tag(python_executable))
    if not specs:
        return "WHEELS_MISSING"
    wheel_paths = []
    for entry in specs:
        relative = PurePosixPath(entry["relative_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise HTTPException(409, "REVIEW_WHEEL_PATH_INVALID")
        path = root / "isolated-packages" / "comfy-runtime-wheels" / Path(*relative.parts)
        if not path.is_file() or path.stat().st_size != entry.get("size"):
            return "WHEELS_MISSING"
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry.get("sha256"):
                raise HTTPException(409, "REVIEW_WHEEL_HASH_MISMATCH")
        wheel_paths.append(path)

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="review-runtime-", dir=target.parent) as temporary:
        stage = Path(temporary) / "overlay"
        stage.mkdir()
        total = 0
        seen: set[str] = set()
        for wheel in wheel_paths:
            with zipfile.ZipFile(wheel) as archive:
                for member in archive.infolist():
                    path = PurePosixPath(member.filename)
                    if (
                        path.is_absolute()
                        or not path.parts
                        or ".." in path.parts
                        or "\\" in member.filename
                        or ":" in member.filename
                        or stat.S_ISLNK(member.external_attr >> 16)
                        or any(part.endswith(".data") for part in path.parts)
                    ):
                        raise HTTPException(409, "REVIEW_WHEEL_CONTENT_INVALID")
                    if member.is_dir():
                        continue
                    key = member.filename.casefold()
                    total += member.file_size
                    if key in seen or total > 2 * 1024**3:
                        raise HTTPException(409, "REVIEW_WHEEL_CONTENT_INVALID")
                    seen.add(key)
                    destination = stage.joinpath(*path.parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, destination.open("xb") as output:
                        shutil.copyfileobj(source, output, length=1024 * 1024)
        if target.exists():
            try:
                target.rmdir()  # only an empty directory created by setup
            except OSError as exc:
                raise HTTPException(409, "REVIEW_RUNTIME_CHANGED_DURING_PREPARATION") from exc
        try:
            stage.rename(target)
        except OSError as exc:
            raise HTTPException(409, "REVIEW_RUNTIME_CHANGED_DURING_PREPARATION") from exc
    return "PREPARED_FROM_VERIFIED_WHEELS"


def mv_audio_wheel_specs(catalog: dict) -> list[dict] | None:
    """Resolve the pinned pure-Python wheels for the optional MV audio analysis overlay."""
    component = next(
        (c for c in catalog.get("components", []) if c.get("component_id") == "mv-audio-wheels"), None
    )
    if not component:
        return None
    files = component.get("files") or []
    return [dict(entry) for entry in files] if files else None


def prepare_mv_audio_runtime(settings, catalog: dict) -> str:
    """Extract verified pure-Python MV audio wheels into a dedicated overlay directory."""
    root = settings.comfyops_dir
    target = root / "setup" / "mv-audio-runtime"
    if target.exists() and any(target.iterdir()):
        return "EXISTING_UNCHANGED"
    specs = mv_audio_wheel_specs(catalog)
    if not specs:
        return "WHEELS_MISSING"
    wheel_paths = []
    for entry in specs:
        relative = PurePosixPath(entry["relative_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise HTTPException(409, "MV_AUDIO_WHEEL_PATH_INVALID")
        path = root / "isolated-packages" / "mv-audio-wheels" / Path(*relative.parts)
        if not path.is_file() or path.stat().st_size != entry.get("size"):
            return "WHEELS_MISSING"
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry.get("sha256"):
                raise HTTPException(409, "MV_AUDIO_WHEEL_HASH_MISMATCH")
        wheel_paths.append(path)

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mv-audio-runtime-", dir=target.parent) as temporary:
        stage = Path(temporary) / "overlay"
        stage.mkdir()
        total = 0
        seen: set[str] = set()
        for wheel in wheel_paths:
            with zipfile.ZipFile(wheel) as archive:
                for member in archive.infolist():
                    path = PurePosixPath(member.filename)
                    if (
                        path.is_absolute()
                        or not path.parts
                        or ".." in path.parts
                        or "\\" in member.filename
                        or ":" in member.filename
                        or stat.S_ISLNK(member.external_attr >> 16)
                        or any(part.endswith(".data") for part in path.parts)
                    ):
                        raise HTTPException(409, "MV_AUDIO_WHEEL_CONTENT_INVALID")
                    if member.is_dir():
                        continue
                    key = member.filename.casefold()
                    total += member.file_size
                    if key in seen or total > 512 * 1024**2:
                        raise HTTPException(409, "MV_AUDIO_WHEEL_CONTENT_INVALID")
                    seen.add(key)
                    destination = stage.joinpath(*path.parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, destination.open("xb") as output:
                        shutil.copyfileobj(source, output, length=1024 * 1024)
        if target.exists():
            try:
                target.rmdir()
            except OSError as exc:
                raise HTTPException(409, "MV_AUDIO_RUNTIME_CHANGED_DURING_PREPARATION") from exc
        try:
            stage.rename(target)
        except OSError as exc:
            raise HTTPException(409, "MV_AUDIO_RUNTIME_CHANGED_DURING_PREPARATION") from exc
    return "PREPARED_FROM_VERIFIED_WHEELS"

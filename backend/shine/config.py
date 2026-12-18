from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from shine.security import is_loopback_url


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    database_url: str
    max_upload_bytes: int = 25 * 1024 * 1024
    worker_lease_seconds: int = 30
    worker_heartbeat_seconds: int = 10
    worker_offline_after_seconds: int = 30
    #: How long one render may stay in flight before the worker stops
    #: watching.  H3 native sampling / 12 GB RAM-offloaded 15s shots + decode
    #: can exceed 30 minutes; 3600s avoids premature timeouts while remaining
    #: overridable via SHINE_COMFY_RENDER_TIMEOUT_S.
    comfy_render_timeout_seconds: int = 3600
    comfyui_base_url: str = "http://127.0.0.1:8188"
    render_provider: str = "mock"
    allow_remote_comfyui: bool = False
    secret_store_dir: Path | None = None
    ffprobe_path: str = "ffprobe"
    ffmpeg_path: str = "ffmpeg"
    offline_simulation: bool = False
    #: 节点包目录门禁模式。enforce=真实安装缺节点包必须 409 拦下（生产默认）；
    #: diagnose=降级为可诊断提示，缺失必须被记录，不是静默通过。
    #: 它不从环境变量读取：只有进程内显式设置（离线测试夹具）才能降级，
    #: 机器级环境变量不得悄悄关掉生产门禁。
    node_pack_gate: str = "enforce"
    local_voice_url: str = ""
    local_image_url: str = ""
    comfy_probe_roots: tuple[str, ...] = ()
    comfy_probe_ports: tuple[int, ...] = ()
    operator_id: str = ""
    operator_token_sha256: str = ""
    api_token_sha256: str = ""
    allow_non_loopback_api: bool = False
    managed_recipe_path: str = ''
    managed_recipe_sha256: str = ''
    h3_low_vram_attention_token_threshold: int = 45000
    h3_oom_low_vram_retry_enabled: bool = True

    @property
    def comfyops_dir(self) -> Path:
        from shine.comfyops.storage import storage_root
        return storage_root(self.data_dir)

    @classmethod
    def from_env(cls) -> Settings:
        repo_root = Path(__file__).resolve().parents[2]
        load_dotenv(repo_root / ".env", override=False)
        configured_dir = Path(os.getenv("SHINE_DATA_DIR", repo_root / ".local-data"))
        if not configured_dir.is_absolute():
            configured_dir = repo_root / configured_dir
        data_dir = configured_dir.resolve()
        database_url = os.getenv("SHINE_DATABASE_URL") or f"sqlite:///{(data_dir / 'shine.db').as_posix()}"
        render_provider = os.getenv("SHINE_RENDER_PROVIDER", "mock").strip().lower()
        if render_provider not in {"mock", "comfyui"}:
            raise ValueError("SHINE_RENDER_PROVIDER must be 'mock' or 'comfyui'")
        allow_remote = os.getenv("SHINE_ALLOW_REMOTE_COMFYUI", "").strip().lower() in {"1", "true", "yes"}
        comfyui_base_url = os.getenv("SHINE_COMFYUI_URL", "http://127.0.0.1:8188").strip()
        if not allow_remote and not is_loopback_url(comfyui_base_url):
            raise ValueError(
                "SHINE_COMFYUI_URL must point at this machine. "
                "Set SHINE_ALLOW_REMOTE_COMFYUI=1 to allow a remote renderer explicitly."
            )
        low_vram_threshold = _env_int("SHINE_H3_LOW_VRAM_ATTN_TOKEN_THRESHOLD", 45000)
        if low_vram_threshold < 0:
            raise ValueError("SHINE_H3_LOW_VRAM_ATTN_TOKEN_THRESHOLD must be >= 0")
        oom_low_vram_retry = os.getenv("SHINE_H3_OOM_LOW_VRAM_RETRY", "1").strip().lower() not in {
            "0",
            "false",
            "no",
            "off",
        }
        api_token_sha256 = os.getenv("SHINE_API_TOKEN_SHA256", "").strip().lower()
        raw_api_token = os.getenv("SHINE_API_BEARER_TOKEN", "").strip()
        if not api_token_sha256 and raw_api_token:
            api_token_sha256 = hashlib.sha256(raw_api_token.encode("utf-8")).hexdigest()
        return cls(
            data_dir=data_dir,
            database_url=database_url,
            max_upload_bytes=_env_int("SHINE_MAX_UPLOAD_BYTES", 25 * 1024 * 1024),
            worker_lease_seconds=_env_int("SHINE_WORKER_LEASE_SECONDS", 30),
            worker_heartbeat_seconds=_env_int("SHINE_WORKER_HEARTBEAT_SECONDS", 10),
            worker_offline_after_seconds=_env_int("SHINE_WORKER_OFFLINE_SECONDS", 30),
            comfy_render_timeout_seconds=_env_int("SHINE_COMFY_RENDER_TIMEOUT_S", 3600),
            comfyui_base_url=comfyui_base_url,
            render_provider=render_provider,
            allow_remote_comfyui=allow_remote,
            secret_store_dir=data_dir / "secrets",
            ffprobe_path=os.getenv("SHINE_FFPROBE", "ffprobe"),
            ffmpeg_path=os.getenv("SHINE_FFMPEG", "ffmpeg"),
            comfy_probe_roots=tuple(json.loads(os.getenv("SHINE_COMFY_PROBE_ROOTS", "[]"))),
            comfy_probe_ports=tuple(json.loads(os.getenv("SHINE_COMFY_PROBE_PORTS", "[]"))),
            local_image_url=os.getenv("SHINE_LOCAL_IMAGE_URL", ""),
            local_voice_url=os.getenv("SHINE_LOCAL_VOICE_URL", ""),
            offline_simulation=os.getenv("SHINE_OFFLINE_SIMULATION", "") == "1",
            # node_pack_gate is deliberately NOT read from the environment: a
            # machine-wide variable could silently turn the production gate off.
            # Only an in-process caller (the offline test fixture) may lower it.
            operator_id=os.getenv("SHINE_OPERATOR_ID", ""),
            operator_token_sha256=os.getenv("SHINE_OPERATOR_TOKEN_SHA256", ""),
            api_token_sha256=api_token_sha256,
            # The ordinary project API has no per-request authentication yet, so
            # it must only answer loopback clients. A deliberate LAN exposure
            # needs this explicit opt-in and a real authentication story.
            allow_non_loopback_api=os.getenv("SHINE_ALLOW_NON_LOOPBACK_API", "").strip().lower()
            in {"1", "true", "yes"},
            h3_low_vram_attention_token_threshold=low_vram_threshold,
            h3_oom_low_vram_retry_enabled=oom_low_vram_retry,
        )

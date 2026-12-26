"""Unit tests for Linux/Colab runtime upgrades and Bearer API token authentication."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shine.comfy.workflow import normalize_graph_model_paths
from shine.comfyops import handoff_memory, host_env, renderer_supervisor
from shine.config import Settings
from shine.db import Base, make_engine, make_session_factory
from shine.llm.secrets import SecretStore
from shine.main import create_app

pytestmark = pytest.mark.unit


def _build_app(tmp_path: Path, **settings_kwargs):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    database_url = f"sqlite:///{(data_dir / 'shine.sqlite3').as_posix()}"
    engine = make_engine(database_url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    settings = Settings(
        data_dir=data_dir,
        database_url=database_url,
        secret_store_dir=data_dir / "secrets",
        **settings_kwargs,
    )
    app = create_app(settings=settings, database_url=database_url, asset_root=data_dir)
    app.state.engine.dispose()
    app.state.engine = engine
    app.state.session_factory = factory
    return app


def test_api_bearer_token_protects_loopback_tunnel_requests(tmp_path: Path) -> None:
    token = "colab-secret-token-0123456789abcdef"
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    app = _build_app(tmp_path, api_token_sha256=digest)

    with TestClient(app, client=("127.0.0.1", 51234)) as client:
        # Health stays reachable for tunnel/readiness probes.
        assert client.get("/health").status_code == 200
        # Ordinary API calls without or with wrong Bearer token are rejected even on loopback.
        assert client.get("/api/v1/projects").status_code == 401
        assert client.get("/api/v1/projects", headers={"Authorization": "Bearer wrong"}).status_code == 401
        # Valid Bearer token succeeds.
        ok = client.get("/api/v1/projects", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200


def test_settings_from_env_hashes_raw_bearer_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = "my-raw-colab-token-987654321"
    monkeypatch.setenv("SHINE_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("SHINE_API_BEARER_TOKEN", raw)
    monkeypatch.delenv("SHINE_API_TOKEN_SHA256", raising=False)
    settings = Settings.from_env()
    assert settings.api_token_sha256 == hashlib.sha256(raw.encode("utf-8")).hexdigest()


def test_normalize_graph_model_paths_posix_vs_windows() -> None:
    sample = {
        "10": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "Minimax-H3\\minimax_h3_ref2va_pruned_int8_convrot.safetensors"},
        },
        "11": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": "MiniMax-H3(1)\\minimax_h3_video_vae_fp16.safetensors"},
        },
        "20": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": "A character holds a note with path C:\\notes\\a.txt"},
        },
    }
    win = normalize_graph_model_paths(sample, posix=False)
    assert win["10"]["inputs"]["unet_name"] == "Minimax-H3\\minimax_h3_ref2va_pruned_int8_convrot.safetensors"

    posix = normalize_graph_model_paths(sample, posix=True)
    assert posix["10"]["inputs"]["unet_name"] == "Minimax-H3/minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    assert posix["11"]["inputs"]["vae_name"] == "MiniMax-H3(1)/minimax_h3_video_vae_fp16.safetensors"
    # Non-model prompt strings must not be modified.
    assert posix["20"]["inputs"]["text"] == sample["20"]["inputs"]["text"]


def test_secret_store_file_0600_mode_works_without_dpapi(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("shine.llm.secrets.platform.system", lambda: "Linux")
    store = SecretStore(tmp_path / "secrets")
    assert store.mode == "file-0600"
    pid = "12345678-1234-5678-1234-567812345678"
    ref = store.store(pid, "sk-test-linux-secret")
    assert ref.startswith("file:")
    assert store.load(ref) == "sk-test-linux-secret"
    assert store.verify(ref, "sk-test-linux-secret") is True


def test_linux_meminfo_parsers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemTotal:       55574528 kB\n"
        "MemFree:        40000000 kB\n"
        "MemAvailable:   50331648 kB\n"
        "SwapTotal:       2097152 kB\n"
        "SwapFree:        2097152 kB\n",
        encoding="utf-8",
    )
    real_open = open

    def _fake_open(path, *args, **kwargs):
        if str(path) == "/proc/meminfo":
            return real_open(meminfo, *args, **kwargs)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _fake_open)
    assert handoff_memory._linux_available_ram() == 50331648 * 1024

    status = host_env._linux_memory_status(meminfo)
    assert status["status"] == "OK"
    assert status["ram_mb"] == 55574528 // 1024
    assert status["ram_available_mb"] == 50331648 // 1024
    assert status["commit_total_mb"] == (55574528 + 2097152) // 1024


def test_posix_port_listeners_rejects_missing_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        with pytest.raises(ValueError, match="COMFY_LISTENER_UNVERIFIED"):
            renderer_supervisor._posix_port_listeners(8188)


def test_tela_shared_library_resolution_windows_vs_linux(tmp_path: Path) -> None:
    from shine.tela import mie_runtime

    bin_dir = tmp_path / "tela" / "bin"
    lib_dir = tmp_path / "tela" / "lib"
    bin_dir.mkdir(parents=True)
    lib_dir.mkdir(parents=True)
    exe = bin_dir / ("tela.exe" if os.name == "nt" else "tela")
    exe.write_bytes(b"fake-bin")
    if os.name == "nt":
        assert mie_runtime._tela_shared_library(exe) == bin_dir / "tela.dll"
    else:
        so = lib_dir / "libtela.so"
        so.write_bytes(b"fake-so")
        assert mie_runtime._tela_shared_library(exe) == so


def test_confirmed_weight_caches_mtime_drifted_sha256_and_catches_tamper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import concurrent.futures
    import time

    from shine.comfyops import adoption
    from shine.media import integrity

    weight = tmp_path / "minimax_h3_test.safetensors"
    # >128 KiB so the midpoint byte sits strictly outside the 64 KiB head/tail witness.
    payload = b"shine-weight-payload" * 10_000
    weight.write_bytes(payload)
    orig_stat = weight.stat()
    expected_sha = hashlib.sha256(payload).hexdigest()
    sample = integrity.content_sample(weight, orig_stat.st_size)
    assert sample is not None

    # Simulate a fresh Colab VM re-downloading identical bytes with a newer mtime_ns.
    drifted_mtime = orig_stat.st_mtime_ns + 5_000_000_000
    os.utime(weight, ns=(orig_stat.st_atime_ns, drifted_mtime))
    item = {
        "source": str(weight.resolve()),
        "size": orig_stat.st_size,
        "sha256": expected_sha,
        "mtime_ns": orig_stat.st_mtime_ns,
        **sample,
    }

    adoption._WEIGHT_DIGEST_CACHE.clear()
    adoption._WEIGHT_DIGEST_LOCKS.clear()
    real_sha = integrity.file_sha256
    calls = 0

    def _counting_sha(path: Path) -> str:
        nonlocal calls
        calls += 1
        time.sleep(0.05)
        return real_sha(path)

    monkeypatch.setattr(integrity, "file_sha256", _counting_sha)

    # Concurrent callers must de-duplicate on the per-key lock and hash only once.
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: adoption._confirmed_weight_still_matches(item), range(4)))
    assert results == [True, True, True, True]
    assert calls == 1

    # Subsequent calls reuse the stat-keyed cache without re-hashing.
    assert adoption._confirmed_weight_still_matches(item) is True
    assert calls == 1

    # Same-size content rewrite with a new mtime_ns (same head/tail bytes) misses the
    # cache and is immediately rejected by SHA-256 verification.
    tampered = bytearray(payload)
    tampered[len(tampered) // 2] ^= 0xFF
    weight.write_bytes(bytes(tampered))
    os.utime(weight, ns=(orig_stat.st_atime_ns, drifted_mtime + 10_000_000))
    assert adoption._confirmed_weight_still_matches(item) is False
    assert calls == 2


def test_headless_detects_adopted_weight_mtime_drift(tmp_path: Path) -> None:
    import importlib.util

    from shine.comfyops.models import ComfyInstance
    from shine.comfyops.runtime_configuration import ACTIVE_KEY
    from shine.models import AppSetting

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "start_shine_headless.py"
    spec = importlib.util.spec_from_file_location("start_shine_headless_test", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_url = f"sqlite:///{(data_dir / 'shine.sqlite3').as_posix()}"
    engine = make_engine(db_url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)

    weight = tmp_path / "w.safetensors"
    weight.write_bytes(b"abc")
    st = weight.stat()

    with factory.begin() as db:
        db.add(ComfyInstance(
            id="inst-1",
            payload={
                "adoption": {
                    "verified_files": [{
                        "capability": "h3",
                        "source": str(weight.resolve()),
                        "mtime_ns": st.st_mtime_ns,
                        "size": st.st_size,
                    }]
                }
            },
            sha256="a" * 64,
            status="STOPPED",
        ))
        db.add(AppSetting(key=ACTIVE_KEY, value={"identity": {"instance_id": "inst-1"}}))

    with factory() as db:
        assert mod._adopted_weights_mtime_drifted(db) is False

    os.utime(weight, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    with factory() as db:
        assert mod._adopted_weights_mtime_drifted(db) is True
    engine.dispose()


def test_headless_wait_health_exits_fast_when_api_dies(tmp_path: Path) -> None:
    import importlib.util
    import subprocess
    import sys

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "start_shine_headless.py"
    spec = importlib.util.spec_from_file_location("start_shine_headless_test2", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    log_file = tmp_path / "api.log"
    log_file.write_text("boom: simulated api crash\n", encoding="utf-8")
    dead_proc = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])
    dead_proc.wait(timeout=5)
    with pytest.raises(RuntimeError, match="exited early.*code=7"):
        mod._wait_health("http://127.0.0.1:9", timeout_s=30.0, proc=dead_proc, log_path=log_file)



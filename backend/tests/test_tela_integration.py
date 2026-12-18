"""Dedicated tests for Tela optional local backend (M0/M1/M2/M3 contracts).

Uses httpx.MockTransport and synthetic sparse weights (tests.conftest.make_sparse_file);
real GPU inference is verified separately on Windows RTX 5080 and never claimed here.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from shine import api_post_enhancement as post
from shine.comfyops import relay_stage as stage
from shine.comfyops.relayvsr import source_digest
from shine.comfyops.setup_summary import summary as setup_summary
from shine.foundation.h3 import H3ExecutionRequest, H3ReferenceInput
from shine.media.post_media import run as run_media
from shine.models import MediaArtifact
from shine.tela.binding import (
    H3_TELA_WEIGHT_SPECS,
    RELAYVSR_TELA_WEIGHT_SPECS,
    bind_tela_installation,
    clear_tela_binding,
    tela_machine_readiness,
)
from shine.tela.client import TelaClient, TelaClientError, TelaSubmissionUncertain
from shine.tela.executor import (
    reconcile_tela_video_job,
    validate_tela_h3_request,
)
from shine.tela.managed_server import build_tela_serve_spec
from tests.conftest import create_project, make_sparse_file
from tests.test_delivery_acceptance import LOCAL, _decide
from tests.test_post_enhancement import base as post_base
from tests.test_post_enhancement import write_reel


def _make_fake_tela_env(tmp_path: Path) -> tuple[Path, Path]:
    tela_dir = tmp_path / "tela-bin"
    (tela_dir / "bin").mkdir(parents=True, exist_ok=True)
    exe = tela_dir / "bin" / "tela.exe"
    exe.write_bytes(b"fake-tela-binary-v0.5.23")

    comfy_root = tmp_path / "ComfyUI"
    models_root = comfy_root / "models"
    (models_root / "diffusion_models" / "Minimax-H3").mkdir(parents=True, exist_ok=True)
    (models_root / "clip").mkdir(parents=True, exist_ok=True)
    (models_root / "vae" / "MiniMax-H3(1)").mkdir(parents=True, exist_ok=True)
    for spec in H3_TELA_WEIGHT_SPECS:
        if spec["role"] == "dit":
            target = models_root / "diffusion_models" / "Minimax-H3" / spec["filename"]
        elif spec["role"] == "text_encoder":
            target = models_root / "clip" / spec["filename"]
        else:
            target = models_root / "vae" / "MiniMax-H3(1)" / spec["filename"]
        make_sparse_file(target, int(spec["expected_size"]))
    for spec in RELAYVSR_TELA_WEIGHT_SPECS:
        family = "diffusion_models" if spec["role"] == "relayvsr_model" else "vae"
        make_sparse_file(models_root / family / spec["filename"], int(spec["expected_size"]))
    return exe, comfy_root


def _fake_probe(exe: Path, *, gpu_cc: int = 120, gpu_ok: bool = True, abi_version: int = 5) -> dict:
    from shine.tela.binding import file_sha256

    return {
        "executable_path": str(exe.resolve()),
        "install_dir": str(exe.parent.parent.resolve()),
        "binary_sha256": file_sha256(exe),
        "version": "0.5.23",
        "version_line": "sfumato tela 0.5.23 (abi v5)",
        "abi_version": abi_version,
        "cuda_toolkit": "13.4",
        "cuda_architectures": "86,89,120",
        "gpu_name": "RTX 5080",
        "gpu_cc": gpu_cc,
        "gpu_ok": gpu_ok,
        "gpu_support": "supported" if gpu_ok else "unsupported",
        "vram_total_mb": 16275,
        "ffmpeg_ok": True,
        "ffprobe_ok": True,
        "checked_at": "2026-12-17T00:00:00",
    }


# ---------------------------------------------------------------------------
# 1. HTTP client & fault matrix (plan §5.2 & §11.2)
# ---------------------------------------------------------------------------


def test_tela_client_rejects_non_loopback_and_invalid_video_id():
    with pytest.raises(TelaClientError) as exc:
        TelaClient("http://192.168.1.10:8765")
    assert exc.value.code == "TELA_LOOPBACK_REQUIRED"

    client = TelaClient("http://127.0.0.1:8765", api_key="k")
    with pytest.raises(TelaClientError) as exc2:
        client.get_video("../etc/passwd")
    assert exc2.value.code == "TELA_INVALID_VIDEO_ID"


@pytest.mark.parametrize(
    ("status_code", "body", "expected_exc", "expected_code"),
    [
        (401, {"error": {"message": "bad key"}}, TelaClientError, "TELA_AUTH_FAILED"),
        (400, {"error": {"message": "bad param", "param": "steps"}}, TelaClientError, "TELA_BAD_REQUEST"),
        (413, {"error": {"message": "too big"}}, TelaClientError, "TELA_PAYLOAD_TOO_LARGE"),
        (429, {"error": {"message": "rate limited"}}, TelaClientError, "TELA_RATE_LIMITED"),
        (503, {"error": {"message": "queue full"}}, TelaClientError, "TELA_SERVICE_UNAVAILABLE"),
        (500, {"error": {"message": "crash"}}, TelaSubmissionUncertain, "TELA_SUBMIT_HTTP_500"),
        (202, {"status": "queued"}, TelaSubmissionUncertain, "TELA_SUBMIT_202_MISSING_ID"),
    ],
)
def test_tela_client_submit_fault_classification(status_code, body, expected_exc, expected_code):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.headers.get("Authorization") == "Bearer secret-token"
        return httpx.Response(status_code, json=body)

    client = TelaClient("http://127.0.0.1:18765", api_key="secret-token", transport=httpx.MockTransport(handler))
    with pytest.raises(expected_exc) as exc:
        client.submit_video_json({"prompt": "hello"})
    assert exc.value.code == expected_code
    # Zero implicit retries on POST /v1/videos!
    assert calls == 1


def test_tela_client_submit_timeout_raises_uncertain_without_retry():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    client = TelaClient("http://127.0.0.1:18765", api_key="k", transport=httpx.MockTransport(handler))
    with pytest.raises(TelaSubmissionUncertain) as exc:
        client.submit_video_json({"prompt": "hello"})
    assert exc.value.code == "TELA_SUBMIT_TRANSPORT_UNKNOWN"
    assert calls == 1


def test_tela_client_reconcile_404_and_instance_change_never_resubmit(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(404, json={"error": {"message": "expired"}})

    client = TelaClient("http://127.0.0.1:18765", api_key="k", transport=httpx.MockTransport(handler))
    with pytest.raises(TelaSubmissionUncertain) as exc:
        reconcile_tela_video_job(
            client,
            video_id="vid_0001_deadbeef",
            expected_instance_startup_id="inst-a",
            current_instance_startup_id="inst-a",
            work_dir=tmp_path,
        )
    assert exc.value.code == "TELA_RECONCILE_404_EXPIRED"

    with pytest.raises(TelaSubmissionUncertain) as exc2:
        reconcile_tela_video_job(
            client,
            video_id="vid_0001_deadbeef",
            expected_instance_startup_id="inst-a",
            current_instance_startup_id="inst-b",
            work_dir=tmp_path,
        )
    assert exc2.value.code == "TELA_RECONCILE_INSTANCE_CHANGED"


def test_tela_client_download_truncation_rejected(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"short", headers={"Content-Length": "999"})

    client = TelaClient("http://127.0.0.1:18765", api_key="k", transport=httpx.MockTransport(handler))
    dest = tmp_path / "out.mp4"
    with pytest.raises(TelaClientError) as exc:
        client.download_video("vid_0002_abcd", dest)
    assert exc.value.code == "TELA_CONTENT_TRUNCATED"
    assert not dest.exists()


# ---------------------------------------------------------------------------
# 2. Binding & read-only weight projection (plan §3.2)
# ---------------------------------------------------------------------------


def test_tela_binding_unbound_does_not_degrade_setup_summary(api, tmp_path: Path):
    _client, factory, settings = api
    with factory() as db:
        snap = setup_summary(db, settings)
        assert snap["tela"]["bound"] is False
        assert snap["tela"]["status"] == "UNBOUND"
        assert "TELA_NOT_BOUND" not in snap["blockers"]


def test_tela_binding_reuses_sparse_weights_and_blocks_missing_primary_dit(api, tmp_path: Path):
    _client, factory, settings = api
    exe, comfy_root = _make_fake_tela_env(tmp_path)
    installation = {"root": str(comfy_root), "is_mock": False}

    with factory.begin() as db:
        bind_tela_installation(db, exe, probe_result=_fake_probe(exe))
    with factory() as db:
        state = tela_machine_readiness(db, settings, installation=installation)
        assert state["bound"] is True
        assert state["status"] == "READY"
        assert state["capabilities"]["post_upscale"]["available"] is True
        assert state["capabilities"]["ref2va_independent"]["available"] is True
        assert state["capabilities"]["continuity"]["available"] is False
        assert state["capabilities"]["mv"]["available"] is False
        assert state["binary"]["text_quant"] == "nvfp4a8"

    # Removing primary H3 DiT must block BOTH ref2va_independent and post_upscale
    # (never claim standalone HTTP X2 works without H3 primary checkpoint).
    dit_path = comfy_root / "models" / "diffusion_models" / "Minimax-H3" / H3_TELA_WEIGHT_SPECS[0]["filename"]
    dit_path.unlink()
    with factory() as db:
        state2 = tela_machine_readiness(db, settings, installation=installation)
        assert state2["capabilities"]["post_upscale"]["available"] is False
        codes = {b["code"] for b in state2["capabilities"]["post_upscale"]["blockers"]}
        assert "TELA_SERVE_PRIMARY_CHECKPOINT_MISSING" in codes

    with factory.begin() as db:
        assert clear_tela_binding(db) is True


def test_relayvsr_alias_must_load_the_pinned_file(api, tmp_path: Path):
    """The instance resolves the upscaler alias itself: prove which file it loads."""
    _client, factory, settings = api
    exe, comfy_root = _make_fake_tela_env(tmp_path)
    installation = {"root": str(comfy_root), "is_mock": False}
    with factory.begin() as db:
        bind_tela_installation(db, exe, probe_result=_fake_probe(exe))

    with factory() as db:
        state = tela_machine_readiness(db, settings, installation=installation)
    alias = state["relayvsr_alias"]
    model_name = RELAYVSR_TELA_WEIGHT_SPECS[0]["filename"]
    pinned = (comfy_root / "models" / "diffusion_models" / model_name).resolve()
    assert alias["proven"] is True
    assert alias["roles"]["relayvsr_model"]["status"] == "PINNED"
    assert alias["roles"]["relayvsr_model"]["loaded_path"] == str(pinned)
    assert state["capabilities"]["post_upscale"]["available"] is True

    # The attempt identity states the file the alias really loads.
    spec = build_tela_serve_spec(state, purpose="tela_upscale", port=18777, work_dir=tmp_path / "work")
    assert spec["model_identity"]["relayvsr_alias_model"] == str(pinned)
    assert spec["model_identity"]["relayvsr_alias_vae"] == alias["roles"]["relayvsr_vae"]["loaded_path"]

    # A second same-named file in the served root: nobody can prove which one loads.
    shadow = comfy_root / "models" / "unet" / model_name
    shadow.parent.mkdir(parents=True, exist_ok=True)
    make_sparse_file(shadow, int(RELAYVSR_TELA_WEIGHT_SPECS[0]["expected_size"]))
    with factory() as db:
        ambiguous = tela_machine_readiness(db, settings, installation=installation)
    codes = {b["code"] for b in ambiguous["capabilities"]["post_upscale"]["blockers"]}
    assert "TELA_RELAYVSR_ALIAS_AMBIGUOUS" in codes
    assert ambiguous["capabilities"]["post_upscale"]["available"] is False
    assert ambiguous["relayvsr_alias"]["proven"] is False

    with factory.begin() as db:
        assert clear_tela_binding(db) is True


def test_relayvsr_alias_also_proves_the_instance_own_models_dir(api, tmp_path: Path):
    """TELA_MODELS is served too: a stale file there must not shadow the pinned weight."""
    _client, factory, settings = api
    exe, comfy_root = _make_fake_tela_env(tmp_path)
    installation = {"root": str(comfy_root), "is_mock": False}
    with factory.begin() as db:
        bind_tela_installation(db, exe, probe_result=_fake_probe(exe))

    stale_dir = Path(settings.data_dir) / "tela-runtime" / "models" / "diffusion_models"
    stale_dir.mkdir(parents=True, exist_ok=True)
    make_sparse_file(
        stale_dir / RELAYVSR_TELA_WEIGHT_SPECS[0]["filename"],
        int(RELAYVSR_TELA_WEIGHT_SPECS[0]["expected_size"]),
    )

    with factory() as db:
        state = tela_machine_readiness(db, settings, installation=installation)
    codes = {b["code"] for b in state["capabilities"]["post_upscale"]["blockers"]}
    assert "TELA_RELAYVSR_ALIAS_AMBIGUOUS" in codes
    assert state["capabilities"]["post_upscale"]["available"] is False

    with factory.begin() as db:
        assert clear_tela_binding(db) is True


# ---------------------------------------------------------------------------
# 3. M1 post-enhancement RelayVSR X2 with Tela (director7 / manual4 / mv)
# ---------------------------------------------------------------------------


def test_m1_post_enhancement_tela_end_to_end_and_comfyui_coexistence(api, tmp_path: Path, monkeypatch):
    client_api, factory, settings = api
    exe, comfy_root = _make_fake_tela_env(tmp_path)
    with factory.begin() as db:
        bind_tela_installation(db, exe, probe_result=_fake_probe(exe))

    # Point setup_summary installation resolution to our synthetic ComfyUI weights root.
    from shine.comfyops import setup_summary as ss

    monkeypatch.setattr(
        ss,
        "resolve_installation",
        lambda *a, **kw: {
            "selected": {"root": str(comfy_root), "is_mock": False},
            "candidates": [],
            "choice_required": False,
        },
    )
    monkeypatch.setattr(
        post,
        "relayvsr_machine_readiness",
        lambda *a, **kw: {
            "available": False,
            "status": "BLOCKED",
            "blockers": [{"code": "COMFY_UNAVAILABLE"}],
        },
    )

    pid = create_project(client_api)
    rel = f"artifacts/{pid}/delivery/source.mkv"
    src_path = settings.data_dir / rel
    sha = write_reel(src_path, settings, audio=(440,))
    with factory.begin() as db:
        art = MediaArtifact(
            project_id=pid,
            artifact_kind="delivery",
            storage_path=rel,
            sha256=sha,
            content_type="video/x-matroska",
            byte_size=src_path.stat().st_size,
            provenance={"segment_frames": [11, 13]},
        )
        db.add(art)
        db.flush()
        did = art.id
    assert _decide(client_api, did, sha).status_code == 200

    url = post_base(pid)
    # History must separate ComfyUI (unavailable) from Tela (available).
    hist = client_api.get(url, params={"source_delivery_id": did}).json()
    assert hist["available"] is True
    assert hist["backends"]["comfyui"]["available"] is False
    assert hist["backends"]["tela"]["available"] is True

    # Default ComfyUI order is still refused because ComfyUI RelayVSR is unavailable!
    r_comfy = client_api.post(
        url,
        json={"source_delivery_id": did, "expected_source_sha256": sha, "target_profile": "x2"},
        headers=LOCAL,
    )
    assert r_comfy.status_code == 409

    # Explicit Tela order succeeds with post-enhance-v2 schema!
    r_tela = client_api.post(
        url,
        json={"source_delivery_id": did, "expected_source_sha256": sha, "target_profile": "x2", "backend": "tela"},
        headers=LOCAL,
    )
    assert r_tela.status_code == 202, r_tela.text
    order_data = r_tela.json()
    assert order_data["backend"] == "tela"
    assert order_data["schema"] == "post-enhance-v2"

    # Idempotent repeat click returns the exact same order id.
    r_dup = client_api.post(
        url,
        json={"source_delivery_id": did, "expected_source_sha256": sha, "target_profile": "x2", "backend": "tela"},
        headers=LOCAL,
    )
    assert r_dup.status_code == 202
    assert r_dup.json()["id"] == order_data["id"]

    # Build a MockTransport TelaClient that produces a genuine 2x upscaled MP4 via ffmpeg.
    submitted_count = 0
    videos: dict[str, bytes] = {}

    def tela_handler(request: httpx.Request) -> httpx.Response:
        nonlocal submitted_count
        if request.method == "POST" and request.url.path == "/v1/videos":
            submitted_count += 1
            vid = f"vid_000{submitted_count}_test"
            # Decode uploaded video segment from multipart body? Even simpler: inspect segment via tmp file.
            # Extract mp4 bytes from multipart payload.
            body = request.read()
            start_mp4 = body.find(b"ftyp")
            assert start_mp4 >= 4, "uploaded mp4 missing ftyp header"
            raw_mp4 = body[start_mp4 - 4:]
            end_boundary = raw_mp4.rfind(b"\r\n--")
            if end_boundary > 0:
                raw_mp4 = raw_mp4[:end_boundary]
            in_p = tmp_path / f"seg_{submitted_count}_in.mp4"
            out_p = tmp_path / f"seg_{submitted_count}_out.mp4"
            in_p.write_bytes(raw_mp4)
            run_media(
                settings.ffmpeg_path, "-nostdin", "-y", "-v", "error",
                "-i", in_p, "-vf", "scale=iw*2:ih*2", "-an",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", out_p,
            )
            videos[vid] = out_p.read_bytes()
            return httpx.Response(202, json={"id": vid, "status": "queued"})
        if (
            request.method == "GET"
            and request.url.path.startswith("/v1/videos/")
            and request.url.path.endswith("/content")
        ):
            vid = request.url.path.split("/")[3]
            return httpx.Response(200, content=videos[vid], headers={"Content-Length": str(len(videos[vid]))})
        if request.method == "GET" and request.url.path.startswith("/v1/videos/"):
            vid = request.url.path.split("/")[3]
            return httpx.Response(
                200, json={"id": vid, "status": "completed", "progress": 100, "tela": {"wall_ms": 100}}
            )
        if request.method == "DELETE" and request.url.path.startswith("/v1/videos/"):
            vid = request.url.path.split("/")[3]
            return httpx.Response(200, json={"id": vid, "deleted": True})
        return httpx.Response(404)

    mock_tela = TelaClient("http://127.0.0.1:18888", api_key="test-key", transport=httpx.MockTransport(tela_handler))

    # Process both segments through the exact production worker entrypoint; zero ComfyUI startup!
    assert (
        stage.run_pending_relay_items(factory, settings=settings, worker_id="unit", comfy_client=mock_tela, limit=1)
        == 1
    )
    assert (
        stage.run_pending_relay_items(factory, settings=settings, worker_id="unit", comfy_client=mock_tela, limit=1)
        == 1
    )
    assert submitted_count == 2

    detail = client_api.get(f"{url}/{order_data['id']}").json()
    assert detail["status"] == "DELIVERED"
    assert detail["completed"] == 2
    assert detail["receipt"]["source_sha256"] == sha
    assert source_digest(src_path) == sha


def test_m1_post_enhancement_tela_unknown_submission_never_resubmits(api, tmp_path: Path, monkeypatch):
    client_api, factory, settings = api
    exe, comfy_root = _make_fake_tela_env(tmp_path)
    with factory.begin() as db:
        bind_tela_installation(db, exe, probe_result=_fake_probe(exe))
    from shine.comfyops import setup_summary as ss

    monkeypatch.setattr(
        ss,
        "resolve_installation",
        lambda *a, **kw: {
            "selected": {"root": str(comfy_root), "is_mock": False},
            "candidates": [],
            "choice_required": False,
        },
    )

    pid = create_project(client_api)
    rel = f"artifacts/{pid}/delivery/source.mkv"
    src_path = settings.data_dir / rel
    sha = write_reel(src_path, settings, audio=(440,))
    with factory.begin() as db:
        art = MediaArtifact(
            project_id=pid, artifact_kind="delivery", storage_path=rel, sha256=sha,
            content_type="video/x-matroska", byte_size=src_path.stat().st_size, provenance={"segment_frames": [24]},
        )
        db.add(art)
        db.flush()
        did = art.id
    assert _decide(client_api, did, sha).status_code == 200

    url = post_base(pid)
    order = client_api.post(
        url,
        json={"source_delivery_id": did, "expected_source_sha256": sha, "target_profile": "x2", "backend": "tela"},
        headers=LOCAL,
    ).json()

    posts = 0

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.method == "POST":
            posts += 1
            raise httpx.ReadTimeout("dropped after send", request=request)
        return httpx.Response(404)

    mock_tela = TelaClient("http://127.0.0.1:18889", api_key="k", transport=httpx.MockTransport(timeout_handler))
    stage.run_pending_relay_items(factory, settings=settings, worker_id="unit", comfy_client=mock_tela, limit=1)
    assert posts == 1

    detail = client_api.get(f"{url}/{order['id']}").json()
    assert detail["status"] == "FAILED" or detail["status"] == "NEEDS_REVIEW"
    assert detail["error_code"] == "RELAY_SUBMISSION_OUTCOME_UNKNOWN"
    assert detail["can_retry"] is False

    # Retry endpoint must refuse blind retry on UNKNOWN!
    r_retry = client_api.post(f"{url}/{order['id']}/retry", headers=LOCAL)
    assert r_retry.status_code == 409


# ---------------------------------------------------------------------------
# 4. H3 request validator guardrails (M2/M3)
# ---------------------------------------------------------------------------


def test_tela_h3_validator_blocks_continuity_pdd8_and_text_only(tmp_path: Path):
    ref_img = tmp_path / "ref.png"
    ref_img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    ref = H3ReferenceInput(
        family="image",
        path=ref_img,
        filename="ref.png",
        content_type="image/png",
        sha256="a" * 64,
        role_label="Picture 1",
    )
    # Valid standalone native20 Ref2VA
    ok_req = H3ExecutionRequest(
        prompt_text="<Picture 1> test", prompt_sha256="b" * 64, duration_s=5.0, width=672, height=384, seed=77,
        references=[ref], accelerator_id="native20",
    )
    assert validate_tela_h3_request(ok_req) == []

    # Tail latent (first shot of continuity chain) -> blocked
    tail_req = H3ExecutionRequest(
        prompt_text="<Picture 1> test", prompt_sha256="b" * 64, duration_s=5.0, width=672, height=384, seed=77,
        references=[ref], accelerator_id="native20", tail_latent=True,
    )
    assert any(b["code"] == "TELA_CONTINUITY_UNSUPPORTED" for b in validate_tela_h3_request(tail_req))

    # PDD8 -> blocked
    pdd_req = H3ExecutionRequest(
        prompt_text="<Picture 1> test", prompt_sha256="b" * 64, duration_s=5.0, width=672, height=384, seed=77,
        references=[ref], accelerator_id="pdd8",
    )
    assert any(b["code"] == "TELA_ACCELERATOR_UNSUPPORTED" for b in validate_tela_h3_request(pdd_req))

    # No references (pure text T2VA) -> blocked
    t2v_req = H3ExecutionRequest(
        prompt_text="text only", prompt_sha256="b" * 64, duration_s=5.0, width=672, height=384, seed=77,
        references=[], accelerator_id="native20",
    )
    assert any(b["code"] == "PROJECT_REQUIRES_REF2VA" for b in validate_tela_h3_request(t2v_req))


# ---------------------------------------------------------------------------
# 5. M2 Manual4 Tela production + guardrails + UNKNOWN (mock TelaClient)
# ---------------------------------------------------------------------------


def _multipart_field(body: bytes, name: str) -> str | None:
    """Read one multipart form field out of an httpx request body."""
    import re

    pattern = rb'name="' + re.escape(name.encode("utf-8")) + rb'"\r?\n\r?\n(.*?)\r?\n'
    match = re.search(pattern, body, re.S)
    return match.group(1).decode("utf-8", "replace") if match else None


def _make_mock_tela_h3_client(settings, *, fail_timeout: bool = False):
    """Build an in-memory mock TelaClient that renders the size and frames it was asked for.

    A real renderer honours the frozen request, so the fake does too: a hard-coded clip
    would make technical QC compare against bytes no shot ever asked for.
    """
    from tests.conftest import make_test_video_bytes

    rendered: dict[tuple[int, int, int], bytes] = {}
    by_video: dict[str, bytes] = {}
    posts = {"count": 0}

    def _clip(width: int, height: int, frames: int) -> bytes:
        key = (width, height, frames)
        if key not in rendered:
            rendered[key] = make_test_video_bytes(
                width=width, height=height, duration_s=frames / 24, fps=24, with_audio=True
            )
        return rendered[key]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/v1/videos":
            posts["count"] += 1
            if fail_timeout:
                raise httpx.ReadTimeout("timeout after submit", request=request)
            video_id = f"vid_mock_{posts['count']}"
            size = _multipart_field(request.content, "size") or "672x384"
            raw_width, _, raw_height = size.partition("x")
            frames = int(_multipart_field(request.content, "frames") or 124)
            by_video[video_id] = _clip(int(raw_width), int(raw_height), frames)
            return httpx.Response(202, json={"id": video_id, "status": "queued"})
        if request.method == "GET" and path.startswith("/v1/videos/") and path.endswith("/content"):
            payload = by_video.get(path.split("/")[3]) or _clip(672, 384, 124)
            return httpx.Response(
                200,
                content=payload,
                headers={"content-type": "video/mp4", "content-length": str(len(payload))},
            )
        if request.method == "GET" and path.startswith("/v1/videos/"):
            vid = path.split("/")[-1]
            return httpx.Response(200, json={"id": vid, "status": "completed", "progress": 100})
        if request.method == "POST" and path == "/free":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    return TelaClient("http://127.0.0.1:18891", api_key="mock-key", transport=httpx.MockTransport(handler)), posts


def test_m2_manual4_tela_guardrails_and_execution(api, tmp_path: Path, monkeypatch):
    from shine.comfyops import setup_summary as ss
    from shine.manual4.storage.models import M4Job
    from shine.manual4.worker import execute_next_m4_run
    from tests.conftest import PNG

    client_api, factory, settings = api
    exe, comfy_root = _make_fake_tela_env(tmp_path)
    with factory.begin() as db:
        bind_tela_installation(db, exe, probe_result=_fake_probe(exe))
    monkeypatch.setattr(
        ss,
        "resolve_installation",
        lambda *a, **kw: {
            "selected": {"root": str(comfy_root), "is_mock": False},
            "candidates": [],
            "choice_required": False,
        },
    )

    pid = client_api.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL,
        json={"title": "M2 Tela Unit Test", "max_shot_seconds": 15.0},
    ).json()["id"]

    raw_text = (
        "第1集：测试（目标总时长：10s）\n"
        "第1镜（5s）：林晚站在巷口。\n"
        "人物：林晚\n"
        "第2镜（5s）：林晚转身。\n"
        "人物：林晚\n"
    )
    assert client_api.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/import",
        headers=LOCAL,
        data={"text": raw_text, "filename": "plan.txt"},
    ).status_code in (200, 201)
    assert client_api.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
        headers=LOCAL,
        json={"acknowledge_duration_mismatch": False},
    ).status_code == 200

    reqs = client_api.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()["requirements"]
    up = client_api.post(
        f"/api/v1/manual4/projects/{pid}/assets/upload",
        headers=LOCAL,
        data={"family": "character", "entity_name": "林晚", "requirement_id": reqs[0]["id"]},
        files={"file": ("linwan.png", PNG, "image/png")},
    ).json()["asset"]
    client_api.post(f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote", headers=LOCAL, json={})

    state = client_api.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    backends = {b["provider"]: b for b in state["options"]["render_backends"]}
    assert backends["comfyui"]["default"] is True
    assert backends["tela"]["available"] is True

    shots = state["episodes"][0]["shots"]
    prompt_txt = "subject_definitions:\n<Picture 1>: Lin Wan\ndetailed_description:\nLin Wan stands in alley."
    for sh in shots:
        assert client_api.post(
            f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/prompt/freeze",
            headers=LOCAL,
            json={"prompt_text": prompt_txt},
        ).status_code == 200

    # PDD8 must be refused by name on Tela
    r_pdd = client_api.post(
        f"/api/v1/manual4/projects/{pid}/production/runs",
        headers=LOCAL,
        json={"scope_kind": "project", "provider": "tela", "accelerator_id": "pdd8"},
    )
    assert r_pdd.status_code == 409
    assert r_pdd.json()["detail"]["code"] == "STRATEGY_BLOCKED"

    # Valid native20 independent Ref2VA run executes via injected mock TelaClient
    r_run = client_api.post(
        f"/api/v1/manual4/projects/{pid}/production/runs",
        headers=LOCAL,
        json={"scope_kind": "project", "provider": "tela", "accelerator_id": "native20"},
    )
    assert r_run.status_code in (200, 201), r_run.text
    run_id = r_run.json()["run"]["id"]

    mock_tela, posts = _make_mock_tela_h3_client(settings)
    m4_factory = client_api.app.state.m4_session_factory
    m4_root = client_api.app.state.m4_root
    ran = execute_next_m4_run(factory, m4_factory, settings, m4_root, worker_id="m2-unit", tela_client=mock_tela)
    assert ran == run_id
    with m4_factory() as m4db:
        jobs = m4db.scalars(select(M4Job).where(M4Job.run_id == run_id).order_by(M4Job.ordinal)).all()
        assert [(j.status, j.failure_code) for j in jobs] == [("PASSED", None), ("PASSED", None)]
    assert posts["count"] == 2

    # UNKNOWN submission on Tela never blind-resubmits
    r_run2 = client_api.post(
        f"/api/v1/manual4/projects/{pid}/production/runs",
        headers=LOCAL,
        json={
            "scope_kind": "shot",
            "scope_target_ids": [shots[0]["id"]],
            "provider": "tela",
            "accelerator_id": "native20",
        },
    )
    assert r_run2.status_code in (200, 201), r_run2.text
    run2_id = r_run2.json()["run"]["id"]
    timeout_tela, posts2 = _make_mock_tela_h3_client(settings, fail_timeout=True)
    execute_next_m4_run(factory, m4_factory, settings, m4_root, worker_id="m2-unit", tela_client=timeout_tela)
    assert posts2["count"] == 1
    with m4_factory() as m4db:
        j2 = m4db.scalar(select(M4Job).where(M4Job.run_id == run2_id))
        assert j2 is not None and j2.status == "NEEDS_REVIEW"
        assert j2.failure_code == "M4_TELA_SUBMISSION_OUTCOME_UNKNOWN"


# ---------------------------------------------------------------------------
# 6. M3 Director7 Tela package, continuity gate, series & worker execution
# ---------------------------------------------------------------------------


def test_m3_director7_tela_package_continuity_gate_and_series_execution(api, tmp_path: Path, monkeypatch):
    from fastapi import HTTPException

    from shine.api_segments import accepted_job
    from shine.comfyops import setup_summary as ss
    from shine.comfyops.production_series import claim_series, create_series, run_production_series
    from shine.director.models import DirectorEpisodePlan
    from shine.director.package import build_package, confirm_package, package_readiness
    from shine.models import Job, Project, Shot
    from shine.schemas import CreateJob, OutputSpec, RenderProvider
    from shine.strategy import DEFAULT_STRATEGY
    from tests.conftest import PNG, asset_decision, create_shot, freeze_style, upload_asset

    client_api, factory, settings = api
    exe, comfy_root = _make_fake_tela_env(tmp_path)
    with factory.begin() as db:
        bind_tela_installation(db, exe, probe_result=_fake_probe(exe))
    monkeypatch.setattr(
        ss,
        "resolve_installation",
        lambda *a, **kw: {
            "selected": {"root": str(comfy_root), "is_mock": False},
            "candidates": [],
            "choice_required": False,
        },
    )

    pid = create_project(client_api)
    style = freeze_style(client_api, pid)
    style_id = style["id"]
    asset = upload_asset(
        client_api, pid, content=PNG, filename="hero.png", kind="image", role="character", content_type="image/png"
    )
    asset_decision(client_api, asset["id"], "approve")
    asset_decision(client_api, asset["id"], "lock")
    s1 = create_shot(
        client_api, pid, style_id, title="S01", duration=5.0,
        bindings=[{"asset_id": asset["id"], "use_as": "subject", "role": "hero"}],
    )

    with factory.begin() as db:
        plan = DirectorEpisodePlan(
            project_id=pid,
            version=1,
            status="CONFIRMED",
            target_seconds=8,
            tolerance_seconds=5,
            sha256="a" * 64,
            payload={
                "schema_version": "1",
                "target_seconds": 8.0,
                "tolerance_seconds": 5.0,
                "episodes": [
                    {
                        "episode_id": "ep01",
                        "order": 1,
                        "title": "第1集",
                        "shot_ids": [s1["id"]],
                        "planned_seconds": 5.0,
                    }
                ],
            },
        )
        db.add(plan)
        db.flush()
        proj = db.get(Project, pid)
        native20_strategy = DEFAULT_STRATEGY.model_copy(update={"accelerator_id": "native20"}).model_dump(mode="json")

        # 1. Tela package builds cleanly for independent native20 Ref2VA shot
        pkg_tela = build_package(
            db, proj, strategy=native20_strategy, provider="tela",
            output={"width": 672, "height": 384, "fps": 24}, settings=settings,
        )
        assert pkg_tela.manifest["binding"]["provider"] == "tela"
        confirm_package(db, pkg_tela, actor="test", asset_root=settings.data_dir)
        rd = package_readiness(db, pkg_tela, asset_root=settings.data_dir)
        assert rd["startable"] is True, rd["blockers"]

        # 2. PDD8 with Tela must refuse 409 STRATEGY_BLOCKED
        pdd8_strategy = DEFAULT_STRATEGY.model_copy(update={"accelerator_id": "pdd8"}).model_dump(mode="json")
        with pytest.raises(HTTPException) as pdd_exc:
            build_package(db, proj, strategy=pdd8_strategy, provider="tela", settings=settings)
        assert pdd_exc.value.status_code == 409

        # 3. Create Tela ProductionSeries and execute via worker
        shot_row = db.get(Shot, s1["id"])
        body = CreateJob(
            shot_id=shot_row.id,
            provider=RenderProvider.TELA,
            strategy=native20_strategy,
            output=OutputSpec(width=672, height=384, fps=24),
        )
        series, first_job = create_series(db, proj, [shot_row], body=body, settings=settings, offline=False)
        series_id = series.id
        job_id = first_job.id

    claimed = claim_series(factory, "m3-unit-worker", providers=("tela",))
    assert claimed is not None and claimed.id == series_id
    mock_tela, posts = _make_mock_tela_h3_client(settings)
    res = run_production_series(
        factory, "m3-unit-worker", series_id,
        settings=settings, recipe=None, review_configs={},
        comfy_client=mock_tela,
    )
    with factory() as db:
        job = db.get(Job, job_id)
        assert res["status"] == "COMPLETED", (res, job.status if job else None, job.failure_code if job else None)
        assert posts["count"] == 1
        assert job is not None and job.status == "PASSED"
        assert accepted_job(db, job, settings.data_dir) is True

    # 4. Adding a continuity shot (last_frame -> latent hold) blocks Tela package without splitting
    s2 = create_shot(
        client_api, pid, style_id, title="S02", duration=5.0,
        continuity={"mode": "last_frame", "previous_shot_id": s1["id"]},
        bindings=[{"asset_id": asset["id"], "use_as": "subject", "role": "hero"}],
    )
    with factory.begin() as db:
        plan2 = DirectorEpisodePlan(
            project_id=pid,
            version=2,
            status="CONFIRMED",
            target_seconds=10,
            tolerance_seconds=5,
            sha256="b" * 64,
            payload={
                "schema_version": "1",
                "target_seconds": 10.0,
                "tolerance_seconds": 5.0,
                "episodes": [
                    {
                        "episode_id": "ep01",
                        "order": 1,
                        "title": "第1集",
                        "shot_ids": [s1["id"], s2["id"]],
                        "planned_seconds": 10.0,
                    }
                ],
            },
        )
        db.add(plan2)
        db.flush()
        proj = db.get(Project, pid)
        with pytest.raises(HTTPException) as cont_exc:
            build_package(db, proj, plan=plan2, strategy=native20_strategy, provider="tela", settings=settings)
        assert cont_exc.value.status_code == 409
        blockers = cont_exc.value.detail["blockers"]
        assert any(b["code"] == "TELA_CONTINUITY_UNSUPPORTED" for b in blockers)


def _stub_managed_tela_preflight(monkeypatch, module, tmp_path):
    """An isolated lifecycle proof; never launches a process or touches a real port."""
    from shine.foundation import runtime

    monkeypatch.setattr(runtime, "retire_idle_director7_image_renderer", lambda *_: None)
    monkeypatch.setattr(module, "tela_machine_readiness", lambda *_: {
        "capabilities": {
            "ref2va_independent": {"available": True},
            "post_upscale": {"available": True},
        },
    })
    monkeypatch.setattr(module, "_pick_free_loopback_port", lambda: 30428)
    monkeypatch.setattr(module, "build_tela_serve_spec", lambda *_, **__: {
        "argv": [], "cwd": str(tmp_path), "pinned_files": [],
        "config_sha256": "test-runtime", "model_identity": {},
    })
    monkeypatch.setattr(module, "_store_instance_secret", lambda *_: "test-secret-ref")
    monkeypatch.setattr(module, "_clean_tela_env", lambda *_, **__: {})

    class Client:
        def __init__(self, *_, **__):
            pass

        def readyz(self):
            return True, {}

        def free_vram(self):
            pass

    monkeypatch.setattr(module, "TelaClient", Client)


def test_tela_initial_audit_failure_releases_lease_before_heartbeat(api, monkeypatch, tmp_path):
    from shine.comfyops.models import ResourceLease
    from shine.tela import managed_server as module

    _, factory, settings = api
    _stub_managed_tela_preflight(monkeypatch, module, tmp_path)
    started = []

    def lost_write(*_):
        raise RuntimeError("isolated startup-record write failure")

    real_thread = module.threading.Thread

    def instrument_thread(**kwargs):
        real = real_thread(**kwargs)
        return SimpleNamespace(start=lambda: started.append(real))

    monkeypatch.setattr(module, "_upsert_startup_record", lost_write)
    monkeypatch.setattr(module, "threading", SimpleNamespace(
        Event=module.threading.Event, Thread=instrument_thread,
    ))
    with pytest.raises(RuntimeError, match="startup-record write failure"):
        with module.managed_tela_server(factory, settings, purpose="tela_h3", owner="baseline-proof"):
            pytest.fail("No renderer can launch without the existing startup audit record")
    assert not started
    with factory() as db:
        leases = db.scalars(select(ResourceLease)).all()
    assert len(leases) == 1 and leases[0].status == "RELEASED"


def test_resumed_tela_series_obtains_a_new_shared_lease_without_reusing_a_released_row(api, monkeypatch):
    from contextlib import contextmanager

    from fastapi import HTTPException

    from shine import worker
    from shine.comfyops.models import ResourceLease
    from shine.comfyops.scheduler import RESOURCE_BUSY_CODE, ResourceScheduler
    from shine.tela import managed_server as module

    _, factory, settings = api
    scheduler = ResourceScheduler()
    series = "synthetic-resume-series"
    old_scope = f"tela-series:{series}"

    def enqueue(owner):
        with factory.begin() as db:
            return scheduler.enqueue(db, owner, 8192).id

    def admit(lease_id):
        with factory() as db:
            return scheduler.admit(db, lease_id)

    def release(lease_id, owner):
        with factory.begin() as db:
            scheduler.release(db, lease_id, owner)

    old_id = enqueue(old_scope)
    assert admit(old_id)
    release(old_id, old_scope)

    owners = []

    @contextmanager
    def managed(*_, owner, **__):
        lease_id = enqueue(owner)
        owners.append((owner, lease_id))
        if not admit(lease_id):
            release(lease_id, owner)
            raise HTTPException(409, RESOURCE_BUSY_CODE)
        try:
            yield SimpleNamespace(client=object())
        finally:
            release(lease_id, owner)

    monkeypatch.setattr(module, "managed_tela_server", managed)
    monkeypatch.setattr(worker, "_run_one", lambda *_, expected_job_id, **__: expected_job_id)

    def run():
        return worker._run_managed_tela_loop(
            factory, "fixture", settings=settings, first_job_id="next-unsubmitted-shot", series_id=series,
        )

    busy_owner = "dynamic-other-pipeline"
    busy_id = enqueue(busy_owner)
    assert admit(busy_id)
    with pytest.raises(HTTPException) as refused:
        run()
    assert refused.value.detail == RESOURCE_BUSY_CODE
    release(busy_id, busy_owner)

    assert run() == ["next-unsubmitted-shot"]
    assert owners[0][0] != owners[1][0] != old_scope
    assert all(owner.startswith(old_scope + ":") for owner, _ in owners)
    with factory() as db:
        assert db.get(ResourceLease, old_id).status == "RELEASED"
        assert all(db.get(ResourceLease, lease_id).status == "RELEASED" for _, lease_id in owners)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows owned Job Object and listener path")
@pytest.mark.parametrize("borrowed,port_result", [
    (False, "busy"),
    (False, "unreadable"),
    (True, "busy"),
    (False, "free"),
    (True, "free"),
])
def test_tela_exit_requires_shared_stop_proof_for_owned_and_borrowed_lease(
    api, monkeypatch, tmp_path, borrowed, port_result,
):
    from shine.comfyops.models import ResourceLease
    from shine.comfyops.scheduler import ResourceScheduler
    from shine.models import AppSetting
    from shine.tela import managed_server as module

    _, factory, settings = api
    _stub_managed_tela_preflight(monkeypatch, module, tmp_path)
    ended = False
    pid = 76543

    class Group:
        def __init__(self):
            self.pid = pid

        def exit_code_if_stopped(self):
            return None

        def terminate(self, **_):
            nonlocal ended
            ended = True
            return {"active_processes": 0}

    def listeners(_port):
        if port_result == "unreadable":
            raise ValueError("isolated listener proof unavailable")
        return [("127.0.0.1", 12345)] if port_result == "busy" else []

    monkeypatch.setattr(module, "OwnedProcessGroup", SimpleNamespace(launch=lambda *_, **__: Group()))
    monkeypatch.setattr(module, "windows_loopback_listener_pid", lambda _: pid)
    monkeypatch.setattr(module, "inspect_named_group", lambda *_, **__: not ended)
    monkeypatch.setattr(module, "process_identity", lambda _: None if ended else "test-renderer-birth")
    monkeypatch.setattr(module, "named_group_active_processes", lambda _: 0 if ended else 1)
    monkeypatch.setattr(module, "windows_port_listeners", listeners)
    original = module._await_windows_exit
    monkeypatch.setattr(module, "_await_windows_exit", lambda state: original(state, timeout_s=0))

    options = {}
    scheduler = ResourceScheduler()
    owner = "relay-fixture"
    if borrowed:
        with factory.begin() as db:
            lease_id = scheduler.enqueue(db, owner, 16384, True, 10).id
        with factory() as db:
            assert scheduler.admit(db, lease_id)
        options.update(acquire_lease=False, existing_lease_id=lease_id)

    purpose = "tela_upscale" if borrowed else "tela_h3"
    with module.managed_tela_server(factory, settings, purpose=purpose, owner="owned-fixture", **options) as instance:
        assert instance.pid == pid and instance.lease_id
        assert module._runtime_state_path(settings.data_dir).is_file()
    assert ended
    unproven = port_result != "free"
    with factory() as db:
        marker = db.get(AppSetting, module.TELA_STARTUP_KEY_PREFIX + purpose).value
        lease = db.get(ResourceLease, instance.lease_id)
    assert marker["stage"] == ("RECONCILE_REQUIRED" if unproven else "STOPPED")
    assert ("stopped_at" in marker) is not unproven
    assert module._runtime_state_path(settings.data_dir).exists() is unproven
    if unproven:
        assert lease.status == "RECONCILE_REQUIRED"
    else:
        assert lease.status == ("ACTIVE" if borrowed else "RELEASED")


@pytest.mark.parametrize("status,expected", [
    (200, "已接收取消请求"), (404, "未确认 Tela 收到"), (None, "未确认 Tela 收到"),
])
def test_tela_cancel_receipt_does_not_claim_gpu_is_free(status, expected):
    from shine.foundation.h3 import H3ExecutionError
    from shine.tela.executor import _poll_until_done

    class Client:
        def delete_video(self, ident):
            assert ident == "test-owned-video"
            if status is None:
                raise TimeoutError("isolated cancellation timeout")
            return status, {"deleted": status == 200}

    with pytest.raises(H3ExecutionError, match=expected) as exc:
        _poll_until_done(Client(), "test-owned-video", should_cancel=lambda: True)
    assert exc.value.code == "TELA_JOB_CANCELLED"
    assert "受管实例退出" in str(exc.value)


def test_tela_reconcile_keeps_identity_if_settling_lease_fails(api, monkeypatch):
    from shine.comfyops.models import ResourceLease
    from shine.comfyops.scheduler import ResourceScheduler
    from shine.tela import managed_server as module

    _, factory, settings = api
    scheduler = ResourceScheduler()
    owner = "tela:test-late-store"
    with factory.begin() as db:
        lease_id = scheduler.enqueue(db, owner, 16384, True, 10).id
    with factory() as db:
        assert scheduler.admit(db, lease_id)
    record = {
        "job_name": "Local\\ShineTelaHandoff-" + "7" * 32,
        "pid": 76543, "birth": "test-renderer-birth", "port": 30428,
        "lease_id": lease_id, "lease_owner": owner,
    }
    module._write_runtime_state(settings.data_dir, record)
    monkeypatch.setattr(module, "_instance_facts", lambda *_: {
        "alive": False, "owned": False, "identity_known": True, "port_busy": False, "group_members": 0,
    })

    def fail_release(*_, **__):
        raise RuntimeError("isolated lease write failure")

    monkeypatch.setattr(ResourceScheduler, "release", fail_release)
    result = module.reconcile_tela_renderer(factory, settings.data_dir)
    assert result["state"] == "unverified" and not result["reconciled"]
    assert module._runtime_state_path(settings.data_dir).is_file()
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RECONCILE_REQUIRED"

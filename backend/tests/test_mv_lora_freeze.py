"""MV choices are frozen only once by start, not reinterpreted by replay or the GPU worker."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from shine.comfy.graph_compiler import MotionLoraSpec, StyleLoraSpec, compile_mv_ref2va_workflow
from shine.comfyops import loras
from shine.mv.api import MVSegmentInputBody, MVSettingsPatchBody
from shine.mv.models import MVProductionRun, MVProject, MVRenderJob
from shine.mv.service import update_mv_settings
from shine.mv.worker import run_mv_production_once
from tests.mv_closeout_support import FakeComfy, MVStudio, install_fake_renderer
from tests.test_h3_antipitfall_p2_motion_lora_and_offset import _write_safetensors
from tests.test_h3_low_vram_guard import _compiled_object_info

pytestmark = pytest.mark.integration


def _settings(studio, selection):
    with studio.factory.begin() as db:
        update_mv_settings(db, studio.pid, lora_selection=selection)


def _prepare(studio):
    root = studio.settings.comfyops_dir
    motion = _write_safetensors(root / "isolated-packages/h3-motion-repair-v2/Motion_Repair_V2.safetensors")
    style = _write_safetensors(root / "models/loras" / loras.REALISM_LORA_FILENAME, payload_seed=b"ab")
    with studio.factory.begin() as db:
        registered = loras.sync_discovered_loras(db, studio.settings)
        assert len(registered) == 1 and registered[0].id == loras.REALISM_LORA_ID
    return motion, {
        "motion_lora_preset": "motion_repair",
        "style_loras": [{"lora_id": loras.REALISM_LORA_ID, "sha256": hashlib.sha256(style.read_bytes()).hexdigest(),
                         "strength_model": 0.3, "trigger_word": "filmstill"}],
    }


def _keys(studio):
    return [seg["segment_key"] for seg in studio.overview()["timeline"]["segments"]]


def _get(studio, job_id):
    with studio.factory() as db:
        return db.get(MVRenderJob, job_id)


def test_mv_lora_old_hash_and_no_resolution_for_defaults(tmp_path: Path, monkeypatch):
    studio = MVStudio(tmp_path)
    ov = studio.arrange()
    first = _keys(studio)[0]
    monkeypatch.setattr("shine.mv.service.project_h3_motion_loras", lambda *a, **kw: pytest.fail("unselected"))
    res = studio.start(keys=[first])
    job = _get(studio, res["job_ids"][0])
    old_payload = {
        "project_id": studio.pid, "timeline_revision_id": ov["timeline"]["id"], "master_sha256": ov["master"]["sha256"],
        "scope_kind": "segments", "segment_keys": [first], "seed_override": None,
    }
    with studio.factory() as db:
        run = db.get(MVProductionRun, res["run_id"])
        assert run.request_sha256 == hashlib.sha256(
            json.dumps(old_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    assert "frozen_loras" not in job.production_facts_json
    assert "lora_selection" not in job.production_facts_json
    assert job.audio_lock_mode == "latent_mask"
    assert job.driving_audio_sha256
    assert job.production_facts_json["source_master_sha256"] == ov["master"]["sha256"]
    assert job.prompt_sha256 == hashlib.sha256(job.prompt_text.encode("utf-8")).hexdigest()
    assert "filmstill" not in job.prompt_text
    with pytest.raises(ValidationError):
        MVSettingsPatchBody(lora_selection={"motion_lora_preset": "untrusted"})
    with pytest.raises(ValidationError):
        MVSegmentInputBody(start_sample=0, end_sample=20, lora_selection={"motion_loras": [{"sha256": "b" * 64}]})


def test_mv_missing_motion_freezes_native_fallback_and_replay_does_not_rediscover(tmp_path: Path):
    studio = MVStudio(tmp_path)
    studio.arrange()
    _settings(studio, {"motion_lora_preset": "motion_repair"})
    first = _keys(studio)[0]
    run = studio.start(keys=[first], idempotency_key="fallback")
    job = _get(studio, run["job_ids"][0])
    decision = job.production_facts_json["frozen_loras"]["motion_lora_resolution"]
    assert decision["fallback_reason"] and decision["motion_loras"] == []
    _prepare(studio)
    replay = studio.start(keys=[first], idempotency_key="fallback")
    assert replay["reused"] and replay["job_ids"] == run["job_ids"]
    assert _get(studio, run["job_ids"][0]).production_facts_json == job.production_facts_json


def test_mv_segment_override_inheritance_retry_and_scope(tmp_path: Path, monkeypatch):
    studio = MVStudio(tmp_path)
    motion_path, choice = _prepare(studio)
    k1, k2, k3 = _keys(studio)
    _settings(studio, choice)
    ov = studio.arrange(**{
        k2: {"lora_selection": {"motion_lora_preset": "none"}},
        k3: {"lora_selection": {"motion_lora_preset": "none", "style_loras": []}},
    })
    res = studio.start(idempotency_key="repeat")
    a, b, c = [_get(studio, uid) for uid in res["job_ids"]]
    decision = a.production_facts_json["frozen_loras"]["motion_lora_resolution"]
    assert decision["motion_loras"][0]["intent"] == "motion_repair"
    assert not b.production_facts_json["frozen_loras"]["motion_lora_resolution"]["motion_loras"]
    assert b.production_facts_json["frozen_loras"]["style_loras"][0]["strength_model"] == 0.3
    assert "frozen_loras" not in c.production_facts_json and "filmstill" not in c.prompt_text
    assert "filmstill" in a.prompt_text.split("overall_soundscape:")[0]
    assert a.prompt_text.count("filmstill") == 1 and "filmstill" not in a.production_facts_json["prompt_text"]
    assert b.continuity_source_job_id == a.id and b.trim_start_frame > 0
    assert ov["timeline"]["id"] == studio.overview()["timeline"]["id"]
    with studio.factory() as db:
        snap = db.get(MVProject, studio.pid).style_snapshot_json
        assert list(snap["frozen_loras_by_segment"]) == [k1, k2]
        asset = loras.sync_discovered_loras(db, studio.settings)[0]
        with pytest.raises(loras.StyleLoraError, match="MV"):
            loras._ensure_lora_not_in_use(db, asset)
    motion_path.unlink()
    monkeypatch.setattr("shine.mv.service.project_h3_motion_loras", lambda *a, **kw: pytest.fail("rerouted"))
    assert studio.start(idempotency_key="repeat")["reused"]
    _settings(studio, {"motion_lora_preset": "none"})
    with pytest.raises(HTTPException) as conflict:
        studio.start(idempotency_key="repeat")
    assert conflict.value.detail["code"] == "MV_IDEMPOTENCY_KEY_REUSED"


def test_mv_lora_edit_only_supersedes_target_and_keeps_legacy_selection(tmp_path: Path):
    studio = MVStudio(tmp_path)
    _, choice = _prepare(studio)
    k1, k2, k3 = _keys(studio)
    studio.arrange(**{k2: {"continuity_mode": "independent"}, k3: {"continuity_mode": "independent"}})
    studio.shoot()
    before = studio.overview()
    studio.save(**{k2: {"lora_selection": choice}})
    current = studio.overview()["timeline"]["segments"]
    assert [s["selection"]["status"] for s in current] == ["current", "superseded", "current"]
    assert "本段动作与风格 LoRA" in current[1]["selection"]["changed_facts"]
    assert [s["start_sample"] for s in current] == [s["start_sample"] for s in before["timeline"]["segments"]]
    studio.save(**{k1: {"prompt_text": "Another angle."}})
    assert studio.overview()["timeline"]["segments"][1]["lora_selection"]["motion_lora_preset"] == "motion_repair"
    studio.save(**{k2: {"lora_selection": None}})
    assert studio.overview()["timeline"]["segments"][1]["selection"]["status"] == "current"


@pytest.mark.parametrize("changed", [False, True])
def test_mv_worker_uses_frozen_styles_and_motion_verifies_files_before_submit(tmp_path, monkeypatch, changed):
    studio = MVStudio(tmp_path, comfy=True)
    motion_file, choice = _prepare(studio)
    studio.arrange()
    _settings(studio, choice)
    run = studio.start(keys=[_keys(studio)[0]])
    frozen = _get(studio, run["job_ids"][0]).production_facts_json["frozen_loras"]
    style = StyleLoraSpec(**frozen["style_loras"][0])
    motion = MotionLoraSpec(**frozen["motion_lora_resolution"]["motion_loras"][0])
    _settings(studio, {})
    monkeypatch.setattr("shine.comfyops.loras.resolve_h3_motion_loras", lambda *a, **kw: pytest.fail("rerouted"))
    monkeypatch.setattr(loras, "sync_discovered_loras", lambda *a, **kw: pytest.fail("rediscovered"))
    if changed:
        _write_safetensors(motion_file, payload_seed=b"cc")
    client = FakeComfy(tmp_path / "cache")
    install_fake_renderer(monkeypatch, client)
    graph = compile_mv_ref2va_workflow(image_count=1, style_loras=(style,), motion_loras=(motion,)).graph
    info = _compiled_object_info(graph)
    info["LoraLoaderModelOnly"]["input"]["required"]["lora_name"] = [[style.lora_name, motion.lora_name]]
    monkeypatch.setattr(client, "object_info", lambda: info)
    run_mv_production_once(studio.factory, "lora-worker", settings=studio.settings)
    job = _get(studio, run["job_ids"][0])
    assert {item["status"] for item in studio.leases()} == {"RELEASED"}
    if changed:
        assert job.failure_code == "LORA_HASH_MISMATCH", (job.failure_code, job.failure_detail)
        assert client.queue_calls == 0
    else:
        assert job.status == "PASSED", (job.failure_code, job.failure_detail)
        assert client.queue_calls == 1
        submitted = client.submissions[0].graph
        actual = [n["inputs"] for n in submitted.values() if n["class_type"] == "LoraLoaderModelOnly"]
        assert [(n["lora_name"], n["strength_model"]) for n in actual] == [
            (style.lora_name, style.strength_model), (motion.lora_name, motion.strength_model),
        ]
        assert job.prompt_graph_sha256 and job.workflow_recipe_sha256

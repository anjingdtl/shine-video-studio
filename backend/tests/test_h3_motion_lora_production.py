import json
from dataclasses import replace

import pytest

from shine.comfy.client import ComfyUIClient
from shine.comfy.graph_compiler import (
    MOTION_LORA_NODE_IDS,
    compile_ref2va_workflow,
    low_vram_attention_form_of_graph,
)
from shine.comfyops.loras import StyleLoraError, verify_frozen_motion_loras
from shine.models import Job, Shot
from shine.schemas import RenderRequest
from shine.strategy import DEFAULT_STRATEGY
from shine.worker import run_one
from tests.conftest import create_job, create_project, create_referenced_shot, freeze_style
from tests.test_h3_antipitfall_p2_motion_lora_and_offset import _write_safetensors
from tests.test_h3_low_vram_guard import _compiled_object_info, _MainlineFakeComfyServer

pytestmark = pytest.mark.integration


def test_regular_ref2va_freezes_motion_lora_choice_and_worker_does_not_reroute(api, monkeypatch):
    client, factory, settings = api
    project = create_project(client)
    style = freeze_style(client, project)
    output = {"width": 672, "height": 384, "fps": 24}

    def queue():
        shot = create_referenced_shot(client, project, style["id"], duration=5)
        with factory.begin() as db:
            row = db.get(Shot, shot["id"])
            row.spec = {**row.spec, "camera": {"move": "orbit_360"}}
        job = create_job(client, project, shot["id"], provider="comfyui", output=output)
        with factory() as db:
            return job["id"], RenderRequest.model_validate(db.get(Job, job["id"]).request)

    earlier_id, earlier = queue()
    assert "motion_loras" not in earlier.model_dump(mode="json")
    graph_args = dict(image_count=1, accelerator_id=DEFAULT_STRATEGY.accelerator_id, low_vram_attention=False)
    native = compile_ref2va_workflow(**graph_args)
    assert earlier.workflow_profile_hash == native.graph_sha256

    caption = "smooth orbital tracking with stable horizon"
    path = _write_safetensors(
        settings.comfyops_dir / "models/loras/minimax_h3_flf2v_lora_v1.safetensors",
        metadata={"ss_tag_frequency": json.dumps({caption: 12})},
    )
    job_id, request = queue()
    (lora,) = request.motion_loras
    assert lora.lora_name == path.name and lora.intent == "orbit_360"
    assert lora.trigger_word == caption and caption not in request.compiled_prompt
    assert request.compiled_prompt_sections["non_diegetic_music"] == "N/A"
    graph = compile_ref2va_workflow(**graph_args, motion_loras=request.motion_loras)
    assert request.workflow_profile_hash == graph.graph_sha256 != native.graph_sha256
    assert low_vram_attention_form_of_graph(
        graph.graph_sha256, image_count=1, accelerator_id=DEFAULT_STRATEGY.accelerator_id,
        motion_loras=request.motion_loras,
    ) is False

    with factory.begin() as db:
        db.get(Job, earlier_id).paused = True
    object_info = _compiled_object_info(graph.graph)
    object_info["LoraLoaderModelOnly"]["input"]["required"]["lora_name"] = [[path.name]]
    monkeypatch.setattr(ComfyUIClient, "object_info", lambda _: object_info)
    server = _MainlineFakeComfyServer(["value_error", "value_error"]).start()
    try:
        offline = replace(settings, render_provider="comfyui", offline_simulation=True)
        run_one(factory, worker_id="frozen-motion-test", settings=offline,
                comfy_client=ComfyUIClient(server.base_url, timeout_s=2))
        assert server.prompt_count == 1
        actual = server.submitted_prompts[0]["prompt"]
        assert actual[MOTION_LORA_NODE_IDS[0]]["inputs"]["lora_name"] == path.name
        node, inputs, field = graph.parameter_map["positive_prompt"].split(".")
        assert f"{caption}\n\noverall_soundscape:\n" in actual[node][inputs][field]

        with factory.begin() as db:
            db.get(Job, earlier_id).paused = False
        assert run_one(factory, worker_id="frozen-native-test", settings=offline,
                       comfy_client=ComfyUIClient(server.base_url, timeout_s=2)) == earlier_id
        assert server.prompt_count == 2
        assert MOTION_LORA_NODE_IDS[0] not in server.submitted_prompts[1]["prompt"]
    finally:
        server.stop()

    # A replaced file cannot complete a request that already froze the old bytes.
    _write_safetensors(path, payload_seed=b"\x21\x22")
    with factory() as db, pytest.raises(StyleLoraError) as exc:
        verify_frozen_motion_loras(db, settings, request.motion_loras, object_info=object_info)
    assert exc.value.code == "LORA_HASH_MISMATCH"


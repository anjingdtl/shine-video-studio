"""Stage C: the producer writes the appearance brief for one requirement.

The material path calls the producer itself instead of borrowing the film
dispatcher: a material brief is written before the Style Bible is frozen and
it has nothing to do with the H3 rule pack.  These tests drive that narrow
call, its single permitted correction and the failures that must be named
rather than retried.
"""

from __future__ import annotations

import copy
import json

import pytest
from sqlalchemy import select

from shine.api_common import llm_gateway
from shine.comfy.workflow import graph_hash
from shine.comfyops.models import (
    PLAN_PURPOSE_ASSET_PREPARATION,
    AssetRequirement,
    PreProductionPlan,
)
from shine.foundation.material_prompt_reparser import (
    MaterialPromptEvidenceBundle,
    ReparsedMaterialPrompt,
    validate_reparsed_prompt,
)
from shine.llm.base import LLMFormatError, LLMTimeout
from shine.llm.gateway import LLMGateway
from shine.materialprep import brief, image_prompts
from shine.materialprep.models import MaterialItem, MaterialRun
from shine.models import AgentArtifact, AgentTaskRecord, ProjectDocument, Shot
from tests.conftest import PNG

BRIEF_ANSWER = {
    "schema_version": "1.0",
    "appearance": "a man in his thirties with short black hair, wearing a long dark wool coat",
    "must_keep": ["1930s cut"],
    "avoid": ["modern sports watch"],
    "questions": [],
}


def _project(client) -> str:
    return client.post("/api/v1/projects", json={"title": "雾港"}).json()["id"]


def _route(client, *, kind: str = "mock", base_url: str = "") -> str:
    body = {"name": f"producer-{kind}", "kind": kind, "model": "producer"}
    if base_url:
        body["base_url"] = base_url
    profile = client.post("/api/v1/provider-profiles", json=body)
    assert profile.status_code == 201, profile.text
    route = client.put(
        "/api/v1/agent-routes",
        json={"role": "producer", "provider_profile_id": profile.json()["id"]},
    )
    assert route.status_code == 200, route.text
    return profile.json()["id"]


def _responder(monkeypatch, handler) -> list:
    """Route the Worker gateway to a test responder and record the calls."""
    calls: list = []

    def responder(messages, schema):
        calls.append(messages)
        return handler(len(calls))

    def factory(secrets):
        return LLMGateway(secrets, mock_responder=responder)

    monkeypatch.setattr(brief, "LLMGateway", factory)
    return calls


def _item(db, project_id: str, *, description: str = "三十岁上下，长风衣。"):
    document = ProjectDocument(project_id=project_id, filename="script.txt", content_type="text/plain",
                               sha256=graph_hash({"text": description}), source_format="txt", text=description)
    db.add(document)
    db.flush()
    plan_payload = {
        "purpose": PLAN_PURPOSE_ASSET_PREPARATION,
        "document_id": document.id,
        "script_hash": document.sha256,
        "request_hash": "rq",
        "scene_preparations": [
            {
                "schema_version": "1.0",
                "scene_key": "S1",
                "summary": "林知远在雨夜的码头等待。",
                "locked_facts": ["时代：1930年代"],
                "requirements": [],
                "questions": [],
            }
        ],
        "requirements": [],
        "visual_direction": None,
        "confirmation": {"confirmation_id": "c" * 64, "confirmation_hash": "d" * 64},
        "manifest": None,
    }
    plan = PreProductionPlan(
        project_id=project_id,
        payload=plan_payload,
        sha256=graph_hash(plan_payload),
        status="CONFIRMED",
        purpose=PLAN_PURPOSE_ASSET_PREPARATION,
    )
    db.add(plan)
    db.flush()
    requirement_payload = {
        "family": "character",
        "entity_id": "林知远",
        "description": description,
        "critical": True,
        "strategy": "generate",
        "scene_keys": ["S1"],
        "brief_note": "风衣要旧",
    }
    requirement = AssetRequirement(
        project_id=project_id,
        plan_id=plan.id,
        payload=requirement_payload,
        sha256=graph_hash(requirement_payload),
        status="CONFIRMED",
    )
    db.add(requirement)
    db.flush()
    run_payload = {"kind": "production", "rights_id": "r", "requirement_ids": [requirement.id]}
    run = MaterialRun(
        project_id=project_id,
        plan_id=plan.id,
        confirmation_id="c" * 64,
        confirmation_hash="d" * 64,
        idempotency_key="k",
        request_hash="rq",
        mode="real",
        status="QUEUED",
        payload=run_payload,
        sha256=graph_hash(run_payload),
    )
    db.add(run)
    db.flush()
    item_payload = {
        "family": "character",
        "entity_id": "林知远",
        "visual_direction": {"era": "1930s"},
        "seed": 1,
        "kind": "production",
    }
    item = MaterialItem(
        run_id=run.id,
        project_id=project_id,
        requirement_id=requirement.id,
        generation_revision=1,
        status="QUEUED",
        payload=item_payload,
        sha256=graph_hash(item_payload),
    )
    db.add(item)
    db.flush()
    db.commit()
    return item


def test_deep_reparse_reads_script_and_shot_corrects_gender_and_reuses_saved_brief(api, monkeypatch):
    client, factory, settings = api
    project_id = _project(client)
    profile_id = _route(client)
    with factory.begin() as db:
        item = _item(db, project_id, description="女真将领，42岁，宋金时期，毛领铁甲。")
        item_id, version, req_id = item.id, item.state_version, item.requirement_id
    with factory.begin() as db:
        requirement = db.get(AssetRequirement, req_id)
        document_id = db.get(PreProductionPlan, requirement.plan_id).payload["document_id"]
        shot = Shot(project_id=project_id, name="城门", spec={"visual_description": "披着深棕毛领的女真将领。"})
        db.add(shot)
        db.flush()
        requirement.payload = {**requirement.payload, "used_shot_ids": [shot.id]}
        script_task = AgentTaskRecord(
            project_id=project_id, role_id="scriptwriter", input_hash="i" * 64,
            asset_manifest_hash="a" * 64, rulepack_id="fixture", rulepack_hash="r" * 64,
            model_profile_id=profile_id, model_id="producer", status="SUCCEEDED",
        )
        db.add(script_task)
        db.flush()
        db.add(AgentArtifact(
            project_id=project_id, kind="FourStageSceneScript", schema_version="1.0", sha256="s" * 64,
            producer_role="scriptwriter", input_revision_ids=[], source_task_id=script_task.id,
            payload_json={"section_id": "section-1", "scene_key": "S1", "title": "关门",
                          "text": "林知远停在城门前，细密铁札以深棕皮绳相连。",
                          "source_refs": {"volume_document_id": document_id}},
        ))
    request_payloads = []
    answer = {
        "appearance_en": "A 42-year-old male Jurchen general in laced iron armor with a dark brown fur collar.",
        "subject_mode": "single", "gender_and_age_lock": "42-year-old male Jurchen general",
        "era_and_costume_lock": "Song-Jin period iron lamellar armor with a dark brown fur collar",
        "evidence_citations": ["requirement", "scene-script:section-1", f"shot:{shot.id}"],
    }

    def respond(messages, _schema):
        request_payloads.append(json.JSONDecoder().raw_decode(messages[-1].content)[0])
        if len(request_payloads) == 1:
            return {**answer, "appearance_en": "A 42-year-old female Jurchen general."}
        return answer

    client.app.dependency_overrides[llm_gateway] = (
        lambda: LLMGateway(brief.SecretStore(settings.data_dir / "secrets"), mock_responder=respond)
    )
    headers = {"X-Shine-Local-Action": "1"}
    compile_endpoint = f"/api/v1/projects/{project_id}/material-preparation/compile-prompts"
    compiled = client.post(compile_endpoint, headers=headers, json={"requirement_ids": [req_id]})
    assert compiled.status_code == 200, compiled.text
    assert compiled.json()["items"][0]["status"] == "compiled", compiled.text
    assert len(request_payloads) == 2
    assert "深棕皮绳" in str(request_payloads[0]["script_excerpts"])
    assert "深棕毛领" in str(request_payloads[0]["storyboard_excerpts"])
    assert request_payloads[1]["schema_errors"][0]["field"] == "appearance_en"
    assert "male" in request_payloads[1]["schema_errors"][0]["message"]

    reused = client.post(compile_endpoint, headers=headers, json={})
    assert reused.json()["items"][0]["status"] == "reused"
    monkeypatch.setattr(brief, "LLMGateway", lambda *_: pytest.fail("Worker repeated the producer call"))
    worker = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)
    assert worker["reused"] and worker["ready"]
    assert {"female", "modern wristwatch"} <= set(worker["brief"]["avoid"])
    preview_endpoint = f"/api/v1/projects/{project_id}/director/materials/requirements/{req_id}/prompt"
    preview = client.get(preview_endpoint).json()
    assert "male Jurchen general" in preview["prompt"]
    assert preview["reparser_meta"]["subject_mode"] == "single"
    manual = "A personally reviewed male general in iron armor."
    edited = client.put(preview_endpoint, headers=headers, json={"prompt": manual, "negative_prompt": ""})
    assert edited.status_code == 200
    locked = client.post(compile_endpoint, headers=headers, json={})
    assert locked.json()["items"][0]["status"] == "manual_locked"
    assert client.get(preview_endpoint).json()["prompt"] == manual
    assert len(request_payloads) == 2


def test_reparsed_complex_prop_requires_one_complete_unheld_object():
    from pydantic import ValidationError

    bundle = MaterialPromptEvidenceBundle(
        project={"title": "Seal"}, family="prop", world_and_era="宋金时期",
        requirement={"name": "铜印", "description": "青铜方印上方铆接一只短柱状乌木柄。"},
    )
    parsed = ReparsedMaterialPrompt(
        appearance_en="A square bronze seal with a short upright ebony grip riveted to the center of the top face.",
        subject_mode="single", era_and_costume_lock="Song-Jin bronze casting with a period ebony grip",
        prop_structure_lock="Short ebony cylinder standing upright on the square cast bronze face, joined by a rivet.",
        must_keep_en=["square bronze face", "centered cylindrical ebony grip", "riveted join"],
        evidence_citations=["requirement", "world"],
    )
    result = validate_reparsed_prompt(bundle, parsed)
    assert {"hands", "multiple states", "modern wristwatch"} <= set(result.avoid_en)
    invalid = ("A bronze seal held by a hand.", "A seal shown in multiple states.", "青铜印", "Masterpiece seal")
    for appearance in invalid:
        with pytest.raises(ValidationError, match="appearance_en"):
            validate_reparsed_prompt(bundle, parsed.model_copy(update={"appearance_en": appearance}))


def test_the_producer_writes_the_brief_and_the_item_carries_it(api, monkeypatch):
    client, factory, settings = api
    project_id = _project(client)
    _route(client)
    calls = _responder(monkeypatch, lambda _n: copy.deepcopy(BRIEF_ANSWER))
    with factory() as db:
        item = _item(db, project_id)
        item_id, version = item.id, item.state_version

    result = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)

    assert result["ready"] is True
    assert result["brief"]["appearance"] == BRIEF_ANSWER["appearance"]
    assert len(calls) == 1
    with factory() as db:
        row = db.get(MaterialItem, item_id)
        assert row.status == "BRIEF_READY"
        assert row.payload["brief"]["appearance"] == BRIEF_ANSWER["appearance"]
        assert row.brief_artifact_id
        artifacts = db.scalars(
            select(AgentArtifact).where(AgentArtifact.kind == "MaterialImageBrief")
        ).all()
        assert len(artifacts) == 1
        assert artifacts[0].producer_role == "producer"
        tasks = db.scalars(
            select(AgentTaskRecord).where(AgentTaskRecord.role_id == "producer")
        ).all()
        assert len(tasks) == 1
        assert tasks[0].status == "SUCCEEDED"
        assert tasks[0].trace["tool"] == "material_image_brief"


def test_a_refrozen_style_invalidates_the_stale_brief(api, monkeypatch):
    """brief 绑定事实身份：同事实复用（不买第二份答案），重冻后旧 brief 是历史。"""
    from shine.models import StyleVersion, utcnow
    client, factory, settings = api
    project_id = _project(client)
    _route(client)
    calls = _responder(monkeypatch, lambda _n: copy.deepcopy(BRIEF_ANSWER))
    with factory() as db:
        item = _item(db, project_id)
        item_id, version = item.id, item.state_version

    first = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)
    assert first["ready"] is True
    assert len(calls) == 1
    with factory() as db:
        row = db.get(MaterialItem, item_id)
        version = row.state_version
        old_basis = row.payload["brief_basis"]

    again = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)
    assert again["reused"] is True
    assert len(calls) == 1

    with factory.begin() as db:
        db.add(StyleVersion(
            project_id=project_id, version=1, snapshot={"film_type": "animation"},
            sha256="f" * 64, approved_by="local-user", frozen_at=utcnow(),
        ))
    with factory() as db:
        version = db.get(MaterialItem, item_id).state_version
    third = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)
    assert third["ready"] is True
    assert len(calls) == 2
    # 新 brief 的上下文必须带上动画媒介句，旧 brief 保留为历史产物。
    assert any("cel-shaded" in (m.content or "") for m in calls[1])
    with factory() as db:
        row = db.get(MaterialItem, item_id)
        assert row.payload["brief_basis"] != old_basis
        artifacts = db.scalars(
            select(AgentArtifact).where(AgentArtifact.kind == "MaterialImageBrief")
        ).all()
        assert len(artifacts) == 2


def test_requirement_upload_binds_master_and_validates_format_before_reuse(api):
    client, factory, _ = api
    project_id = _project(client)
    with factory() as db:
        item = _item(db, project_id)
        requirement = db.get(AssetRequirement, item.requirement_id)
        requirement_id, requirement_hash = requirement.id, requirement.sha256
    path = f"/api/v1/projects/{project_id}/material-preparation/requirements/{requirement_id}/upload"
    action = {"x-shine-local-action": "1"}
    data = {"expected_requirement_hash": requirement_hash}
    first = client.post(path, headers=action, data=data, files={"file": ("test.png", PNG, "image/png")})
    assert first.status_code == 201, first.text
    asset = first.json()
    assert asset["approved"] and asset["locked"]
    replay = client.post(path, headers=action, data=data, files={"file": ("test.png", PNG, "image/png")})
    assert replay.status_code == 201 and replay.json()["id"] == asset["id"]
    wrong = client.post(path, headers=action, data=data, files={"file": ("test.jpg", PNG, "image/jpeg")})
    assert wrong.status_code == 415
    assert wrong.json()["detail"] == "File extension does not match the image signature"
    with factory() as db:
        requirement = db.get(AssetRequirement, requirement_id)
        assert requirement.payload["bound_asset_id"] == asset["id"]
        assert requirement.payload["bound_asset_sha256"] == asset["sha256"]


@pytest.mark.parametrize("transport_validates", [False, True])
def test_a_schema_error_earns_exactly_one_correction(api, monkeypatch, transport_validates):
    """One targeted correction, never a loop."""
    client, factory, settings = api
    project_id = _project(client)
    _route(client)

    def handler(call_number):
        if call_number == 1:
            if transport_validates:
                raise LLMFormatError("Schema mismatch", details={
                    "status": 200, "path": "appearance", "validator": "minLength",
                })
            return {"schema_version": "1.0", "appearance": ""}
        return copy.deepcopy(BRIEF_ANSWER)

    calls = _responder(monkeypatch, handler)
    with factory() as db:
        item = _item(db, project_id)
        item_id, version = item.id, item.state_version

    result = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)

    assert result["ready"] is True
    assert len(calls) == 2
    # The correction carries the broken field, the validator and the task.
    correction = calls[1][1].content
    assert "schema_errors" in correction
    assert "appearance" in correction
    assert "validator" in correction
    with factory() as db:
        tasks = db.scalars(
            select(AgentTaskRecord).where(AgentTaskRecord.role_id == "producer")
        ).all()
        assert tasks[0].trace["correction_count"] == 1


def test_overlong_appearance_gets_one_length_correction_then_keeps_complete_sentences(api, monkeypatch):
    client, factory, settings = api
    project_id = _project(client)
    _route(client)
    sentence = "He wears a dark wool coat with a weathered brass clasp."
    appearance = " ".join([sentence] * 40)
    calls = _responder(monkeypatch, lambda _n: {**BRIEF_ANSWER, "appearance": appearance})
    with factory() as db:
        item = _item(db, project_id)
        item_id, version = item.id, item.state_version

    result = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)

    assert result["ready"]
    assert len(calls) == 2
    correction, _ = json.JSONDecoder().raw_decode(calls[1][1].content)
    assert correction["schema_errors"] == [{
        "field": "appearance", "type": "string_too_long",
        "actual_length": len(appearance), "max_length": 1600,
    }]
    shortened = result["brief"]["appearance"]
    assert len(shortened) <= 1600 < len(shortened) + len(sentence) + 1
    assert shortened.endswith(sentence)
    with factory() as db:
        task = db.scalar(select(AgentTaskRecord).where(AgentTaskRecord.role_id == "producer"))
        assert task.trace["appearance_truncated"] is True
        assert task.trace["appearance_original_length"] == len(appearance)


def test_a_second_schema_failure_is_refused_by_name(api, monkeypatch):
    client, factory, settings = api
    project_id = _project(client)
    _route(client)
    calls = _responder(monkeypatch, lambda _n: {"schema_version": "1.0"})
    with factory() as db:
        item = _item(db, project_id)
        item_id, version = item.id, item.state_version

    result = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)

    assert result["ready"] is False
    assert result["code"] == "SCHEMA_VALIDATION_FAILED"
    assert len(calls) == 2, "the correction is attempted exactly once"
    with factory() as db:
        row = db.get(MaterialItem, item_id)
        assert row.status == "FAILED"
        assert row.error_code == "SCHEMA_VALIDATION_FAILED"


def test_an_over_budget_request_is_refused_before_any_model_call(api, monkeypatch):
    client, factory, settings = api
    project_id = _project(client)
    _route(client)
    calls = _responder(monkeypatch, lambda _n: copy.deepcopy(BRIEF_ANSWER))
    with factory() as db:
        # The budget baseline is a 1M-context reasoning model, so "over budget"
        # now means genuinely more than a million tokens rather than a few
        # thousand characters.
        item = _item(db, project_id, description="字" * 1_200_000)
        item_id, version = item.id, item.state_version

    result = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)

    assert result["ready"] is False
    assert result["code"] == "LLM_CONTEXT_BUDGET_EXCEEDED"
    assert calls == [], "an over-budget request never reaches the provider"


def test_a_remote_provider_is_refused_without_consent(api, monkeypatch):
    client, factory, settings = api
    project_id = _project(client)
    _route(client, kind="openai_compatible", base_url="https://api.example.com/v1")
    calls = _responder(monkeypatch, lambda _n: copy.deepcopy(BRIEF_ANSWER))
    with factory() as db:
        item = _item(db, project_id)
        item_id, version = item.id, item.state_version

    result = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)

    assert result["ready"] is False
    assert result["code"] == "REMOTE_AGENT_CONSENT_REQUIRED"
    assert calls == [], "script text is never sent to a remote provider"


def test_an_unknown_external_outcome_is_never_replayed(api, monkeypatch):
    client, factory, settings = api
    project_id = _project(client)
    _route(client)

    def handler(_n):
        raise LLMTimeout("no answer", details={"external_outcome": "UNKNOWN"})

    calls = _responder(monkeypatch, handler)
    with factory() as db:
        item = _item(db, project_id)
        item_id, version = item.id, item.state_version

    result = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)

    assert result["ready"] is False
    assert result["status"] == "NEEDS_REVIEW"
    assert len(calls) == 1, "an unknown outcome is never answered a second time"
    with factory() as db:
        row = db.get(MaterialItem, item_id)
        assert row.status == "NEEDS_REVIEW"
        tasks = db.scalars(
            select(AgentTaskRecord).where(AgentTaskRecord.role_id == "producer")
        ).all()
        assert tasks[0].status == "NEEDS_REVIEW"
        assert tasks[0].trace["external_outcome"] == "UNKNOWN"
        assert tasks[0].trace["automatic_replay"] is False


def test_the_chinese_script_name_does_not_break_the_prompt():
    """A Chinese name is a source identity, not prompt prose."""
    from shine.materialprep.contracts import MaterialImageBrief

    answer = MaterialImageBrief.model_validate(BRIEF_ANSWER)
    composed = image_prompts.compose("character", answer, requirement_name="林知远")
    assert "林知远" not in composed.prompt
    assert composed.subject_omitted == "not_prompt_language"
    assert composed.as_evidence()["subject_omitted"] == "not_prompt_language"
    latin = image_prompts.compose("character", answer, requirement_name="Lin Zhiyuan")
    # v3 carries the Latin name as the opening of the subject sentence instead
    # of a "subject:" label, which the provider reads as literal text.
    assert "Lin Zhiyuan," in latin.prompt
    assert latin.subject_omitted is None


def _orphan_brief_task(db, item, *, phase):
    row = AgentTaskRecord(
        project_id=item.project_id,
        role_id=brief.BRIEF_ROLE,
        input_hash="h" * 64,
        style_version_id=None,
        asset_manifest_hash="h" * 64,
        rulepack_id=brief.RULEPACK_ID,
        rulepack_hash="x",
        model_profile_id="p",
        model_id="m",
        schema_version="1.0",
        status="RUNNING",
        trace={"tool": "material_image_brief", "phase": phase,
               "requirement_id": item.requirement_id, "item_id": item.id},
    )
    db.add(row)
    db.flush()
    return row


def test_a_brief_row_left_by_a_lost_worker_stops_locking_the_model_configuration(api):
    """An orphan brief row must not count as a live task for its profile.

    The row is written inside the owning item's own execution, so a worker
    killed in between leaves it RUNNING forever.  It then counted as a live
    task for its provider profile and locked the text model configuration for
    good.  The phase decides what the orphan means.
    """
    client, factory, _settings = api
    project_id = _project(client)
    with factory() as db:
        item = _item(db, project_id)
        item_id = item.id
    with factory.begin() as db:
        item = db.get(MaterialItem, item_id)
        item.status = "CANDIDATE_READY"  # the item moved on; the row did not
        never_sent = _orphan_brief_task(db, item, phase="WAITING_RESOURCE")
        uncertain = _orphan_brief_task(db, item, phase="WAITING_PROVIDER")

    closed = brief.reconcile_orphan_brief_tasks(factory)

    assert closed == 2
    with factory() as db:
        released = db.get(AgentTaskRecord, never_sent.id)
        assert released.status == "REJECTED"
        assert released.trace["external_outcome"] == "NOT_SENT"
        assert released.trace["reconciliation"]["outcome"] == "NOT_SENT_PROVEN"
        review = db.get(AgentTaskRecord, uncertain.id)
        assert review.status == "NEEDS_REVIEW"
        assert review.trace["external_outcome"] == "UNKNOWN"
        assert review.trace["reconciliation"]["outcome"] == "UNCONFIRMABLE"


def test_a_brief_row_whose_item_is_still_running_is_left_alone(api):
    """A live item owns its brief row; the reconciliation must not close it."""
    client, factory, _settings = api
    project_id = _project(client)
    with factory() as db:
        item = _item(db, project_id)
        item_id = item.id
    with factory.begin() as db:
        item = db.get(MaterialItem, item_id)
        item.status = "BRIEF_RUNNING"
        alive = _orphan_brief_task(db, item, phase="WAITING_PROVIDER")

    assert brief.reconcile_orphan_brief_tasks(factory) == 0
    with factory() as db:
        assert db.get(AgentTaskRecord, alive.id).status == "RUNNING"


def test_validation_batch_reuses_builtin_brief_without_remote_consent(api, monkeypatch):
    """本地能力验证样例自带固定 brief，不得因远端文本授权缺失报 REMOTE_AGENT_CONSENT_REQUIRED。"""
    from shine.materialprep import service

    client, factory, settings = api
    project_id = _project(client)
    _route(client, kind="openai_compatible", base_url="https://api.example.com/v1")
    calls = _responder(monkeypatch, lambda _n: copy.deepcopy(BRIEF_ANSWER))
    with factory() as db:
        batch = service.create_validation_batch(
            db, project_id, families=["character"], idempotency_key="val-no-consent", rights_id=None)
    item_id = batch["items"][0]
    with factory() as db:
        version = db.get(MaterialItem, item_id).state_version

    result = brief.ensure_brief(factory, settings, item_id, "worker-1", version=version)
    assert result["ready"] is True
    assert result["reused"] is True
    assert calls == []

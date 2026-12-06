"""Regression tests for surfacing rulebook refusal details during dispatch and series creation."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select

from shine.comfyops.production_series import _record_item_creation_failure
from shine.h3.rulebook import H3RulebookRegistry
from shine.models import AuditEvent, ProductionSeries, ProductionSeriesItem, ProjectRuleLock
from shine.production.models import (
    ProductionRun,
    ProductionRunBatch,
    ProductionRunEpisode,
    ProductionRunEvent,
)
from shine.production.runner import run_blockers
from tests.conftest import (
    PNG,
    approve_lock,
    create_project,
    create_shot,
    freeze_style,
    register_workflow_profile,
    upload_asset,
)
from tests.test_director_long_form import (
    LOCAL,
    _advance,
    _confirm_package,
    _plan_and_package,
)


def _rule_studio(client, factory, beats: list[str], *, lock_rulepack: bool = True) -> dict:
    project_id = create_project(client, "Rule Visibility Studio")
    style = freeze_style(client, project_id)
    subject = upload_asset(client, project_id, content=PNG + b"-subject-rule", filename="hero.png")
    approve_lock(client, subject["id"])
    created = []
    for index, beat in enumerate(beats):
        created.append(
            create_shot(
                client,
                project_id,
                style["id"],
                title=f"Shot {index + 1}",
                beat=beat,
                asset_ids=[subject["id"]],
                bindings=[{"asset_id": subject["id"], "use_as": "subject", "role": "CHAR_A", "ordinal": 0}],
            )
        )
    profile = register_workflow_profile(client, mode="Ref2VA")
    if lock_rulepack:
        with factory.begin() as db:
            H3RulebookRegistry().lock(db, project_id)
    return {"project": project_id, "style": style, "shots": created, "profile": profile, "subject": subject}


def test_rulebook_refusal_surfaces_rule_id_and_evidence_in_batch_dispatch(api):
    """官方规则包拒绝建任务时，运行阻塞与 BATCH_BLOCKED 事件必须保留规则 ID、字段、证据与整改建议。"""
    client, factory, settings = api
    studio = _rule_studio(client, factory, beats=["雨巷暖灯下撑伞前行"])
    project_id = studio["project"]

    _plan, package = _plan_and_package(client, studio, target_seconds=60, batch_limit=1)
    _confirm_package(client, package["id"])

    created = client.post(
        f"/api/v1/projects/{project_id}/production-runs",
        json={"package_id": package["id"]},
        headers=LOCAL,
    )
    assert created.status_code == 201, created.text
    run_id = created.json()["id"]

    _advance(factory, settings, run_id)

    with factory() as db:
        run = db.get(ProductionRun, run_id)
        batch = db.scalar(select(ProductionRunBatch).where(ProductionRunBatch.run_id == run_id))
        event = db.scalar(
            select(ProductionRunEvent)
            .where(ProductionRunEvent.run_id == run_id, ProductionRunEvent.kind == "BATCH_BLOCKED")
            .order_by(ProductionRunEvent.id.desc())
            .limit(1)
        )
        assert run is not None and run.status == "NEEDS_REVIEW"
        assert batch is not None and batch.status == "BLOCKED"
        assert batch.failure_code == "BATCH_DISPATCH_REFUSED"
        assert db.scalars(
            select(ProductionSeries).where(ProductionSeries.project_id == project_id)
        ).all() == []
        assert event is not None
        assert "H3_ENGLISH" in event.message
        payload = event.payload or {}
        assert payload.get("code") == "H3_ENGLISH"
        assert payload.get("detail")
        violations = payload.get("violations") or []
        assert violations and violations[0]["rule_id"] == "H3_ENGLISH"
        assert violations[0]["affected_field"] == "compiled_prompt"
        assert "CJK" in violations[0]["evidence"]
        assert violations[0]["remediation"]

    detail = client.get(f"/api/v1/production-runs/{run_id}").json()
    blockers = detail.get("blockers") or []
    assert len(blockers) == 1
    blocker = blockers[0]
    assert blocker["code"] == "H3_ENGLISH"
    assert "H3_ENGLISH" in blocker["message"]
    assert "compiled_prompt" in blocker["message"]
    assert blocker["next_step"] and "维护人员" not in blocker["next_step"]
    assert blocker.get("violations")
    assert blocker["violations"][0]["rule_id"] == "H3_ENGLISH"
    assert blocker["violations"][0]["affected_field"] == "compiled_prompt"
    assert blocker["violations"][0]["evidence"]
    assert blocker["violations"][0]["remediation"]


def test_series_item_job_blocked_records_rule_report_message_and_details(api):
    """制作序列后续镜头遇到规则包 422 时，SERIES_ITEM_JOB_BLOCKED 审计与运行阻塞不得丢弃规则报告。"""
    client, factory, settings = api
    studio = _rule_studio(
        client,
        factory,
        beats=[
            "A detective walks through a rain-soaked alley under warm streetlamps",
            "The detective pauses by a wooden doorway in misty evening light",
        ],
    )
    project_id = studio["project"]
    shot2_id = studio["shots"][1]["id"]

    _plan, package = _plan_and_package(client, studio, target_seconds=60, batch_limit=2)
    _confirm_package(client, package["id"])
    created = client.post(
        f"/api/v1/projects/{project_id}/production-runs",
        json={"package_id": package["id"]},
        headers=LOCAL,
    )
    assert created.status_code == 201, created.text
    run_id = created.json()["id"]
    _advance(factory, settings, run_id)

    rule_report = {
        "rulepack_id": "minimax-h3-official-v1",
        "rulepack_hash": "a" * 64,
        "passed": False,
        "violations": [
            {
                "rule_id": "H3_ENGLISH",
                "origin": "OFFICIAL_H3",
                "severity": "error",
                "source_path": "docs/h3/SKILL.md",
                "locator": "Output Rules",
                "affected_field": "compiled_prompt",
                "evidence": "CJK found outside dialogue or quoted visible text (雨巷暖灯下)",
                "remediation": (
                    "Describe visuals in English; preserve spoken words "
                    "and visible text in their original language."
                ),
                "rulepack_id": "minimax-h3-official-v1",
            }
        ],
        "warnings": [],
    }

    with factory.begin() as db:
        batch = db.scalar(select(ProductionRunBatch).where(ProductionRunBatch.run_id == run_id))
        assert batch is not None and batch.series_id
        series = db.get(ProductionSeries, batch.series_id)
        assert series is not None
        series.status = "RUNNING"
        series.worker_id = "worker-test"
        item2 = db.scalar(
            select(ProductionSeriesItem)
            .where(ProductionSeriesItem.series_id == series.id, ProductionSeriesItem.shot_id == shot2_id)
        )
        assert item2 is not None and item2.job_id is None

        updated = _record_item_creation_failure(
            db,
            series.id,
            item2.id,
            "worker-test",
            HTTPException(status_code=422, detail=rule_report),
        )
        assert updated is not None
        assert item2.status == "BLOCKED"
        assert item2.failure_code == "H3_ENGLISH"
        db.flush()

        audit = db.scalar(
            select(AuditEvent)
            .where(
                AuditEvent.entity_type == "production_series_item",
                AuditEvent.entity_id == item2.id,
                AuditEvent.event_type == "SERIES_ITEM_JOB_BLOCKED",
            )
            .order_by(AuditEvent.id.desc())
            .limit(1)
        )
        assert audit is not None
        payload = audit.payload or {}
        assert payload.get("code") == "H3_ENGLISH"
        assert isinstance(payload.get("message"), str) and "H3_ENGLISH" in payload["message"]
        details = payload.get("details") or {}
        assert details.get("violations") and details["violations"][0]["rule_id"] == "H3_ENGLISH"

        # Verify run_blockers surfaces the series item's rule violation cleanly.
        batch.status = "BLOCKED"
        batch.failure_code = "H3_ENGLISH"
        run = db.get(ProductionRun, run_id)
        assert run is not None
        run.status = "NEEDS_REVIEW"
        for ep in db.scalars(select(ProductionRunEpisode).where(ProductionRunEpisode.run_id == run_id)).all():
            ep.status = "BLOCKED"
            ep.blocker_code = "H3_ENGLISH"
        db.flush()
        blockers = run_blockers(db, run)
        assert len(blockers) == 1
        assert blockers[0]["code"] == "H3_ENGLISH"
        assert "H3_ENGLISH" in blockers[0]["message"]
        assert "维护人员" not in blockers[0]["next_step"]
        assert blockers[0].get("violations")
        assert blockers[0]["violations"][0]["affected_field"] == "compiled_prompt"


def test_compile_preview_validates_rulebook_without_locking_project(api):
    """未锁定规则包时，镜头编译预览也走同一规则裁决并返回违规字段与整改提示，且不偷偷建规则锁。"""
    client, factory, _settings = api
    studio = _rule_studio(client, factory, beats=["雨巷暖灯下撑伞前行"], lock_rulepack=False)
    project_id = studio["project"]
    shot_id = studio["shots"][0]["id"]

    res = client.post(f"/api/v1/shots/{shot_id}/compile")
    assert res.status_code == 200, res.text
    body = res.json()
    rv = body.get("rule_validation")
    assert rv is not None
    assert rv["passed"] is False
    assert rv["rulepack_locked"] is False
    assert rv["violations"] and rv["violations"][0]["rule_id"] == "H3_ENGLISH"
    assert rv["violations"][0]["affected_field"] == "compiled_prompt"
    assert "雨巷暖灯下" in rv["violations"][0]["evidence"]
    assert rv["violations"][0]["remediation"]
    assert rv.get("next_step")
    assert any("H3_ENGLISH" in w for w in body.get("warnings") or [])

    with factory() as db:
        assert db.get(ProjectRuleLock, project_id) is None


def test_compile_preview_reports_pass_and_keeps_job_enforcement_intact(api):
    """合规镜头预览通过；已锁规则包的违规镜头预览只提示 200，建任务仍由原裁决口 422 拒绝。"""
    client, factory, _settings = api
    studio_ok = _rule_studio(
        client,
        factory,
        beats=["A watchmaker adjusts a brass clock under warm lamplight."],
        lock_rulepack=False,
    )
    ok_res = client.post(f"/api/v1/shots/{studio_ok['shots'][0]['id']}/compile")
    assert ok_res.status_code == 200, ok_res.text
    ok_rv = ok_res.json()["rule_validation"]
    assert ok_rv["passed"] is True
    assert ok_rv["rulepack_locked"] is False
    assert ok_rv["violations"] == []
    with factory() as db:
        assert db.get(ProjectRuleLock, studio_ok["project"]) is None

    studio_locked = _rule_studio(client, factory, beats=["雨巷暖灯下撑伞前行"], lock_rulepack=True)
    locked_shot_id = studio_locked["shots"][0]["id"]
    preview_res = client.post(f"/api/v1/shots/{locked_shot_id}/compile")
    assert preview_res.status_code == 200, preview_res.text
    locked_rv = preview_res.json()["rule_validation"]
    assert locked_rv["passed"] is False
    assert locked_rv["rulepack_locked"] is True
    assert locked_rv["violations"][0]["rule_id"] == "H3_ENGLISH"

    job_res = client.post(
        f"/api/v1/projects/{studio_locked['project']}/jobs",
        json={"shot_id": locked_shot_id, "provider": "mock"},
    )
    assert job_res.status_code == 422, job_res.text
    assert job_res.json()["detail"]["violations"][0]["rule_id"] == "H3_ENGLISH"

"""Deleting a work: one verdict, one executor, one release path.

These tests pin the three things the feature promises:

* the verdict names what stops a work and never lets an in-flight one through;
* the executor removes every row of the work and only its own files;
* a preview is the real deletion rolled back, so the machine is untouched.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from tests.conftest import create_project

pytestmark = pytest.mark.integration

HASH = "0" * 64
LOCAL = {"x-shine-local-action": "1"}
DELETE = "/api/v1/platform/projects/delete"
PREVIEW = "/api/v1/platform/projects/deletion-preview"
RELEASE_LOCKS = "/api/v1/platform/projects/release-locks"


def _preview(client, *project_ids):
    response = client.post(PREVIEW, json={"project_ids": list(project_ids)}, headers=LOCAL)
    assert response.status_code == 200, response.text
    return response.json()


def _delete(client, *project_ids):
    response = client.post(DELETE, json={"project_ids": list(project_ids)}, headers=LOCAL)
    assert response.status_code == 200, response.text
    return response.json()


def _release_locks(client, *project_ids):
    response = client.post(RELEASE_LOCKS, json={"project_ids": list(project_ids)}, headers=LOCAL)
    assert response.status_code == 200, response.text
    return response.json()


def _codes(report):
    return [blocker["code"] for blocker in report["blockers"]]


def _lock_codes(report):
    return [lock["code"] for lock in report.get("locks_to_release", [])]


def _rows_naming(db, project_id, *, skip=frozenset()):
    """How many rows of every table with a ``project_id`` column still name the work."""
    from shine.db import Base

    found = {}
    for name, table in sorted(Base.metadata.tables.items()):
        if "project_id" not in table.c or name in skip:
            continue
        count = db.scalar(select(func.count()).select_from(table).where(table.c.project_id == project_id))
        if count:
            found[name] = count
    return found


def _write(root: Path, relative: str, content: bytes = b"abc") -> str:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return relative


def _folder(db, project_id) -> str:
    from shine.media.output_layout import project_folder_name
    from shine.models import Project

    return project_folder_name(db, db.get(Project, project_id))


# ---------------------------------------------------------------------------
# a work that has used every part of the workbench


def _populate(db, project_id: str, *, material: str, take: str) -> dict:
    """Give the work one settled row in every table that can name it.

    Nothing here is in flight: jobs are queued or passed, tasks succeeded, the
    series never started.  A row that would stop a deletion belongs in the test
    that is about that reason.
    """
    from shine.asset_center.models import LibraryAsset, LibraryProjectLink, LibraryRights, LibraryVersion
    from shine.comfyops.models import (
        AssetRequirement,
        CandidateAsset,
        InstallationAttempt,
        InstallationPlan,
        PreProductionPlan,
        RightsRecord,
        VoiceProfile,
        VoiceRender,
    )
    from shine.director.models import (
        DirectorEpisodePlan,
        DirectorPackageEpisode,
        DirectorPackageVersion,
        ShotPromptRevision,
        ShotSubtitle,
    )
    from shine.literary.models import (
        LiteraryUnit,
        LLMCallAttempt,
        StoryMemoryFact,
        StoryMemoryRevision,
        StoryMemorySnapshot,
    )
    from shine.materialprep.models import MaterialImageAttempt, MaterialItem, MaterialRun
    from shine.media.delivery_models import DeliveryAcceptance, DeliveryOrder
    from shine.models import (
        AgentArtifact,
        AgentTaskRecord,
        AppSetting,
        Asset,
        AuditEvent,
        ExternalJobReconciliation,
        Job,
        JobAttempt,
        JobDependency,
        MaterialTextConsent,
        MediaArtifact,
        ProductionSeries,
        ProductionSeriesItem,
        ProjectDocument,
        ProjectRuleLock,
        ProjectTerminology,
        ProjectWorkflow,
        QCReport,
        QualityGate,
        RelayUpscaleItem,
        RepairRecord,
        RulePack,
        Shot,
        ShotAssetBinding,
        StyleVersion,
        SubtitleTrack,
        WorkflowProfile,
        utcnow,
    )
    from shine.production.models import (
        ProductionRun,
        ProductionRunBatch,
        ProductionRunEpisode,
        ProductionRunEvent,
    )
    from shine.support.models import (
        CopilotMemory,
        CopilotMemoryVector,
        SupportAction,
        SupportDelegation,
        SupportMessage,
        SupportReport,
        SupportSession,
    )

    ids: dict[str, str] = {}

    def add(key, row):
        db.add(row)
        db.flush()
        ids[key] = row.id
        return row

    add("rule_pack", RulePack(id=f"rules-{project_id}", manifest={}, sha256=HASH))
    db.add(ProjectWorkflow(project_id=project_id, workflow_kind="director7", selection_revision=1))
    ids["document"] = add("document", ProjectDocument(
        project_id=project_id, filename="剧本.txt", content_type="text/plain", sha256=HASH,
        source_format="txt")).id
    ids["style"] = add("style", StyleVersion(
        project_id=project_id, version=1, snapshot={}, sha256=HASH, approved_by="test")).id
    ids["shot"] = add("shot", Shot(project_id=project_id, name="镜头 1", spec={})).id
    ids["asset"] = add("asset", Asset(
        project_id=project_id, filename="a.png", kind="image", content_type="image/png", sha256=HASH,
        storage_path=material, byte_size=3)).id
    add("binding", ShotAssetBinding(shot_id=ids["shot"], asset_id=ids["asset"], use_as="picture"))
    db.add(ProjectTerminology(project_id=project_id, revision=1, terms=[], sha256=HASH, created_by="test"))
    db.add(SubtitleTrack(project_id=project_id, revision=1, cues=[], sha256=HASH, created_by="test"))
    db.add(ShotPromptRevision(
        project_id=project_id, shot_id=ids["shot"], shot_revision=1, revision=1, mode="Ref2VA",
        prompt="{}", prompt_sha256=HASH, manifest_sha256=HASH))
    db.add(ShotSubtitle(project_id=project_id, shot_id=ids["shot"], episode_id="ep", sha256=HASH))
    db.add(MaterialTextConsent(
        id=f"consent-{project_id}", project_id=project_id, document_id=ids["document"],
        document_sha256=HASH, role="material", provider_fingerprint="fp"))
    db.add(ProjectRuleLock(project_id=project_id, rulepack_id=ids["rule_pack"], rulepack_hash=HASH))

    ids["voice"] = add("voice", VoiceProfile(
        project_id=project_id, sha256=HASH, status="FROZEN")).id
    db.add(VoiceRender(voice_id=ids["voice"], project_id=project_id, sha256=HASH, status="READY"))
    ids["task"] = add("task", AgentTaskRecord(
        project_id=project_id, role_id="outline", input_hash=HASH, asset_manifest_hash=HASH,
        rulepack_id=ids["rule_pack"], rulepack_hash=HASH, model_profile_id="profile", model_id="model",
        status="SUCCEEDED", trace={})).id
    ids["artifact_row"] = add("artifact_row", AgentArtifact(
        project_id=project_id, kind="outline", payload_json={}, sha256=HASH, producer_role="outline",
        source_task_id=ids["task"])).id
    ids["plan"] = add("plan", PreProductionPlan(
        project_id=project_id, sha256=HASH, status="CONFIRMED")).id
    ids["requirement"] = add("requirement", AssetRequirement(
        plan_id=ids["plan"], project_id=project_id, sha256=HASH, status="ready")).id
    ids["material_run"] = add("material_run", MaterialRun(
        project_id=project_id, plan_id=ids["plan"], confirmation_id="confirm", confirmation_hash=HASH,
        idempotency_key=f"material-{project_id}", request_hash=HASH, mode="real", status="COMPLETED",
        sha256=HASH)).id
    ids["material_item"] = add("material_item", MaterialItem(
        run_id=ids["material_run"], project_id=project_id, requirement_id=ids["requirement"],
        brief_artifact_id=ids["artifact_row"], status="CANDIDATE_READY", sha256=HASH)).id
    add("material_attempt", MaterialImageAttempt(
        item_id=ids["material_item"], run_id=ids["material_run"], project_id=project_id,
        status="SUCCEEDED", sha256=HASH))
    db.add(CandidateAsset(
        project_id=project_id, sha256=HASH, status="ready", formal_asset_id=ids["asset"]))
    db.add(RightsRecord(project_id=project_id, sha256=HASH, status="active", payload={}))

    ids["job"] = add("job", Job(
        project_id=project_id, shot_id=ids["shot"], shot_revision=1, style_version_id=ids["style"],
        request={}, idempotency_key=f"job-{project_id}")).id
    ids["attempt"] = add("attempt", JobAttempt(
        job_id=ids["job"], attempt_no=1, request_fingerprint=HASH, status="SUCCEEDED",
        lease_owner="worker", lease_expires_at=utcnow() + timedelta(hours=1))).id
    db.add(JobDependency(parent_job_id=ids["job"], child_job_id=ids["job"]))
    db.add(QualityGate(job_id=ids["job"], gate_name="technical", status="passed"))
    db.add(QCReport(job_id=ids["job"], attempt_id=ids["attempt"], result="passed", report={}))
    db.add(RepairRecord(job_id=ids["job"], action="rerender", root_cause="blur", outcome="pending"))
    db.add(ExternalJobReconciliation(job_id=ids["job"], action="lookup", result="not_found"))
    ids["take"] = add("take", MediaArtifact(
        project_id=project_id, job_id=ids["job"], artifact_kind="video", storage_path=take,
        sha256=HASH, byte_size=3, content_type="video/mp4")).id
    db.add(DeliveryAcceptance(
        project_id=project_id, artifact_id=ids["take"], decision="accepted", actor="test",
        artifact_sha256=HASH, request_id=f"accept-{project_id}"))
    db.add(RelayUpscaleItem(project_id=project_id, job_id=ids["job"], source_sha256=HASH))
    ids["series"] = add("series", ProductionSeries(project_id=project_id)).id
    db.add(ProductionSeriesItem(series_id=ids["series"], shot_id=ids["shot"], position=0))
    ids["order"] = add("order", DeliveryOrder(project_id=project_id, series_id=ids["series"])).id
    db.add(AppSetting(key=f"assembly-selection:{ids['series']}", value={"shot": "job"}))

    ids["episode_plan"] = add("episode_plan", DirectorEpisodePlan(
        project_id=project_id, version=1, target_seconds=60, payload={}, sha256=HASH)).id
    ids["package"] = add("package", DirectorPackageVersion(
        project_id=project_id, revision=1, manifest={}, scope_digest=HASH, manifest_sha256=HASH,
        policy_hash=HASH, episode_plan_id=ids["episode_plan"])).id
    db.add(DirectorPackageEpisode(
        package_id=ids["package"], project_id=project_id, episode_id="ep", position=0, manifest={},
        manifest_sha256=HASH))
    ids["run"] = add("run", ProductionRun(
        project_id=project_id, package_id=ids["package"], package_revision=1, manifest_sha256=HASH,
        scope_digest=HASH, policy_hash=HASH, idempotency_key=f"run-{project_id}", request_hash=HASH)).id
    ids["run_episode"] = add("run_episode", ProductionRunEpisode(
        run_id=ids["run"], project_id=project_id, episode_id="ep", position=0, manifest_sha256=HASH)).id
    db.add(ProductionRunBatch(
        run_id=ids["run"], episode_row_id=ids["run_episode"], episode_id="ep", batch_key="batch",
        input_digest=HASH))
    db.add(ProductionRunEvent(run_id=ids["run"], project_id=project_id, kind="info"))

    db.add(LiteraryUnit(project_id=project_id, kind="scene"))
    ids["fact"] = add("fact", StoryMemoryFact(
        project_id=project_id, kind="character", statement="someone")).id
    db.add(StoryMemoryRevision(project_id=project_id, fact_id=ids["fact"], action="add"))
    db.add(StoryMemorySnapshot(project_id=project_id, sha256=HASH))
    db.add(LLMCallAttempt(
        project_id=project_id, unit_id="unit", role="outline", request_fingerprint=HASH,
        status="FINISHED", external_outcome="RESPONSE_RECEIVED"))
    ids["memory"] = add("memory", CopilotMemory(
        scope="PROJECT", project_id=project_id, content="a note", content_hash=HASH)).id
    db.add(CopilotMemoryVector(
        memory_id=ids["memory"], content_revision=1, content_hash=HASH, provider="test", dim=1,
        vector=b"\x00"))

    ids["install_plan"] = add("install_plan", InstallationPlan(
        project_id=project_id, sha256=HASH, status="STOPPED")).id
    ids["install_attempt"] = add("install_attempt", InstallationAttempt(
        plan_id=ids["install_plan"], sha256=HASH, status="STOPPED")).id
    db.add(WorkflowProfile(project_id=project_id, name=f"profile-{project_id}", mode="Ref2VA",
                           graph={}, graph_sha256=HASH))

    ids["rights"] = add("rights", LibraryRights(
        source_type="manual", license_kind="own", scope="*", recorded_actor="test")).id
    ids["library_asset"] = add("library_asset", LibraryAsset(
        title="素材", kind="image", category="scene", created_by="test")).id
    ids["library_version"] = add("library_version", LibraryVersion(
        library_asset_id=ids["library_asset"], ordinal=1, filename="lib.png", kind="image",
        content_type="image/png", content_sha256=HASH, storage_path="素材中心/图片/lib.png", byte_size=3,
        source_mode="upload", rights_id=ids["rights"], created_by="test")).id
    db.add(LibraryProjectLink(
        project_id=project_id, library_asset_id=ids["library_asset"],
        library_version_id=ids["library_version"], project_asset_id=ids["asset"], role="reference",
        usage_scope="shot", rights_snapshot_hash=HASH, idempotency_key=f"link-{project_id}",
        created_by="test"))

    ids["session"] = add("session", SupportSession(
        project_id=project_id, expires_at=utcnow() + timedelta(days=1))).id
    db.add(SupportMessage(session_id=ids["session"], role="user"))
    db.add(SupportDelegation(session_id=ids["session"], authorization_key=f"auth-{project_id}",
                             status="SUCCEEDED"))
    db.add(SupportAction(
        project_id=project_id, kind="explain", request_key=f"key-{project_id}",
        request_identity=f"identity-{project_id}", preview_hash=HASH, snapshot_revision=1))
    db.add(SupportReport(
        project_id=project_id, kind="diagnosis", title="t", filename="f.md", path="support-reports/f.md",
        sha256=HASH, fingerprint="fp"))
    db.add(AuditEvent(
        project_id=project_id, actor="test", event_type="T", entity_type="project", entity_id=project_id))
    db.commit()
    return ids


# ---------------------------------------------------------------------------
# the executor: rows


def test_an_empty_work_is_deleted_and_keeps_its_audit_trail(api):
    client, factory, _settings = api
    gone, kept = create_project(client, "要删的"), create_project(client, "留下的")

    report = _delete(client, gone)

    assert [row["project_id"] for row in report["deleted"]] == [gone]
    assert report["deleted"][0]["files_deleted"] == 0
    assert report["refused"] == []
    with factory() as db:
        from shine.models import AuditEvent, Project

        assert db.get(Project, gone) is None
        assert db.get(Project, kept) is not None
        assert _rows_naming(db, gone) == {"audit_events": 2}
        events = db.scalars(select(AuditEvent).where(
            AuditEvent.project_id == gone, AuditEvent.event_type == "PROJECT_DELETED")).all()
        assert len(events) == 1
        assert events[0].actor == "local-user"
        assert events[0].payload["workflow_kind"] == "director7"


def test_deleting_a_work_removes_every_row_that_named_it(api):
    client, factory, settings = api
    root = settings.data_dir
    project_id = create_project(client, "用过的作品")
    other = create_project(client, "另一部")
    with factory() as db:
        folder = _folder(db, project_id)
        other_folder = _folder(db, other)
        ids = _populate(
            db, project_id,
            material=_write(root, f"{folder}/素材/用过的作品_素材_a.png"),
            take=_write(root, f"{folder}/视频/current/用过的作品_视频_1镜.mp4"),
        )
        _populate(db, other, material=_write(root, f"{other_folder}/素材/另一部_素材_a.png"),
                  take=_write(root, f"{other_folder}/视频/另一部_视频.mp4"))

    report = _delete(client, project_id)

    assert report["deleted"][0]["files_deleted"] == 2
    assert report["refused"] == []
    with factory() as db:
        from shine.asset_center.models import LibraryVersion
        from shine.models import AppSetting, Project

        # Nothing anywhere in the ledger names the work any more, except the
        # rows that are a ledger by design (checked by the next test).
        assert _rows_naming(db, project_id, skip=frozenset({
            "audit_events", "support_sessions", "support_actions", "support_reports",
            "installation_plans",
        })) == {}
        assert db.get(Project, project_id) is None
        # The work's own "which take is adopted" selection went with it.
        assert db.get(AppSetting, f"assembly-selection:{ids['series']}") is None
        # The other work lost nothing - not a row, not a file.
        kept = _rows_naming(db, other, skip=frozenset({
            "audit_events", "support_sessions", "support_actions", "support_reports",
            "installation_plans",
        }))
        assert {"assets", "jobs", "production_series", "shots", "media_artifacts"} <= set(kept)
        assert (root / f"{other_folder}/素材/另一部_素材_a.png").is_file()
        assert (root / f"{other_folder}/视频/另一部_视频.mp4").is_file()
        # A global version the work linked to belongs to the material centre, not to the work.
        assert db.get(LibraryVersion, ids["library_version"]) is not None


def test_the_ledger_rows_survive_and_the_machine_record_is_detached(api):
    client, factory, _settings = api
    project_id = create_project(client, "有台账的作品")
    with factory() as db:
        ids = _populate(db, project_id, material="x/素材/x.png", take="x/视频/x.mp4")

    _delete(client, project_id)

    with factory() as db:
        from shine.comfyops.models import InstallationAttempt, InstallationPlan
        from shine.support.models import CopilotMemory, SupportMessage

        # A ledger is never rewritten: it keeps naming a work that is gone.
        # Three audit rows: PROJECT_CREATED, the test's own and PROJECT_DELETED.
        assert _rows_naming(db, project_id) == {
            "audit_events": 3,
            "support_sessions": 1, "support_actions": 1, "support_reports": 1,
        }
        # An installation plan only remembered who asked; it is machine-level now.
        plan = db.get(InstallationPlan, ids["install_plan"])
        assert plan is not None and plan.project_id is None
        assert db.get(InstallationAttempt, ids["install_attempt"]) is not None
        # Project-scoped memory went with the work, as its design says.
        assert db.get(CopilotMemory, ids["memory"]) is None
        assert db.scalar(select(func.count()).select_from(SupportMessage)) == 1


def test_every_table_that_can_name_a_work_has_exactly_one_fate():
    """A new table with a project column must be classified before it ships."""
    from shine.db import Base
    from shine.project_deletion import (
        _DETACHED_WITH_PROJECT_ID,
        _EXPLICIT_DELETE_ORDER,
        _KEPT_WITH_PROJECT_ID,
    )

    explicit = {model.__tablename__ for model in _EXPLICIT_DELETE_ORDER}
    unclassified = []
    for name, table in sorted(Base.metadata.tables.items()):
        if "project_id" not in table.c:
            continue
        keys = list(table.c.project_id.foreign_keys)
        cascades = bool(keys) and keys[0].ondelete == "CASCADE"
        if cascades or name in explicit or name in _KEPT_WITH_PROJECT_ID or name in _DETACHED_WITH_PROJECT_ID:
            continue
        unclassified.append(name)
    assert not unclassified, f"these tables name a work but nobody decided how they follow it: {unclassified}"
    # One fate per table: the lists may not overlap.
    assert not explicit & _KEPT_WITH_PROJECT_ID
    assert not explicit & _DETACHED_WITH_PROJECT_ID
    assert len(explicit) == len(_EXPLICIT_DELETE_ORDER)


# ---------------------------------------------------------------------------
# the verdict


def _shot_job(db, project_id, **job_values) -> str:
    """One job on one shot of the work, as a render request leaves it."""
    from shine.models import Job, Shot, StyleVersion

    style = StyleVersion(project_id=project_id, version=1, snapshot={}, sha256=HASH, approved_by="test")
    shot = Shot(project_id=project_id, name="镜头 1", spec={})
    db.add_all([style, shot])
    db.flush()
    job = Job(project_id=project_id, shot_id=shot.id, shot_revision=1, style_version_id=style.id,
              request={}, idempotency_key=f"job-{project_id}", **job_values)
    db.add(job)
    db.commit()
    return job.id


def _task(db, project_id, status, trace):
    from shine.models import AgentTaskRecord

    db.add(AgentTaskRecord(
        project_id=project_id, role_id="outline", input_hash=HASH, asset_manifest_hash=HASH,
        rulepack_id="rules", rulepack_hash=HASH, model_profile_id="profile", model_id="model",
        status=status, trace=trace))
    db.commit()


def _running_series(db, project_id, job_id):
    from shine.models import Job, ProductionSeries, ProductionSeriesItem

    job = db.get(Job, job_id)
    series = ProductionSeries(project_id=project_id, provider="comfyui")
    db.add(series)
    db.flush()
    db.add(ProductionSeriesItem(series_id=series.id, shot_id=job.shot_id, position=0, job_id=job_id,
                                status="QUEUED"))
    db.commit()
    return series


def _package(db, project_id):
    from shine.director.models import DirectorPackageVersion

    package = DirectorPackageVersion(project_id=project_id, revision=1, manifest={}, scope_digest=HASH,
                                     manifest_sha256=HASH, policy_hash=HASH)
    db.add(package)
    db.flush()
    return package


def _whole_film_run(db, project_id, _job_id):
    from shine.production.models import ProductionRun

    db.add(ProductionRun(project_id=project_id, package_id=_package(db, project_id).id, package_revision=1,
                         manifest_sha256=HASH, scope_digest=HASH, policy_hash=HASH,
                         idempotency_key=f"run-{project_id}", request_hash=HASH, status="RUNNING"))
    db.commit()


def _material_item(db, project_id, _job_id):
    from shine.comfyops.models import PreProductionPlan
    from shine.materialprep.models import MaterialItem, MaterialRun

    plan = PreProductionPlan(project_id=project_id, sha256=HASH, status="CONFIRMED")
    db.add(plan)
    db.flush()
    run = MaterialRun(project_id=project_id, plan_id=plan.id, confirmation_id="c", confirmation_hash=HASH,
                      idempotency_key=f"material-{project_id}", request_hash=HASH, mode="real",
                      status="RUNNING", sha256=HASH)
    db.add(run)
    db.flush()
    db.add(MaterialItem(run_id=run.id, project_id=project_id, status="RUNNING", sha256=HASH))
    db.commit()


def _assembling_delivery(db, project_id, _job_id):
    from shine.media.delivery_models import DeliveryOrder

    db.add(DeliveryOrder(project_id=project_id, status="ASSEMBLING"))
    db.commit()


def _relay_item(db, project_id, job_id):
    from shine.models import RelayUpscaleItem

    db.add(RelayUpscaleItem(project_id=project_id, job_id=job_id, source_sha256=HASH, status="RUNNING"))
    db.commit()


def _copilot_delegation(db, project_id, _job_id):
    from shine.models import utcnow
    from shine.support.models import SupportDelegation, SupportSession

    session = SupportSession(project_id=project_id, expires_at=utcnow() + timedelta(days=1))
    db.add(session)
    db.flush()
    db.add(SupportDelegation(session_id=session.id, authorization_key=f"auth-{project_id}"))
    db.commit()


def _open_model_call(db, project_id, _job_id):
    from shine.literary.models import LLMCallAttempt

    db.add(LLMCallAttempt(project_id=project_id, unit_id="unit", role="outline", request_fingerprint=HASH))
    db.commit()


def _unknown_attempt(db, project_id, job_id):
    from shine.models import JobAttempt, utcnow

    db.add(JobAttempt(job_id=job_id, attempt_no=1, request_fingerprint=HASH, status="FAILED",
                      lease_owner="worker", lease_expires_at=utcnow(), reconciliation_state="submission_unknown"))
    db.commit()


def test_a_rendering_work_lists_its_locks_and_can_be_deleted_directly(api):
    client, factory, _settings = api
    project_id = create_project(client, "正在出片")
    with factory() as db:
        _shot_job(db, project_id, status="RUNNING")

    preview = _preview(client, project_id)["items"][0]
    report = _delete(client, project_id)

    assert preview["deletable"] is True
    assert preview["blockers"] == []
    assert _lock_codes(preview) == ["JOB_IN_FLIGHT"]
    assert [row["project_id"] for row in report["deleted"]] == [project_id]
    assert report["refused"] == []
    with factory() as db:
        from shine.models import AuditEvent, Project

        assert db.get(Project, project_id) is None
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.event_type == "PROJECT_DELETED")) == 1


@pytest.mark.parametrize(("job_values", "code"), [
    ({"status": "NEEDS_REVIEW"}, "JOB_NEEDS_REVIEW"),
    ({"status": "FAILED", "provider_job_id": "external-1"}, "JOB_OUTCOME_UNKNOWN"),
])
def test_a_job_that_awaits_a_decision_is_reported_and_deleted_cleanly(api, job_values, code):
    client, factory, _settings = api
    project_id = create_project(client, "待核对")
    with factory() as db:
        _shot_job(db, project_id, **job_values)

    preview = _preview(client, project_id)["items"][0]
    assert preview["deletable"] is True
    assert _lock_codes(preview) == [code]
    report = _delete(client, project_id)
    assert [row["project_id"] for row in report["deleted"]] == [project_id]


@pytest.mark.parametrize(("make", "code"), [
    (_unknown_attempt, "JOB_OUTCOME_UNKNOWN"),
    (_whole_film_run, "RUN_IN_FLIGHT"),
    (_material_item, "MATERIAL_IN_FLIGHT"),
    (_assembling_delivery, "DELIVERY_IN_FLIGHT"),
    (_relay_item, "RELAY_IN_FLIGHT"),
    (_copilot_delegation, "COPILOT_DELEGATION_ACTIVE"),
    (_open_model_call, "LLM_CALL_IN_FLIGHT"),
])
def test_every_kind_of_work_lock_is_reported_and_released_on_deletion(api, make, code):
    client, factory, _settings = api
    project_id = create_project(client, "在途")
    with factory() as db:
        make(db, project_id, _shot_job(db, project_id, status="PASSED"))

    preview = _preview(client, project_id)["items"][0]
    assert preview["deletable"] is True
    assert _lock_codes(preview) == [code]
    report = _delete(client, project_id)
    assert [row["project_id"] for row in report["deleted"]] == [project_id]
    with factory() as db:
        from shine.models import Project

        assert db.get(Project, project_id) is None


@pytest.mark.parametrize(("status", "trace", "code"), [
    ("RUNNING", {}, "TEXT_TASK_IN_FLIGHT"),
    ("WAITING_EXECUTOR", {}, "TEXT_TASK_IN_FLIGHT"),
    ("NEEDS_REVIEW", {}, "TEXT_TASK_OUTCOME_UNKNOWN"),
    ("QUEUED", {}, "TEXT_TASK_QUEUED"),
    ("FAILED", {"external_outcome": "UNKNOWN"}, "TEXT_TASK_OUTCOME_UNKNOWN"),
    ("FAILED", {"external_outcome": "UNKNOWN", "reconciliation": {"outcome": "UNCONFIRMABLE"}},
     "TEXT_TASK_OUTCOME_UNKNOWN"),
    # The person was told the request is lost and must authorise a new one.
    ("FAILED", {"external_outcome": "UNKNOWN", "reconciliation": {"outcome": "UNKNOWN_REQUIRES_NEW_ATTEMPT"}}, None),
    # Paused tasks do not hold a live lock.
    ("PAUSED", {}, None),
])
def test_a_text_task_lock_is_classified_accurately_and_does_not_block_deletion(api, status, trace, code):
    client, factory, _settings = api
    project_id = create_project(client, "文本任务")
    with factory() as db:
        _task(db, project_id, status, trace)

    preview = _preview(client, project_id)["items"][0]
    assert preview["deletable"] is True
    assert _lock_codes(preview) == ([code] if code else [])
    report = _delete(client, project_id)
    assert [row["project_id"] for row in report["deleted"]] == [project_id]


def test_storage_migration_still_refuses_deletion(api, monkeypatch):
    client, factory, _settings = api
    project_id = create_project(client, "迁移期间")
    import shine.media.output_layout as layout

    monkeypatch.setattr(layout, "storage_migration_active", lambda db: True)

    assert _codes(_preview(client, project_id)["items"][0]) == ["STORAGE_MIGRATION_IN_PROGRESS"]
    assert _codes(_delete(client, project_id)["refused"][0]) == ["STORAGE_MIGRATION_IN_PROGRESS"]
    with factory() as db:
        from shine.models import Project

        assert db.get(Project, project_id) is not None


# ---------------------------------------------------------------------------
# the preview


def test_the_preview_is_the_real_deletion_rolled_back(api):
    client, factory, settings = api
    root = settings.data_dir
    project_id = create_project(client, "预览的作品")
    with factory() as db:
        folder = _folder(db, project_id)
        material = _write(root, f"{folder}/素材/预览的作品_素材_a.png", b"12345")
        take = _write(root, f"{folder}/视频/预览的作品_视频.mp4", b"12345678")
        ids = _populate(db, project_id, material=material, take=take)
        from shine.models import ProductionSeries

        series_status = db.get(ProductionSeries, ids["series"]).status
        rows_before = _rows_naming(db, project_id)

    result = _preview(client, project_id)

    item = result["items"][0]
    assert item["deletable"] is True and item["blockers"] == []
    assert item["workflow_kind"] == "director7"
    assert (item["file_count"], item["byte_size"]) == (2, 13)
    assert item["stacks_to_close"] == []
    assert (item["shared_file_count"], item["shared_byte_size"]) == (0, 0)
    assert result["totals"] == {
        "file_count": 2, "byte_size": 13, "shared_file_count": 0, "stacks_to_close": 0, "locks_to_release": 0}
    with factory() as db:
        from shine.models import AppSetting, AuditEvent, ProductionSeries, Project

        assert db.get(Project, project_id) is not None
        assert _rows_naming(db, project_id) == rows_before
        assert db.get(ProductionSeries, ids["series"]).status == series_status
        assert db.get(AppSetting, f"assembly-selection:{ids['series']}") is not None
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.event_type == "PROJECT_DELETED")) == 0
    assert (root / material).read_bytes() == b"12345"
    assert (root / take).is_file()


def test_the_preview_counts_material_centre_versions_that_came_from_the_work(api):
    client, factory, _settings = api
    project_id = create_project(client, "晋升过素材")
    with factory() as db:
        from shine.asset_center.models import LibraryVersion

        ids = _populate(db, project_id, material="x/素材/x.png", take="x/视频/x.mp4")
        version = db.get(LibraryVersion, ids["library_version"])
        version.provenance = {"source_project_id": project_id, "source_rights_id": "rights"}
        db.commit()

    assert _preview(client, project_id)["items"][0]["library_versions_sourced"] == 1


# ---------------------------------------------------------------------------
# files


def _asset(db, project_id, path, index):
    from shine.models import Asset

    db.add(Asset(project_id=project_id, filename=Path(path).name, kind="image", content_type="image/png",
                 sha256=f"{index:064x}", storage_path=path, byte_size=3))


def test_only_the_works_own_files_go(api):
    client, factory, settings = api
    root = settings.data_dir
    victim, neighbour = create_project(client, "要删的"), create_project(client, "邻居")
    with factory() as db:
        from shine.asset_center.models import LibraryMedia, LibraryRights

        victim_folder, neighbour_folder = _folder(db, victim), _folder(db, neighbour)
        own = _write(root, f"{victim_folder}/素材/独有.png")
        shared = _write(root, f"{neighbour_folder}/素材/共用.png")
        centre = _write(root, "素材中心/图片/共用.png")
        # The material centre owns its file through its own ledger row.
        rights = LibraryRights(source_type="manual", license_kind="own", scope="*", recorded_actor="test")
        db.add(rights)
        db.flush()
        db.add(LibraryMedia(
            kind="image", purpose="material", filename="共用.png", content_type="image/png", sha256=HASH,
            storage_path=centre, byte_size=3, rights_id=rights.id, created_by="test"))
        # The work names one file of its own, one it shares with its neighbour,
        # and one that belongs to the material centre.
        for index, (project_id, path) in enumerate(
                [(victim, own), (victim, shared), (victim, centre), (neighbour, shared)]):
            _asset(db, project_id, path, index)
        db.commit()

    report = _delete(client, victim)

    assert report["deleted"][0]["files_deleted"] == 1
    assert report["deleted"][0]["files_kept_shared"] == 2
    assert not (root / own).exists()
    assert not (root / victim_folder).exists()
    assert (root / shared).is_file()
    assert (root / centre).is_file()
    assert (root / neighbour_folder).is_dir()


def test_a_work_titled_like_a_machine_folder_takes_only_its_own_files(api):
    client, factory, settings = api
    root = settings.data_dir
    project_id = create_project(client, "comfyops")
    machine_file = _write(root, "comfyops/isolated-packages/real.bin", b"machine data")
    with factory() as db:
        folder = _folder(db, project_id)
        assert folder == "comfyops"
        own = _write(root, f"{folder}/素材/comfyops_素材_a.png")
        _asset(db, project_id, own, 0)
        db.commit()

    report = _delete(client, project_id)

    assert report["deleted"][0]["files_deleted"] == 1
    # The work's file and the folder that held it are gone; the machine data
    # that lives in the same top-level folder is untouched.
    assert not (root / own).exists()
    assert not (root / "comfyops" / "素材").exists()
    assert (root / "comfyops" / "isolated-packages").is_dir()
    assert (root / machine_file).read_bytes() == b"machine data"


def test_two_works_with_the_same_title_keep_their_own_folders(api):
    client, factory, settings = api
    root = settings.data_dir
    gone, kept = create_project(client, "同名"), create_project(client, "同名")
    with factory() as db:
        gone_folder, kept_folder = _folder(db, gone), _folder(db, kept)
        assert gone_folder != kept_folder
        gone_file = _write(root, f"{gone_folder}/素材/同名_素材_a.png")
        kept_file = _write(root, f"{kept_folder}/素材/同名_素材_a.png")
        _asset(db, gone, gone_file, 0)
        _asset(db, kept, kept_file, 0)
        db.commit()

    _delete(client, gone)

    assert not (root / gone_folder).exists()
    assert (root / kept_file).is_file()
    with factory() as db:
        # Known behaviour of the folder naming, recorded here: once the other
        # work is gone the survivor owns the plain title folder for what it
        # writes next.  Files it already wrote stay where their ledger row says.
        assert _folder(db, kept) == "同名"


# ---------------------------------------------------------------------------
# managed stacks


def _fake_renderer(monkeypatch, job_id, states):
    """Make the monitor report one renderer per listed state, in that order."""
    import shine.comfyops.renderer_release as module

    remaining = iter(states)
    monkeypatch.setattr(module, "describe_managed_processes", lambda db: [
        {"kind": "renderer", "id": "svc-1", "state": next(remaining), "job_id": job_id,
         "in_flight": False, "unresolved_outcome": False},
    ])


def _fake_release(monkeypatch, stopped):
    import shine.comfyops.renderer_release as module

    calls = []

    def release(session_factory, *, actor, reason, only=None):
        calls.append({"actor": actor, "reason": reason, "only": only})
        return {"stopped": [{"kind": "renderer", "id": "svc-1"}] * stopped, "refused": [], "released": []}

    monkeypatch.setattr(module, "release_managed_processes_guarded", release)
    return calls


def test_an_idle_renderer_of_the_work_is_closed_before_the_work_goes(api, monkeypatch):
    client, factory, _settings = api
    project_id = create_project(client, "用过渲染器")
    with factory() as db:
        job_id = _shot_job(db, project_id, status="PASSED")
    _fake_renderer(monkeypatch, job_id, ["RUNNING", "RUNNING", "STOPPED"])
    releases = _fake_release(monkeypatch, stopped=1)

    preview = _preview(client, project_id)["items"][0]
    report = _delete(client, project_id)

    assert preview["deletable"] is True
    assert preview["stacks_to_close"] == [{"target_id": "renderer:svc-1", "label": "H3 生成服务"}]
    assert report["deleted"][0]["stacks_closed"] == ["renderer:svc-1"]
    # One targeted release, through the only release path, naming only this work's stack.
    assert releases == [{"actor": "local-user", "reason": f"project_delete:{project_id}",
                         "only": {"renderer:svc-1"}}]


def test_a_stack_that_cannot_be_closed_stops_the_deletion(api, monkeypatch):
    client, factory, _settings = api
    project_id = create_project(client, "关不掉")
    with factory() as db:
        job_id = _shot_job(db, project_id, status="PASSED")
    _fake_renderer(monkeypatch, job_id, ["RUNNING"] * 3)
    _fake_release(monkeypatch, stopped=0)

    assert _preview(client, project_id)["items"][0]["deletable"] is True
    report = _delete(client, project_id)

    assert _codes(report["refused"][0]) == ["STACK_NOT_RELEASED"]
    with factory() as db:
        from shine.models import Project

        assert db.get(Project, project_id) is not None


def test_a_stack_this_installation_cannot_prove_it_owns_is_neither_closed_nor_skipped(api, monkeypatch):
    client, factory, _settings = api
    project_id = create_project(client, "归属不明")
    with factory() as db:
        job_id = _shot_job(db, project_id, status="PASSED")
    _fake_renderer(monkeypatch, job_id, ["UNVERIFIED"] * 3)
    releases = _fake_release(monkeypatch, stopped=1)

    assert _codes(_preview(client, project_id)["items"][0]) == ["STACK_UNVERIFIED"]
    assert _codes(_delete(client, project_id)["refused"][0]) == ["STACK_UNVERIFIED"]
    assert releases == []
    with factory() as db:
        from shine.models import Project

        assert db.get(Project, project_id) is not None


def test_an_unreadable_process_list_is_not_read_as_nothing_running(api, monkeypatch):
    client, factory, _settings = api
    project_id = create_project(client, "读不到")
    import shine.comfyops.renderer_release as module

    def broken(db):
        raise OSError("process table unreadable")

    monkeypatch.setattr(module, "describe_managed_processes", broken)

    assert _codes(_preview(client, project_id)["items"][0]) == ["STACK_STATE_UNKNOWN"]
    assert _codes(_delete(client, project_id)["refused"][0]) == ["STACK_STATE_UNKNOWN"]


# ---------------------------------------------------------------------------
# GPU leases


def test_a_queued_series_is_cancelled_by_its_own_path_and_its_reservation_retired(api):
    client, factory, _settings = api
    project_id = create_project(client, "排队中")
    with factory() as db:
        from shine.comfyops.models import ResourceLease
        from shine.models import utcnow as now

        job_id = _shot_job(db, project_id, provider="comfyui")
        series_id = _running_series(db, project_id, job_id).id
        # A reservation nobody keeps alive any more: it expired a moment ago.
        lease = ResourceLease(owner=f"h3:{job_id}", budget_mb=1, exclusive=True, priority=1,
                              status="WAITING", expires_at=now() - timedelta(seconds=5))
        db.add(lease)
        db.commit()
        lease_id = lease.id

    report = _delete(client, project_id)

    assert [row["project_id"] for row in report["deleted"]] == [project_id]
    with factory() as db:
        from shine.comfyops.models import ResourceLease
        from shine.models import AuditEvent

        # The lease ledger is machine-level: its row stays, released - not orphaned.
        assert db.get(ResourceLease, lease_id).status == "RELEASED"
        released = db.scalars(select(AuditEvent).where(
            AuditEvent.event_type == "RESOURCE_LEASE_RELEASED_PRE_SUBMIT")).all()
        assert len(released) == 1
        assert released[0].payload["external_submission"] == "NOT_SENT_PROVEN"
        assert released[0].payload["series_id"] == series_id


@pytest.mark.parametrize(("status", "code"), [
    ("ACTIVE", "GPU_LEASE_ACTIVE"),
    ("RECONCILE_REQUIRED", "GPU_LEASE_ACTIVE"),
    ("WAITING", "GPU_LEASE_WAITING"),
])
def test_a_gpu_lease_is_retired_when_the_work_is_deleted(api, status, code):
    client, factory, _settings = api
    project_id = create_project(client, "占着显卡")
    with factory() as db:
        from shine.comfyops.models import ResourceLease
        from shine.models import utcnow as now

        job_id = _shot_job(db, project_id, status="PASSED")
        lease = ResourceLease(owner=f"h3:{job_id}", budget_mb=1, exclusive=True, priority=1,
                              status=status, expires_at=now() + timedelta(hours=1))
        db.add(lease)
        db.commit()
        lease_id = lease.id

    preview = _preview(client, project_id)["items"][0]
    assert preview["deletable"] is True
    assert _lock_codes(preview) == [code]
    report = _delete(client, project_id)
    assert [row["project_id"] for row in report["deleted"]] == [project_id]
    with factory() as db:
        from shine.comfyops.models import ResourceLease
        from shine.models import Project

        assert db.get(Project, project_id) is None
        # The machine-wide lease ledger row stays and is retired cleanly.
        assert db.get(ResourceLease, lease_id).status == "RELEASED"


# ---------------------------------------------------------------------------
# the four-stage line


def _create_manual4(client, title="四阶作品") -> str:
    response = client.post("/api/v1/platform/manual4-projects", json={"title": title}, headers=LOCAL)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_a_four_stage_work_leaves_both_ledgers_and_its_folder(api):
    client, factory, settings = api
    project_id = _create_manual4(client)
    m4_factory = client.app.state.m4_session_factory
    folder = settings.data_dir / "manual4" / "projects" / project_id
    assert folder.is_dir()

    item = _preview(client, project_id)["items"][0]
    report = _delete(client, project_id)

    assert item["deletable"] is True and item["workflow_kind"] == "manual4"
    assert report["deleted"][0]["mirror_leftover"] is False
    with factory() as db:
        from shine.models import Project, ProjectWorkflow

        assert db.get(Project, project_id) is None
        assert db.get(ProjectWorkflow, project_id) is None
    with m4_factory() as m4:
        from shine.manual4.storage.models import M4AuditEvent, M4Project

        assert m4.get(M4Project, project_id) is None
        events = m4.scalars(select(M4AuditEvent).where(M4AuditEvent.project_id == project_id)).all()
        assert sorted(row.event_type for row in events) == ["M4_PROJECT_CREATED", "M4_PROJECT_DELETED"]
    assert not folder.exists()


def test_a_four_stage_work_in_production_is_deleted_after_releasing_its_locks(api):
    client, factory, _settings = api
    project_id = _create_manual4(client)
    with client.app.state.m4_session_factory() as m4:
        from shine.manual4.storage.models import M4ExecutionSnapshot, M4ProductionRun, M4StoryboardRevision

        revision = M4StoryboardRevision(project_id=project_id, revision=1)
        m4.add(revision)
        m4.flush()
        snapshot = M4ExecutionSnapshot(project_id=project_id, storyboard_revision_id=revision.id,
                                       snapshot_sha256=HASH)
        m4.add(snapshot)
        m4.flush()
        m4.add(M4ProductionRun(project_id=project_id, execution_snapshot_id=snapshot.id,
                               idempotency_key="run-1", scope_kind="all", status="RUNNING"))
        m4.commit()

    preview = _preview(client, project_id)["items"][0]
    assert preview["deletable"] is True
    assert _lock_codes(preview) == ["M4_PRODUCTION_IN_FLIGHT"]
    report = _delete(client, project_id)
    assert [row["project_id"] for row in report["deleted"]] == [project_id]
    with factory() as db:
        from shine.models import Project

        assert db.get(Project, project_id) is None


# ---------------------------------------------------------------------------
# batch lock release (without deleting the work)


def test_release_locks_unblocks_llm_reconfiguration_while_keeping_the_work(api):
    client, factory, _settings = api
    project_id = create_project(client, "卡在文本阶段的作品")

    # Create a real OpenAI-compatible provider profile and route outline to it.
    created = client.post("/api/v1/provider-profiles", json={
        "name": "测试模型",
        "kind": "openai_compatible",
        "base_url": "https://api.example.com/v1",
        "model": "gpt-old",
        "api_key": "sk-old-secret",
    })
    assert created.status_code == 201, created.text
    profile_id = created.json()["id"]
    other = client.post("/api/v1/provider-profiles", json={
        "name": "新模型",
        "kind": "openai_compatible",
        "base_url": "https://api.example.com/v1",
        "model": "gpt-new",
        "api_key": "sk-new-secret",
    })
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]
    route_resp = client.put("/api/v1/agent-routes", json={"role": "scriptwriter", "provider_profile_id": profile_id})
    assert route_resp.status_code == 200, route_resp.text

    # Insert deadlocked AgentTaskRecords (NEEDS_REVIEW, RUNNING, QUEUED) plus a broken-snapshot task.
    with factory() as db:
        from shine.models import AgentTaskRecord, RulePack

        db.add(RulePack(id="rp-llm-lock", manifest={}, sha256=HASH))
        for status, mp, mid in (
            ("NEEDS_REVIEW", profile_id, "gpt-old"),
            ("RUNNING", profile_id, "gpt-old"),
            ("QUEUED", "missing-profile-id", "stale-model"),
        ):
            db.add(AgentTaskRecord(
                project_id=project_id, role_id="scriptwriter", input_hash=HASH, asset_manifest_hash=HASH,
                rulepack_id="rp-llm-lock", rulepack_hash=HASH, model_profile_id=mp, model_id=mid,
                status=status, trace={"external_outcome": "UNKNOWN"},
            ))
        db.commit()

    # Before releasing locks, editing the profile, rotating its key, and re-routing are all blocked (409).
    assert client.put(f"/api/v1/provider-profiles/{profile_id}", json={"model": "gpt-updated"}).status_code == 409
    assert client.put(f"/api/v1/provider-profiles/{profile_id}/key", json={"api_key": "sk-rotated"}).status_code == 409
    assert client.put(
        "/api/v1/agent-routes", json={"role": "scriptwriter", "provider_profile_id": other_id},
    ).status_code == 409

    # Batch release project locks.
    report = _release_locks(client, project_id)
    assert len(report["released"]) == 1
    assert report["refused"] == []
    item = report["released"][0]
    assert item["project_id"] == project_id
    assert item["released"] is True
    assert item["already_idle"] is False
    assert item["counts"]["text_tasks"] == 3

    # The project still exists, has zero remaining locks, and LLM reconfiguration immediately succeeds.
    with factory() as db:
        from shine.models import AuditEvent, Project
        from shine.project_deletion import project_locks

        assert db.get(Project, project_id) is not None
        assert project_locks(db, project_id) == []
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.event_type == "PROJECT_LOCKS_RELEASED",
            AuditEvent.project_id == project_id,
        )) == 1

    assert client.put(f"/api/v1/provider-profiles/{profile_id}", json={"model": "gpt-updated"}).status_code == 200
    assert client.put(f"/api/v1/provider-profiles/{profile_id}/key", json={"api_key": "sk-rotated"}).status_code == 200
    assert client.put(
        "/api/v1/agent-routes", json={"role": "scriptwriter", "provider_profile_id": other_id},
    ).status_code == 200


def test_release_locks_clears_every_lock_kind_and_preserves_project_and_passed_jobs(api):
    client, factory, _settings = api
    project_id = create_project(client, "多项死锁")
    with factory() as db:
        from shine.comfyops.models import ResourceLease
        from shine.models import Job
        from shine.models import utcnow as now
        from shine.support.models import SupportDelegation, SupportSession

        passed_job_id = _shot_job(db, project_id, status="PASSED")
        passed_job = db.get(Job, passed_job_id)
        stuck_job = Job(
            project_id=project_id, shot_id=passed_job.shot_id, shot_revision=1,
            style_version_id=passed_job.style_version_id, request={},
            idempotency_key=f"stuck-{project_id}", status="NEEDS_REVIEW",
        )
        db.add(stuck_job)
        db.flush()
        stuck_job_id = stuck_job.id
        _unknown_attempt(db, project_id, stuck_job_id)
        _whole_film_run(db, project_id, passed_job_id)
        _material_item(db, project_id, passed_job_id)
        _assembling_delivery(db, project_id, passed_job_id)
        _relay_item(db, project_id, passed_job_id)
        _open_model_call(db, project_id, passed_job_id)
        _task(db, project_id, "FAILED", {"external_outcome": "UNKNOWN"})
        session = SupportSession(project_id=project_id, expires_at=now() + timedelta(days=1))
        db.add(session)
        db.flush()
        delegation = SupportDelegation(
            session_id=session.id, authorization_key=f"grant-{project_id}", status="PAUSED",
            payload={"grant": {"status": "PAUSED_USER_DECISION", "grant_id": "g-1"}},
        )
        db.add(delegation)
        lease = ResourceLease(owner=f"h3:{stuck_job_id}", budget_mb=1, exclusive=True, priority=1,
                              status="RECONCILE_REQUIRED", expires_at=now() + timedelta(hours=1))
        db.add(lease)
        db.commit()
        delegation_id, lease_id = delegation.id, lease.id

    report = _release_locks(client, project_id)
    assert len(report["released"]) == 1
    assert report["refused"] == []
    assert report["released"][0]["released_count"] >= 9

    with factory() as db:
        from shine.comfyops.models import ResourceLease
        from shine.models import Job, Project
        from shine.project_deletion import project_locks
        from shine.support.models import SupportDelegation

        assert db.get(Project, project_id) is not None
        assert db.get(Job, passed_job_id).status == "PASSED"
        assert db.get(Job, stuck_job_id).status == "FAILED"
        assert db.get(ResourceLease, lease_id).status == "RELEASED"
        d = db.get(SupportDelegation, delegation_id)
        assert d.status == "CANCELLED"
        assert d.payload["grant"]["status"] == "REVOKED"
        assert project_locks(db, project_id) == []

    # Calling release-locks a second time is idempotent and reports already_idle.
    again = _release_locks(client, project_id)
    assert again["released"][0]["already_idle"] is True
    assert again["released"][0]["released_count"] == 0


def test_release_locks_closes_verified_stack_and_never_blind_kills_unverified_stack(api, monkeypatch):
    client, factory, _settings = api
    owned_id = create_project(client, "已核验后台")
    unverified_id = create_project(client, "归属不明后台")
    with factory() as db:
        owned_job = _shot_job(db, owned_id, status="RUNNING")
        unverified_job = _shot_job(db, unverified_id, status="PASSED")
        _task(db, unverified_id, "NEEDS_REVIEW", {})

    import shine.comfyops.renderer_release as module

    states = iter([
        [{"kind": "renderer", "id": "svc-owned", "state": "RUNNING", "job_id": owned_job}],
        [{"kind": "renderer", "id": "svc-owned", "state": "STOPPED", "job_id": owned_job}],
        [{"kind": "renderer", "id": "svc-unknown", "state": "UNVERIFIED", "job_id": unverified_job}],
    ])
    monkeypatch.setattr(module, "describe_managed_processes", lambda db: next(states))
    releases = _fake_release(monkeypatch, stopped=1)

    report = _release_locks(client, owned_id, unverified_id)

    assert [row["project_id"] for row in report["released"]] == [owned_id]
    assert report["released"][0]["stacks_closed"] == ["renderer:svc-1"]
    assert [row["project_id"] for row in report["refused"]] == [unverified_id]
    assert _codes(report["refused"][0]) == ["STACK_UNVERIFIED"]
    # Only the verified owned stack was sent to release_managed_processes_guarded.
    assert releases == [{"actor": "local-user", "reason": f"project_release_locks:{owned_id}",
                         "only": {"renderer:svc-owned"}}]
    # Even when the GPU stack was UNVERIFIED, the project's text-task lock was still cleared.
    with factory() as db:
        from shine.project_deletion import project_locks

        assert project_locks(db, unverified_id) == []


def test_release_locks_clears_four_stage_production_locks(api):
    client, factory, _settings = api
    project_id = _create_manual4(client)
    with client.app.state.m4_session_factory() as m4:
        from shine.manual4.storage.models import M4ExecutionSnapshot, M4ProductionRun, M4StoryboardRevision

        revision = M4StoryboardRevision(project_id=project_id, revision=1)
        m4.add(revision)
        m4.flush()
        snapshot = M4ExecutionSnapshot(project_id=project_id, storyboard_revision_id=revision.id,
                                       snapshot_sha256=HASH)
        m4.add(snapshot)
        m4.flush()
        m4.add(M4ProductionRun(project_id=project_id, execution_snapshot_id=snapshot.id,
                               idempotency_key="run-m4-lock", scope_kind="all", status="RUNNING"))
        m4.commit()

    report = _release_locks(client, project_id)
    assert [row["project_id"] for row in report["released"]] == [project_id]
    assert report["released"][0]["counts"]["m4_items"] == 1
    with client.app.state.m4_session_factory() as m4:
        from shine.manual4.storage.models import M4ProductionRun

        assert m4.scalar(select(M4ProductionRun.status).where(
            M4ProductionRun.project_id == project_id)) == "CANCELLED"


# ---------------------------------------------------------------------------
# the routes


def test_each_work_in_a_batch_stands_on_its_own(api):
    client, factory, _settings = api
    busy, idle, missing = create_project(client, "在途"), create_project(client, "空闲"), "no-such-work"
    with factory() as db:
        _shot_job(db, busy, status="RUNNING")

    preview = _preview(client, busy, idle, missing)
    report = _delete(client, busy, idle, missing)

    assert (preview["deletable_count"], preview["refused_count"]) == (2, 1)
    assert [row["project_id"] for row in report["deleted"]] == [busy, idle]
    assert {row["project_id"]: _codes(row) for row in report["refused"]} == {
        missing: ["PROJECT_NOT_FOUND"]}


def test_a_request_without_the_local_marker_is_refused(api):
    client, factory, _settings = api
    project_id = create_project(client, "受保护")

    for path in (PREVIEW, DELETE, RELEASE_LOCKS):
        assert client.post(path, json={"project_ids": [project_id]}).status_code == 403
        assert client.post(path, json={"project_ids": [project_id]},
                           headers={**LOCAL, "Origin": "http://other.example"}).status_code == 403
    with factory() as db:
        from shine.models import Project

        assert db.get(Project, project_id) is not None


def test_the_request_refuses_an_empty_oversized_or_loose_list(api):
    client, _factory, _settings = api

    for path in (DELETE, RELEASE_LOCKS):
        assert client.post(path, json={"project_ids": []}, headers=LOCAL).status_code == 422
        assert client.post(path, json={"project_ids": [f"p{i}" for i in range(101)]},
                           headers=LOCAL).status_code == 422
        assert client.post(path, json={"project_ids": ["p"], "also": True}, headers=LOCAL).status_code == 422

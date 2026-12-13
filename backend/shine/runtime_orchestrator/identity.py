"""Read-only facts about what is active on one physical ComfyUI installation.

Three identities stay distinct (plan §3.1):

* ``installation_identity`` — the durable ``comfy_instances`` row of the
  adopted local installation; the scope of every lifecycle decision;
* ``runtime_identity`` — the per-run/per-use identity (an H3 attempt's run
  row); never a lock key;
* ``process_identity`` — PID/birth/named Job Object; re-proven before any
  destructive action by the existing OwnedProcessGroup helpers.

This module answers "what can be proven to be running on, or holding, this
installation right now" from the durable records the subsystems already
write: H3 run startup records, the image renderer record, GPU leases and
in-flight jobs.  It derives nothing twice — it reads the existing tables.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from shine.comfy.workflow import graph_hash
from shine.comfyops.models import ComfyInstance, ResourceLease
from shine.models import AppSetting, Job, utcnow
from shine.runtime_orchestrator.contracts import IMAGE_STARTUP_PREFIX

STARTUP_PREFIX = "renderer-startup:"
# Stages that describe a live or starting renderer; everything else is
# history (STOPPED / FAILED / RELEASED / RECONCILE_COMPLETE) or an uncertain
# record judged by its own physical facts.
ACTIVE_STAGES = {"INTENT", "LAUNCHED", "LISTENING", "RUNNING"}
UNCERTAIN_STAGES = {"RECONCILE_REQUIRED"}

IN_FLIGHT_JOB_STATUSES = {"SUBMITTING", "SUBMITTED", "RUNNING", "QC_PENDING"}


def _record_state(record: dict[str, Any]) -> str:
    stage = record.get("stage")
    if stage in ACTIVE_STAGES:
        return "ACTIVE" if stage == "RUNNING" else "STARTING"
    if stage in UNCERTAIN_STAGES:
        return "UNCERTAIN"
    return "INACTIVE"


def h3_records_for_installation(db, installation_id: str) -> list[dict[str, Any]]:
    """Every H3 run startup record bound to this installation."""
    rows = db.scalars(
        select(AppSetting).where(AppSetting.key.like(STARTUP_PREFIX + "%"))
    ).all()
    found = []
    for row in rows:
        if not row.key.startswith(STARTUP_PREFIX):
            continue
        key_tail = row.key[len(STARTUP_PREFIX):]
        if key_tail.startswith("image:"):
            continue
        value = row.value if isinstance(row.value, dict) else {}
        bound = (value.get("installation") or {}).get("id")
        if bound == installation_id:
            state = _record_state(value)
            process = value.get("process")
            released_and_gone = False
            if state == "ACTIVE":
                latest_process = _h3_runtime_process(db, key_tail, value)
                if latest_process:
                    released_and_gone = _released_h3_processes_are_gone(db, value, latest_process)
                    process = latest_process
            found.append(
                {
                    "key": row.key,
                    "run_id": key_tail,
                    "state": "INACTIVE" if released_and_gone else state,
                    "released_and_gone": released_and_gone,
                    "stage": value.get("stage"),
                    "lease_id": value.get("lease_id"),
                    "job_id": value.get("job_id"),
                    "purpose": value.get("purpose") or "h3",
                    # Carried so a status read can re-prove the process without
                    # a second query; never used as an authority on its own.
                    "port": value.get("port"),
                    "process": process,
                    "node_inventory": value.get("node_inventory"),
                    "missing_nodes": value.get("missing_nodes"),
                    "reason": value.get("reason"),
                }
            )
    return found


def _h3_runtime_process(db, run_id: str, startup: dict[str, Any]) -> dict[str, Any] | None:
    """Use the latest process saved by a handoff for this exact startup."""
    instance = db.get(ComfyInstance, run_id)
    payload = instance.payload if instance and isinstance(instance.payload, dict) else {}
    if (instance and startup.get("startup_id")
            and payload.get("startup_id") == startup["startup_id"]
            and payload.get("installation") == startup.get("installation")
            and payload.get("port") == startup.get("port")
            and instance.sha256 == graph_hash(payload)
            and isinstance(payload.get("process"), dict)):
        return payload["process"]
    return None


def _released_h3_processes_are_gone(db, startup: dict[str, Any], latest_process: dict[str, Any]) -> bool:
    """Require release and death proof for the original and latest renderer."""
    lease_id = startup.get("lease_id")
    lease = db.get(ResourceLease, lease_id) if lease_id else None
    job_id = startup.get("job_id")
    job = db.get(Job, job_id) if job_id else None
    if (not lease or lease.status != "RELEASED" or lease.owner != f"h3:{job_id}"
            or not job or job.status in IN_FLIGHT_JOB_STATUSES):
        return False

    from shine.comfyops.renderer_release import managed_process_state

    return managed_process_state(startup) == "GONE" and (
        latest_process == startup.get("process")
        or managed_process_state({**startup, "process": latest_process}) == "GONE"
    )


def verified_live_record(record: dict[str, Any]) -> dict[str, Any]:
    """PID/birth/named-group facts for one startup record, read-only.

    A startup record is intent plus history; only these facts may ever be used
    to call a renderer "running" (plan §3.3).  Imported lazily so the control
    plane keeps working when comfyops cannot load its Windows helpers.
    """
    from shine.comfyops.renderer_release import live_process_facts

    return live_process_facts(record)


def image_record_for_installation(db, installation_id: str) -> dict[str, Any] | None:
    row = db.get(AppSetting, IMAGE_STARTUP_PREFIX + installation_id)
    if row is None or not isinstance(row.value, dict):
        return None
    value = row.value
    from shine.comfyops.renderer_release import managed_process_state

    return {
        "key": row.key,
        "state": _record_state(value),
        # The record says "RUNNING"; only the OS proves it.  Both are returned
        # so a conflict decision can stay conservative (stage) while the status
        # snapshot reports what is physically verifiable (live_state).
        "live_state": managed_process_state(value),
        "stage": value.get("stage"),
        "port": value.get("port"),
        "process": value.get("process"),
        "adapter_sha256": value.get("adapter_sha256"),
        "graph_verified": value.get("graph_verified"),
        "purpose": "image",
    }


def lease_facts(db, *, exclude_lease_id: str | None = None) -> list[dict[str, Any]]:
    """ACTIVE / RECONCILE_REQUIRED leases (the GPU is held or uncertain)."""
    rows = db.scalars(
        select(ResourceLease).where(ResourceLease.status.in_(("ACTIVE", "RECONCILE_REQUIRED")))
    ).all()
    now = utcnow()
    return [
        {
            "lease_id": row.id,
            "unexpired": row.expires_at is not None and row.expires_at > now,
            "owner": row.owner,
            "status": row.status,
        }
        for row in rows
        if row.id != exclude_lease_id
    ]


def in_flight_h3_jobs(db) -> list[dict[str, Any]]:
    rows = db.scalars(select(Job).where(Job.status.in_(IN_FLIGHT_JOB_STATUSES))).all()
    return [{"job_id": row.id, "status": row.status} for row in rows]


def in_flight_image_work(db) -> list[dict[str, Any]]:
    """Image items and asset-center tasks that own renderer time right now.

    An image item renders inside a resource slot; a library render task holds
    a submit intent or an external prompt id while it runs.  Both mean "the
    image renderer is not idle" and must stop a stop/release under them.
    """
    work: list[dict[str, Any]] = []
    from shine.materialprep.models import MaterialItem

    rows = db.scalars(
        select(MaterialItem).where(
            MaterialItem.status.in_(("SUBMIT_INTENT", "RUNNING", "OUTPUT_STORED", "QC_PENDING"))
        )
    ).all()
    work.extend({"kind": "material_item", "id": row.id} for row in rows)
    from shine.asset_center.models import LibraryRenderTask

    tasks = db.scalars(
        select(LibraryRenderTask).where(LibraryRenderTask.status.in_(("RUNNING", "SUBMITTED")))
    ).all()
    work.extend({"kind": "library_task", "id": row.id} for row in tasks)
    return work


def installation_activity(db, installation_id: str, *, exclude_lease_id: str | None = None) -> dict[str, Any]:
    """Everything an executor must respect before a lifecycle decision."""
    from shine.platform_gpu import data_dir_for_session, read_m4_renderer_snapshot

    h3 = [record for record in h3_records_for_installation(db, installation_id)
          if record["state"] in ("ACTIVE", "STARTING", "UNCERTAIN")]
    image = image_record_for_installation(db, installation_id)
    m4_record = read_m4_renderer_snapshot(data_dir_for_session(db))
    leases = lease_facts(db, exclude_lease_id=exclude_lease_id)
    jobs = in_flight_h3_jobs(db)
    image_work = in_flight_image_work(db)
    image_state = image["state"] if image else "INACTIVE"
    if image_state in ("ACTIVE", "STARTING", "UNCERTAIN"):
        renderer_state = "IMAGE"
    elif any(r["state"] in ("ACTIVE", "STARTING") for r in h3):
        renderer_state = "H3"
    elif any(r["state"] == "UNCERTAIN" for r in h3):
        renderer_state = "UNCERTAIN_H3"
    elif m4_record and m4_record["state"] in ("ACTIVE", "STARTING"):
        renderer_state = "M4"
    elif m4_record and m4_record["state"] in ("UNCERTAIN", "GONE"):
        renderer_state = "UNCERTAIN_M4"
    else:
        renderer_state = "NONE"
    return {
        "installation_id": installation_id,
        "renderer_state": renderer_state,
        "h3_records": h3,
        "image_record": image if image_state in ("ACTIVE", "STARTING", "UNCERTAIN") else None,
        "m4_record": m4_record,
        "gpu_leases": leases,
        "in_flight_h3_jobs": jobs,
        "in_flight_image_work": image_work,
    }

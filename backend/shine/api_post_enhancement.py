"""One read-only adapter per native delivery ledger, one post-delivery write authority."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from shine.api_common import DBSession
from shine.api_operator import Operator
from shine.comfyops import relayvsr
from shine.comfyops.setup_summary import post_upscale_backends_readiness, relayvsr_machine_readiness
from shine.foundation.delivery_format import delivery_content_type_for_path, delivery_format_from_path
from shine.media.artifacts import safe_asset_path
from shine.media.delivery_acceptance import latest_acceptance
from shine.media.output_layout import output_root_for_request
from shine.media.post_media import (
    PostError,
    geometry,
    identity,
    items_for,
    probe,
    product_dir,
    recipe_digest,
    require,
    source_file,
)
from shine.models import MediaArtifact, utcnow
from shine.models import PostEnhancementOrder as Order
from shine.models import RelayUpscaleItem as Item
from shine.mv.models import MVDelivery, MVMusicMaster
from shine.platform_projects import get_project_workflow_record

router = APIRouter(prefix="/api/v1/platform/projects/{project_id}/post-enhancement-orders", tags=["delivery"])


class PostRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_delivery_id: str
    expected_source_sha256: str
    target_profile: Literal["qhd_fit", "x2"] = "qhd_fit"
    engine: Literal["relayvsr"] = "relayvsr"
    backend: Literal["comfyui", "tela"] = "comfyui"
    accept_mv: bool = False


def _get(session, model, key, project_id):
    row = session.get(model, key)
    if row is None or row.project_id != project_id:
        raise HTTPException(404, detail="未找到本作品的成片或高清任务。")
    return row


def frame_map(counts):
    spans = []
    cursor = 0
    for count in counts:
        require(
            type(count) is int and count > 0, "POST_PLAN_UNAVAILABLE", "此旧版没有实际分段帧回执，请重新导出标准版。"
        )
        spans.append([cursor, cursor + count])
        cursor += count
    require(spans, "POST_PLAN_UNAVAILABLE", "没有可验证的成片剪辑记录，请重新导出。")
    return spans


def _source(state, db, mode, pid, did, accept_mv):
    src = {"mode": mode, "project_id": pid, "delivery_id": did}
    if mode == "mv":
        row = _get(db, MVDelivery, did, pid)
        master = _get(db, MVMusicMaster, row.master_id, pid)
        require(accept_mv, "POST_SOURCE_NOT_ACCEPTED", "请选择已审看的版本，点击「验收并高清化」。")
        require(
            row.status == "COMPLETED" and row.master_sha256_before == row.master_sha256_after == master.sha256,
            "POST_SOURCE_CHANGED",
            "MV 母带与原交付记录不符。",
        )
        src.update(
            locator=row.output_path,
            sha256=row.output_sha256,
            format=row.delivery_profile,
            version=row.version_no,
            master_id=master.id,
            master_sha=master.sha256,
            master_path=master.storage_path,
            timeline_revision_id=row.timeline_revision_id,
            acceptance_ref="mv:" + did,
            decision="accepted",
        )
        cuts = row.selection_snapshot_json
        spans = frame_map([c.get("target_frames") for c in cuts])
        require(
            spans[-1][1] == row.expected_video_frames
            and all([c.get("start_frame"), c.get("end_frame")] == span for c, span in zip(cuts, spans, strict=True))
        )
        return src, spans
    if mode == "manual4":
        from shine.manual4.storage.models import M4Delivery
        from shine.manual4.storage.models import M4DeliveryAcceptance as Acceptance

        if not state.m4_session_factory:
            raise HTTPException(409, "四阶成片库不可用。")
        with state.m4_session_factory() as m4:
            row = _get(m4, M4Delivery, did, pid)
            require(row.status == "DELIVERED" and not row.is_mock, "POST_SOURCE_CHANGED", "请先导出真实成片。")
            acc = m4.scalar(
                select(Acceptance)
                .where(Acceptance.delivery_id == did, Acceptance.project_id == pid)
                .order_by(Acceptance.created_at.desc(), Acceptance.id.desc())
                .limit(1)
            )
            counts = [c.get("rendered_frames") for c in row.edl_json]
            src.update(
                locator=row.storage_path,
                sha256=row.sha256,
                version=row.version,
                burned=any(c.get("burn_subtitles") for c in row.edl_json),
            )
            accepted_hash = acc.delivery_sha256 if acc else None
    else:
        row = _get(db, MediaArtifact, did, pid)
        require(
            row.artifact_kind == "delivery" and not row.is_mock and not row.deleted_at,
            "POST_SOURCE_CHANGED",
            "请选择已交付的真实成片。",
        )
        acc = latest_acceptance(db, row.id)
        accepted_hash = acc.artifact_sha256 if acc else None
        counts = (row.provenance or {}).get("segment_frames") or []
        src.update(
            locator=row.storage_path, sha256=row.sha256, burned=(row.provenance or {}).get("subtitles_composited")
        )
    require(
        acc and acc.project_id == pid and acc.watched and acc.decision == "accepted" and accepted_hash == src["sha256"],
        "POST_SOURCE_NOT_ACCEPTED",
        "请先在交付卡中验收这版成片。",
    )
    src.update(acceptance_ref=acc.id, format=delivery_format_from_path(src["locator"]))
    return src, frame_map(counts)


def freeze(request, db, pid, body):
    settings = request.app.state.settings
    mode = get_project_workflow_record(db, pid)["workflow_kind"]
    source, segments = _source(request.app.state, db, mode, pid, body.source_delivery_id, body.accept_mv)
    require(
        source["sha256"] and source["sha256"] == body.expected_source_sha256 and source["locator"],
        "POST_SOURCE_CHANGED",
        "成片身份不符，请刷新后选择原版。",
    )
    require(
        source["format"] in ("lossless_mkv", "prores_mov"),
        "POST_PLAN_UNAVAILABLE",
        "历史封装格式不支持原声保留，请重新导出无损标准版。",
    )
    backend = getattr(body, "backend", "comfyui") or "comfyui"
    if backend == "tela":
        from shine.tela.binding import tela_machine_readiness

        tela_readiness = tela_machine_readiness(db, settings)
        plan = {
            "schema": "post-enhance-v2",
            "source": source,
            "segments": segments,
            "engine": body.engine,
            "backend": "tela",
        }
    else:
        tela_readiness = None
        plan = {"schema": "post-enhance-v1", "source": source, "segments": segments, "engine": body.engine}
    root = output_root_for_request(request, db)
    original = source_file(settings, root, plan)
    if mode == "mv":
        source_file(settings, root, plan, master=True)
    video = probe(original, settings)
    require(video["frames"] == segments[-1][1])
    plan.update(
        video=video,
        recipe=recipe_digest(video["fps"][0] / video["fps"][1], backend=backend, tela_readiness=tela_readiness),
        geometry=geometry(video["width"], video["height"], body.target_profile),
    )
    return plan


def _change_order(db, project_id, order_id):
    # Serialize cancel/retry with the worker's claim and final publication on SQLite.
    db.execute(
        update(Order)
        .where(Order.id == order_id, Order.project_id == project_id)
        .values(identity=Order.identity)
        .execution_options(synchronize_session=False)
    )
    return _get(db, Order, order_id, project_id)


def projection(db, order):
    rows = items_for(db, order.id)
    active = next((s for s in rows if s.status in ("RUNNING", "SUBMIT_INTENT")), None)
    problem = next((s for s in rows if s.status in ("NEEDS_REVIEW", "FAILED")), None)
    status = (
        "DELIVERED"
        if order.receipt
        else "CANCELLED"
        if order.cancelled_at
        else problem.status
        if problem
        else "RUNNING"
        if active
        else "PENDING"
    )
    unknown = bool(problem and problem.external_outcome == "UNKNOWN")
    return {
        "id": order.id,
        "project_id": order.project_id,
        "source_delivery_id": order.source_delivery_id,
        "status": status,
        "engine": order.plan["engine"],
        "backend": order.plan.get("backend", "comfyui"),
        "schema": order.plan.get("schema", "post-enhance-v1"),
        "geometry": order.plan["geometry"],
        "source": {k: order.plan["source"].get(k) for k in ("sha256", "version", "acceptance_ref", "burned")},
        "video": order.plan["video"],
        "completed": sum(r.status == "PASSED" for r in rows),
        "total": len(rows),
        "current": active.ordinal + 1 if active else None,
        "error_code": problem.error_code if problem else None,
        "error": (problem.payload or {}).get("message") if problem else None,
        "can_cancel": status in ("RUNNING", "PENDING"),
        "can_retry": not active and status in ("FAILED", "CANCELLED", "NEEDS_REVIEW") and not unknown,
        "receipt": order.receipt,
        "created_at": order.created_at,
    }


def _error(exc):
    return HTTPException(409, {"code": exc.code, "message": str(exc)})


@router.post("", status_code=202)
def create(project_id: str, body: PostRequest, request: Request, db: DBSession, actor: Operator):
    try:
        plan = freeze(request, db, project_id, body)
    except PostError as exc:
        raise _error(exc) from exc
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ZeroDivisionError) as exc:
        raise HTTPException(
            409, {"code": "POST_PLAN_UNAVAILABLE", "message": "无法核验此原版媒体或分段，请重新导出标准版。"}
        ) from exc
    key = identity(plan)
    stmt = select(Order).where(Order.identity == key)
    found = db.scalar(stmt)
    if found:
        return projection(db, found)
    selected_backend = plan.get("backend", "comfyui")
    if selected_backend == "tela":
        backends_state = post_upscale_backends_readiness(db, request.app.state.settings)
        tela_state = (backends_state.get("backends") or {}).get("tela") or {}
        if not tela_state.get("available"):
            blockers = list(tela_state.get("blockers") or [])
            msg = (
                str(blockers[0].get("detail"))
                if blockers and isinstance(blockers[0], dict) and blockers[0].get("detail")
                else "请在基础配置中绑定本机 Tela 并确认 RelayVSR 权重就绪；原版不受影响。"
            )
            raise HTTPException(
                409, {"code": "POST_ENGINE_UNAVAILABLE", "backend": "tela", "message": msg, "blockers": blockers}
            )
    else:
        readiness = relayvsr_machine_readiness(db, request.app.state.settings)
        if not readiness["available"]:
            raise HTTPException(
                409, {"code": "POST_ENGINE_UNAVAILABLE", "message": "请在基础配置中整备 RelayVSR；原版不受影响。"}
            )
    order = Order(
        project_id=project_id,
        owner_mode=plan["source"]["mode"],
        source_delivery_id=body.source_delivery_id,
        identity=key,
        requested_by=actor,
        plan=plan,
    )
    try:
        db.add(order)
        db.flush()
        for i, _ in enumerate(plan["segments"]):
            db.add(
                Item(
                    project_id=project_id,
                    order_id=order.id,
                    ordinal=i,
                    source_sha256=body.expected_source_sha256,
                    stage="relayvsr_x2",
                    status="PENDING" if i == 0 else "WAITING",
                )
            )
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(stmt)
        if existing:
            return projection(db, existing)
        raise
    return projection(db, order)


@router.get("")
def history(project_id: str, source_delivery_id: str, request: Request, db: DBSession):
    get_project_workflow_record(db, project_id)
    orders = db.scalars(
        select(Order)
        .where(Order.project_id == project_id, Order.source_delivery_id == source_delivery_id)
        .order_by(Order.created_at.desc())
    ).all()
    comfy_readiness = relayvsr_machine_readiness(db, request.app.state.settings)
    backends_state = post_upscale_backends_readiness(db, request.app.state.settings)
    backends = dict(backends_state["backends"])
    backends["comfyui"] = {
        **backends["comfyui"],
        "available": bool(comfy_readiness.get("available")),
        "status": comfy_readiness.get("status") or ("AVAILABLE" if comfy_readiness.get("available") else "BLOCKED"),
        "blockers": list(comfy_readiness.get("blockers") or []),
    }
    return {
        "orders": [projection(db, o) for o in orders],
        "available": bool(backends["comfyui"]["available"] or backends["tela"]["available"]),
        "default_backend": backends_state["default_backend"],
        "backends": backends,
    }


@router.get("/{order_id}")
def detail(project_id: str, order_id: str, db: DBSession):
    return projection(db, _get(db, Order, order_id, project_id))


@router.post("/{order_id}/cancel")
def cancel(project_id: str, order_id: str, db: DBSession, actor: Operator):
    order = _change_order(db, project_id, order_id)
    if projection(db, order)["can_cancel"]:
        # No global Comfy interrupt: the owned in-flight segment may drain.
        order.cancelled_at = utcnow()
        for row in items_for(db, order.id):
            if row.status in ("WAITING", "PENDING"):
                row.status = "CANCELLED"
        db.commit()
    return projection(db, order)


@router.post("/{order_id}/retry")
def retry(project_id: str, order_id: str, db: DBSession, request: Request, actor: Operator):
    from shine.media.post_media import segment_path

    order = _change_order(db, project_id, order_id)
    if not projection(db, order)["can_retry"]:
        raise HTTPException(409, {"code": "POST_RECONCILE_REQUIRED", "message": "请先核对原请求，不能重复提交。"})
    settings = request.app.state.settings
    order.cancelled_at = None
    first = True
    for row in items_for(db, order.id):
        path = segment_path(settings, order, row)
        if row.output_sha256 and path.is_file() and relayvsr.source_digest(path) == row.output_sha256:
            row.status = "PASSED"
            continue
        row.output_sha256 = None
        if row.intent_sha256:
            row.payload = {
                **row.payload,
                "previous": [
                    *row.payload.get("previous", []),
                    {"prompt_id": row.prompt_id, "intent": row.intent_sha256, "error": row.error_code},
                ],
            }
        row.intent_sha256 = row.prompt_id = row.external_outcome = None
        row.status = "PENDING" if first else "WAITING"
        row.error_code = None
        first = False
    if first:
        row.status = "PENDING"  # reassemble; the verified final segment is already cached
        row.error_code = None
    db.commit()
    return projection(db, order)


def _media(project_id, order_id, request, db):
    order = _get(db, Order, order_id, project_id)
    if not order.receipt:
        raise HTTPException(404, "尚未完成高清化。")
    path = safe_asset_path(product_dir(request.app.state.settings, order), order.receipt["name"])
    if not path.is_file() or relayvsr.source_digest(path) != order.receipt["sha256"]:
        raise HTTPException(409, "高清版缺失或文件已变更。")
    return path


@router.get("/{order_id}/media")
def media(project_id: str, order_id: str, request: Request, db: DBSession, download: bool = False):
    path = _media(project_id, order_id, request, db)
    return FileResponse(
        path,
        media_type=delivery_content_type_for_path(path),
        filename=f"HD-{order_id[:8]}{path.suffix}" if download else None,
    )


@router.post("/{order_id}/reveal")
def reveal(project_id: str, order_id: str, request: Request, db: DBSession, actor: Operator):
    from shine.foundation.folder_reveal import reveal_file_in_explorer

    reveal_file_in_explorer(_media(project_id, order_id, request, db))
    return {"ok": True}

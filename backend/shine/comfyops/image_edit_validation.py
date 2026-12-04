"""Unified I2I/INPAINT validation samples for the basic-config preparation.

The asset center's image modes share one capability ledger. T2I families are
validated by the materialprep sample batch; I2I and INPAINT additionally need an
edit target (and a pixel-aligned mask for INPAINT). This module generates an
isolated test base image and mask, registers them as library media, and queues
one real validation sample per mode through the same ``create_image_jobs`` path
the workshop uses. The basic-config preparation therefore verifies every image
mode in one place, and nobody has to run a separate manual validation per mode.

These samples are evidence, not a ticket: they are what lets the basic-config
card say the capability was really rendered on this machine. Whether a request
may produce at all is answered by that card alone
(``setup_summary.image_production_verdict``), which every door reads.

Nothing here promotes a candidate or opens formal generation: a validation
sample only proves the mode can render on this machine.
"""

from __future__ import annotations

import struct
import zlib
from typing import Any
from uuid import uuid4


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    row = b"\0" + bytes(rgb) * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(row * height))
        + _chunk(b"IEND", b"")
    )


def _mask_png(width: int, height: int) -> bytes:
    """RGBA mask: white = edit (center), black = preserve (border), alpha 255.

    The INPAINT contract requires an RGBA PNG of opaque pure-black/white pixels
    that matches the source dimensions exactly.
    """
    rows = []
    x0, x1 = width // 4, 3 * width // 4
    y0, y1 = height // 4, 3 * height // 4
    white = b"\xff\xff\xff\xff"
    black = b"\x00\x00\x00\xff"
    for y in range(height):
        inside_y = y0 <= y < y1
        row = bytearray(b"\0")
        for x in range(width):
            row += white if (inside_y and x0 <= x < x1) else black
        rows.append(bytes(row))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + _chunk(b"IEND", b"")
    )


def queue_image_t2i_validation(
    factory,
    settings,
    *,
    families: tuple[str, ...] = ("character", "scene", "prop"),
    task_id: str = "",
    size: int = 512,
) -> dict[str, list[str]]:
    """Queue missing T2I family small samples at machine level (no project required)."""
    from fastapi import HTTPException

    from shine.api_asset_center import ImageJobRequest, create_image_jobs
    from shine.materialprep import runtime as image_runtime
    from shine.materialprep.service import VALIDATION_BRIEFS

    with factory() as db:
        report = image_runtime.readiness(db, settings, object_info=None)
        fingerprint = str(report.get("fingerprint") or "")
        verified = image_runtime.render_verified_families(db, fingerprint) if fingerprint else {}

    pending_families = [family for family in families if family not in verified]
    if not pending_families:
        return {}
    if report.get("layer") not in {image_runtime.LAYER_GRAPH_VERIFIED, image_runtime.LAYER_RENDER_VERIFIED}:
        raise HTTPException(
            409,
            {
                "code": "IMAGE_GRAPH_NOT_VERIFIED",
                "message": "出图运行时或节点合同尚未核对，无法排队三类真实小样。",
            },
        )

    tasks: dict[str, list[str]] = {}
    for family in pending_families:
        brief = VALIDATION_BRIEFS[family]
        body = ImageJobRequest(
            idempotency_key=f"setup-t2i-{family}-{task_id or uuid4().hex[:12]}",
            title=f"基础配置 {family} 真实小样验证",
            mode="T2I",
            prompt=str(brief["appearance"]),
            negative_prompt=", ".join(brief.get("avoid") or []),
            category=family,
            output={"width": size, "height": size},
            candidate_count=1,
            validation_only=True,
        )
        with factory() as db:
            result = create_image_jobs(body=body, settings=settings, db=db)
            items = result.get("items", [])
            if any(item.get("status") == "BLOCKED_CAPABILITY" for item in items):
                raise HTTPException(
                    409,
                    {
                        "code": "IMAGE_GRAPH_NOT_VERIFIED",
                        "message": "出图运行时或节点合同尚未就绪，无法排队三类真实小样。",
                    },
                )
            tasks[family] = [item["id"] for item in items]
    return tasks


def t2i_validation_state(db, settings, task_ids: dict[str, Any]) -> dict[str, str]:
    """Read authoritative T2I family validation status under the current runtime fingerprint."""
    from shine.materialprep import runtime as image_runtime

    report = image_runtime.readiness(db, settings, object_info=None)
    fingerprint = str(report.get("fingerprint") or "")
    verified = image_runtime.render_verified_families(db, fingerprint) if fingerprint else {}
    state: dict[str, str] = {}
    for family in (task_ids or {}):
        if family in verified:
            state[family] = "READY"
        elif _task_pending(db, task_ids[family]):
            state[family] = "RUNNING"
        else:
            state[family] = "FAILED"
    return state


EDIT_SAMPLE_MODES = ("I2I", "INPAINT", "MULTIREF", "WARDROBE", "RGBA")


def _runtime_fingerprint(db, settings) -> str:
    from shine.materialprep import runtime as image_runtime

    return str(image_runtime.readiness(db, settings, object_info=None).get("fingerprint") or "")


def _edit_sample_verified(db, fingerprint: str, mode: str) -> bool:
    """Whether this edit mode already left a qualifying real sample (the evidence rule only)."""
    from shine.asset_center.evidence import validated_library_task

    return validated_library_task(db, mode, fingerprint, require_alpha=mode == "RGBA") is not None


def queue_image_edit_validation(factory, settings, *, actor: str = "worker:setup",
                                size: int = 512) -> dict[str, Any]:
    """Register isolated test images and queue every edit-mode validation.

    Covers the asset center's full image capability set beyond T2I (which the
    materialprep family samples already prove): I2I, INPAINT, MULTIREF,
    WARDROBE and RGBA. Each mode gets one real validation sample through the
    same ``create_image_jobs`` ledger the workshop uses, so the basic config
    verifies every mode in one place. Returns ``{mode: [task_id...]}``.

    ``create_image_jobs`` commits its own transaction, so this function manages
    short sessions itself rather than running inside an outer ``begin()`` block
    (which would double-commit and raise "closed transaction").
    """
    from shine.api_asset_center import ImageJobRequest, ImageReference, create_image_jobs
    from shine.asset_center import service

    with factory() as db:
        fingerprint = _runtime_fingerprint(db, settings)
        pending_modes = [mode for mode in EDIT_SAMPLE_MODES if not _edit_sample_verified(db, fingerprint, mode)]
    if not pending_modes:
        return {}

    base_bytes = _solid_png(size, size, (118, 138, 158))
    ref_bytes = _solid_png(size, size, (158, 128, 98))
    mask_bytes = _mask_png(size, size)
    common = dict(
        actor=actor, source_type="generated", license_kind="test", scope="local",
        statement="基础配置出图能力验证用的隔离测试图，非用户素材。",
        subject="image-capability-validation", allowed_project_ids=["*"],
        permitted_uses=["local"], commercial_allowed=False, expires_at=None,
    )
    with factory() as db:
        base_media = service.create_media(
            db, settings, content=base_bytes, filename="shine-edit-validation-base.png",
            kind="image", purpose="reference", **common)
        ref_media = service.create_media(
            db, settings, content=ref_bytes, filename="shine-edit-validation-ref.png",
            kind="image", purpose="reference", **common)
        mask_media = service.create_media(
            db, settings, content=mask_bytes, filename="shine-edit-validation-mask.png",
            kind="image", purpose="mask", **common)
        db.commit()
        base_id, ref_id, mask_id = base_media.id, ref_media.id, mask_media.id

    def ref(media_id: str, order: int, role: str) -> ImageReference:
        return ImageReference(media_id=media_id, order=order, role=role)

    # mode -> (references, mask, transparent). T2I is excluded: its three family
    # samples are validated by the materialprep batch, not the edit workflow.
    specs: dict[str, tuple[list[ImageReference], str | None, bool]] = {
        "I2I": ([ref(base_id, 0, "canvas")], None, False),
        "INPAINT": ([ref(base_id, 0, "canvas")], mask_id, False),
        "MULTIREF": ([ref(base_id, 0, "canvas"), ref(ref_id, 1, "scene")], None, False),
        "WARDROBE": ([ref(base_id, 0, "subject"), ref(ref_id, 1, "garment")], None, False),
        "RGBA": ([], None, True),
    }
    tasks: dict[str, Any] = {}
    for mode in pending_modes:
        references, mask_id, transparent = specs[mode]
        prompt = ("a single red apple centered on a fully transparent background, "
                  "PNG cutout, no backdrop" if mode == "RGBA"
                  else "a calm portrait in soft window light, plain background")
        body = ImageJobRequest(
            idempotency_key=f"setup-edit-{mode.lower()}-{uuid4().hex[:16]}",
            title=f"基础配置 {mode} 能力验证",
            mode=mode,
            prompt=prompt,
            category="other",
            references=references,
            mask_media_id=mask_id,
            output={"width": size, "height": size},
            candidate_count=1,
            validation_only=True,
            transparent=transparent,
        )
        with factory() as db:
            result = create_image_jobs(body=body, settings=settings, db=db)
            tasks[mode] = [item["id"] for item in result.get("items", [])]
    return tasks


def edit_validation_state(db, settings, task_ids: dict[str, Any]) -> dict[str, Any]:
    """Read the authoritative state of each queued edit-mode sample.

    A mode counts as READY only when its real evidence qualifies - the same
    evidence rule the setup card's ``RENDER_VERIFIED`` reads - e.g. RGBA must
    actually output transparent pixels, not merely render an opaque candidate.
    A task that finished but did not satisfy the mode's evidence rule stays
    failed, because no sample of that mode has been proven.
    """
    fingerprint = _runtime_fingerprint(db, settings)
    state: dict[str, Any] = {}
    for mode in (task_ids or {}):
        if mode in EDIT_SAMPLE_MODES and _edit_sample_verified(db, fingerprint, mode):
            state[mode] = "READY"
        elif _task_pending(db, task_ids[mode]):
            state[mode] = "RUNNING"
        else:
            state[mode] = "FAILED"
    return state


def _task_pending(db, ids: list) -> bool:
    from shine.asset_center.models import LibraryRenderTask

    for tid in ids or []:
        row = db.get(LibraryRenderTask, tid)
        if row is not None and row.status in {"QUEUED", "RUNNING", "SUBMITTED", "PENDING"}:
            return True
    return False


def queue_moss_validation(
    factory,
    settings,
    *,
    families: tuple[str, ...] = ("character", "scene", "prop"),
    task_id: str = "",
    actor: str = "worker:setup",
    size: int = 512,
    engine_params: dict[str, Any] | None = None,
    include_refine: bool = True,
) -> dict[str, list[str]]:
    """Queue missing MOSS + Krea 2 T2I family samples and optional Krea 2 I2I refine sample."""
    from fastapi import HTTPException

    from shine.api_asset_center import ImageJobRequest, ImageReference, _capabilities, create_image_jobs
    from shine.asset_center import service
    from shine.materialprep.engines import moss_krea2
    from shine.materialprep.engines.registry import ENGINE_MOSS_KREA2
    from shine.materialprep.service import VALIDATION_BRIEFS

    params = {**moss_krea2.DEFAULT_PARAMS, **(engine_params or {})}
    variant = str(params.get("moss_variant") or "sft")
    fast = bool(params.get("use_moss_fast_lora"))
    variant_tag = f"{variant}-fast" if fast else variant

    with factory() as db:
        caps = _capabilities(db, settings, engine_params=params)["image_capabilities"]
    t2i_cap = caps.get("MOSS_KREA2_T2I") or {}
    i2i_cap = caps.get("MOSS_KREA2_I2I_REFINE") or {}
    # Which samples already exist is an evidence question; whether they may be
    # queued at all is the basic-config card's answer for exactly these parameters.
    verified_families = set(t2i_cap.get("verified_families") or [])
    pending_families = [family for family in families if family not in verified_families]
    need_refine = bool(include_refine and not i2i_cap.get("verified"))
    if not pending_families and not need_refine:
        return {}
    if pending_families and not t2i_cap.get("can_validate"):
        raise HTTPException(
            409,
            {
                "code": "MOSS_KREA2_NOT_VALIDATABLE",
                "message": t2i_cap.get("reason") or "MOSS + Krea 2 尚未准备好，无法排队文生图验证小样。",
            },
        )
    if need_refine and not i2i_cap.get("can_validate"):
        raise HTTPException(
            409,
            {
                "code": "MOSS_KREA2_NOT_VALIDATABLE",
                "message": i2i_cap.get("reason") or "Krea 2 质感精修尚未准备好，无法排队精修验证小样。",
            },
        )

    tasks: dict[str, list[str]] = {}
    suffix = task_id or uuid4().hex[:12]
    for family in pending_families:
        brief = VALIDATION_BRIEFS[family]
        body = ImageJobRequest(
            idempotency_key=f"setup-moss-t2i-{variant_tag}-{family}-{suffix}",
            title=f"基础配置 MOSS ({variant_tag}) {family} 验证小样",
            mode="T2I",
            prompt=str(brief["appearance"]),
            negative_prompt=", ".join(brief.get("avoid") or []),
            category=family,
            output={"width": size, "height": size},
            candidate_count=1,
            validation_only=True,
            image_engine=ENGINE_MOSS_KREA2,
            engine_params=params,
        )
        with factory() as db:
            result = create_image_jobs(body=body, settings=settings, db=db)
            items = result.get("items", [])
            if any(item.get("status") == "BLOCKED_CAPABILITY" for item in items):
                raise HTTPException(
                    409,
                    {
                        "code": "MOSS_KREA2_NOT_VALIDATABLE",
                        "message": "MOSS + Krea 2 运行时或节点合同尚未就绪，无法排队验证小样。",
                    },
                )
            tasks[family] = [item["id"] for item in items]

    if need_refine:
        base_bytes = _solid_png(size, size, (118, 138, 158))
        with factory() as db:
            base_media = service.create_media(
                db,
                settings,
                content=base_bytes,
                filename="shine-moss-refine-validation-base.png",
                kind="image",
                purpose="reference",
                actor=actor,
                source_type="generated",
                license_kind="test",
                scope="local",
                statement="基础配置 MOSS + Krea 2 精修能力验证用的隔离测试图，非用户素材。",
                subject="moss-krea2-capability-validation",
                allowed_project_ids=["*"],
                permitted_uses=["local"],
                commercial_allowed=False,
                expires_at=None,
            )
            db.commit()
            base_id = base_media.id
        body = ImageJobRequest(
            idempotency_key=f"setup-moss-i2i-{suffix}",
            title="基础配置 Krea 2 质感精修验证小样",
            mode="I2I",
            prompt="a calm portrait in soft window light, refined natural texture",
            category="other",
            references=[ImageReference(media_id=base_id, order=0, role="canvas")],
            output={"width": size, "height": size},
            candidate_count=1,
            validation_only=True,
            image_engine=ENGINE_MOSS_KREA2,
        )
        with factory() as db:
            result = create_image_jobs(body=body, settings=settings, db=db)
            items = result.get("items", [])
            if any(item.get("status") == "BLOCKED_CAPABILITY" for item in items):
                raise HTTPException(
                    409,
                    {
                        "code": "MOSS_KREA2_NOT_VALIDATABLE",
                        "message": "Krea 2 精修运行时或节点合同尚未就绪，无法排队验证小样。",
                    },
                )
            tasks["I2I_REFINE"] = [item["id"] for item in items]
    return tasks


def moss_validation_state(
    db,
    settings,
    task_ids: dict[str, Any],
    *,
    engine_params: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Read authoritative MOSS + Krea 2 sample status: which samples really exist."""
    from shine.api_asset_center import _capabilities

    caps = _capabilities(db, settings, engine_params=engine_params)["image_capabilities"]
    verified_families = set((caps.get("MOSS_KREA2_T2I") or {}).get("verified_families") or [])
    refine_ready = bool((caps.get("MOSS_KREA2_I2I_REFINE") or {}).get("verified"))
    state: dict[str, str] = {}
    for key in (task_ids or {}):
        done = refine_ready if key == "I2I_REFINE" else (key in verified_families)
        if done:
            state[key] = "READY"
        elif _task_pending(db, task_ids[key]):
            state[key] = "RUNNING"
        else:
            state[key] = "FAILED"
    return state

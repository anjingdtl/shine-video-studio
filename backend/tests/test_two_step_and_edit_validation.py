"""用户-facing 两步归一（文件齐不齐 / 跑不跑得通）与出图全能力验证。

锁定：能力报告把十几步工程事实归一成两行用户状态；缺文件给出数量与体积，
跑不通给出原因；I2I/INPAINT 验证用隔离测试底图+遮罩，走与素材中心同一台账。
"""

from __future__ import annotations

from shine.comfyops.image_edit_validation import _mask_png, _solid_png
from shine.comfyops.setup_summary import (
    _capability_verdict,
    _two_step_projection,
    capability_report,
)
from shine.security import probe_upload


def test_two_step_missing_files_names_count_and_bytes():
    facts = {"FILES_FOUND": False, "FILES_VERIFIED": False}
    missing = [{"component_id": "c1", "relative_path": "a", "size": 1024 ** 3}]
    proj = _two_step_projection("h3", facts, missing_bytes=1024 ** 3,
                                missing_files=missing, advisories=[])
    assert proj["files"]["state"] == "MISSING"
    assert proj["files"]["missing_count"] == 1
    assert "1 个文件" in proj["files"]["label"]
    assert proj["run"]["state"] == "BLOCKED"
    assert "文件未就绪" in proj["run"]["reason"]


def test_two_step_ready_when_verified_and_rendered():
    facts = {"FILES_FOUND": True, "FILES_VERIFIED": True,
             "INSTANCE_BOUND": True, "WORKFLOW_VALIDATED": True, "RENDER_VERIFIED": True}
    proj = _two_step_projection("image", facts, missing_bytes=0, missing_files=[], advisories=[])
    assert proj["files"]["state"] == "READY"
    assert proj["run"]["state"] == "READY"
    assert proj["run"]["label"] == "已验证可运行"


def test_two_step_run_blocked_names_the_reason():
    facts = {"FILES_FOUND": True, "FILES_VERIFIED": True, "INSTANCE_BOUND": False}
    advisories = [{"code": "VRAM_INSUFFICIENT", "message": "显存不足，需要 15360 MiB"}]
    proj = _two_step_projection("h3", facts, missing_bytes=0, missing_files=[], advisories=advisories)
    assert proj["files"]["state"] == "READY"
    assert proj["run"]["state"] == "BLOCKED"
    assert "显存不足" in proj["run"]["reason"]


def test_two_step_found_but_unverified():
    facts = {"FILES_FOUND": True, "FILES_VERIFIED": False}
    proj = _two_step_projection("h3", facts, missing_bytes=0, missing_files=[], advisories=[])
    assert proj["files"]["state"] == "UNVERIFIED"


def test_two_step_run_mounts_the_authoritative_runtime_verification():
    # 唯一检验链路：机器级运行合同已核对（顶部裁决同一个 runtime_report）时，
    # 「② 运行」必须报已验证可运行，即使本变体的项目方案逐节点核对尚未落库。
    # 修复前这里会报「跑不通」，与顶部「真实制作已就绪」自相矛盾。
    facts = {"FILES_FOUND": True, "FILES_VERIFIED": True, "INSTANCE_BOUND": True,
             "WORKFLOW_VALIDATED": False, "RUNTIME_SERVICES_VERIFIED": True}
    proj = _two_step_projection("h3", facts, missing_bytes=0, missing_files=[], advisories=[])
    assert proj["run"]["state"] == "READY"
    assert proj["run"]["label"] == "已验证可运行"


def test_two_step_candidate_does_not_borrow_baseline_verification():
    # 候选变体不是当前激活的运行配置：RUNTIME_SERVICES_VERIFIED 只在已验收基线
    # 上为真。候选自身方案未核对时仍须如实报跑不通，不能借基线核验冒充就绪。
    facts = {"FILES_FOUND": True, "FILES_VERIFIED": True, "INSTANCE_BOUND": True,
             "WORKFLOW_VALIDATED": False, "RUNTIME_SERVICES_VERIFIED": False}
    proj = _two_step_projection("h3", facts, missing_bytes=0, missing_files=[], advisories=[])
    assert proj["run"]["state"] == "BLOCKED"


def test_capability_verdict_advances_past_node_check_when_runtime_verified():
    # 同一权威信号也驱动「一句话结论 + 唯一下一步」：运行合同已核对时不再停在
    # 「核对运行合同」，而是前进到「真实试镜一次」，与两步投影保持一致。
    facts = {"FILES_FOUND": True, "FILES_VERIFIED": True, "INSTANCE_BOUND": True,
             "WORKFLOW_VALIDATED": False, "RUNTIME_SERVICES_VERIFIED": True,
             "RENDER_VERIFIED": False}
    state, _summary, step = _capability_verdict(
        "h3", facts, missing_bytes=0, has_installation=True, missing_files=[])
    assert state == "READY"
    assert step is not None and step["code"] == "TRIAL_NOT_RUN"


def test_capability_report_carries_two_step(studio):
    client, factory, _tmp, settings = studio
    with factory() as db:
        report = capability_report(db, settings, "relayvsr", installation=None, project_id=None)
    assert "two_step" in report
    assert report["two_step"]["files"]["state"] == "MISSING"
    assert report["two_step"]["run"]["state"] == "BLOCKED"


def test_relayvsr_ready_needs_no_trial_and_h3_trial_never_emits_fake_setup_action():
    from shine.comfyops.setup_summary import _next_action

    relay_facts = {
        "FILES_FOUND": True,
        "FILES_VERIFIED": True,
        "INSTANCE_BOUND": True,
        "WORKFLOW_VALIDATED": True,
        "PRODUCTION_READY": True,
        "RENDER_VERIFIED": False,
    }
    proj = _two_step_projection("relayvsr", relay_facts, missing_bytes=0, missing_files=[], advisories=[])
    assert proj["run"] == {"state": "READY", "label": "已验证可运行"}
    state, msg, step = _capability_verdict(
        "relayvsr", relay_facts, missing_bytes=0, has_installation=True, missing_files=[]
    )
    assert state == "READY"
    assert step is None
    assert "后期成片" in msg

    h3_facts = {
        "FILES_FOUND": True,
        "FILES_VERIFIED": True,
        "INSTANCE_BOUND": True,
        "WORKFLOW_VALIDATED": True,
        "RUNTIME_SERVICES_VERIFIED": True,
        "RENDER_VERIFIED": False,
    }
    _, _, h3_step = _capability_verdict(
        "h3", h3_facts, missing_bytes=0, has_installation=True, missing_files=[]
    )
    caps = {
        "h3": {"key": "h3", "optional": False, "next_step": h3_step},
        "image": {"key": "image", "optional": False, "next_step": None},
        "relayvsr": {"key": "relayvsr", "optional": True, "next_step": None},
    }
    assert _next_action({"choice_required": False}, caps, project_id="proj-1") is None


def test_validation_pngs_are_valid_and_aligned():
    base = _solid_png(64, 64, (10, 20, 30))
    mask = _mask_png(64, 64)
    base_info = probe_upload("image", base, "image/png")
    mask_info = probe_upload("image", mask, "image/png")
    assert (base_info.width, base_info.height) == (64, 64)
    assert (mask_info.width, mask_info.height) == (64, 64)
    # mask 中心白、边缘黑（white=edit, black=preserve）
    import struct
    import zlib

    def _rows(data):
        # 解析 IDAT
        pos = 8
        idat = b""
        while pos < len(data):
            length = struct.unpack(">I", data[pos:pos + 4])[0]
            kind = data[pos + 4:pos + 8]
            if kind == b"IDAT":
                idat += data[pos + 8:pos + 8 + length]
            pos += 12 + length
        raw = zlib.decompress(idat)
        stride = 64 * 4 + 1
        return [raw[y * stride + 1:(y + 1) * stride] for y in range(64)]

    rows = _rows(mask)
    center = rows[32][32 * 4:32 * 4 + 4]
    corner = rows[0][0:4]
    assert center == b"\xff\xff\xff\xff"
    assert corner == b"\x00\x00\x00\xff"


def test_image_capability_is_ready_once_files_bound_and_nodes_verified(studio, monkeypatch):
    """出图能力一旦文件核验、绑定并核对节点通过，即直接 READY 可用，不再拿小样当作未完成待办。"""
    from shine.comfyops import setup_summary
    from shine.comfyops.setup_summary import _next_action
    from shine.materialprep import runtime as image_runtime

    _, factory, _tmp, settings = studio
    verified_families = {"character": "att-1"}

    monkeypatch.setattr(
        setup_summary,
        "_image_binding_state",
        lambda st: {"binding_state": "READY", "recipe": {"state": "READY"}},
    )
    monkeypatch.setattr(
        image_runtime,
        "readiness",
        lambda db, st, object_info=None: {
            "layer": image_runtime.LAYER_GRAPH_VERIFIED,
            "fingerprint": "f" * 64,
            "graph_report": {"complete": True},
            "blockers": [],
        },
    )
    monkeypatch.setattr(
        image_runtime,
        "render_verified_families",
        lambda db, fp: dict(verified_families),
    )
    monkeypatch.setattr(setup_summary, "_component_ids_for", lambda *a, **k: {"qwen"})
    monkeypatch.setattr(
        setup_summary,
        "model_file_presence",
        lambda *a, **k: {"found": [{"component_id": "qwen"}], "missing": []},
    )
    monkeypatch.setattr(
        setup_summary,
        "_verified_components",
        lambda *a, **k: {"verified": {"qwen"}, "in_place": {"qwen"}},
    )

    with factory() as db:
        partial_report = capability_report(db, settings, "image", installation={"root": "r"}, project_id=None)
    assert partial_report["facts"]["WORKFLOW_VALIDATED"] is True
    assert partial_report["facts"]["RENDER_VERIFIED"] is False
    assert partial_report["state"] == "READY"
    assert partial_report["next_step"] is None
    assert partial_report["two_step"]["run"]["state"] == "READY"
    assert _next_action({"choice_required": False}, {"image": partial_report}, project_id=None) is None

    verified_families.update({"scene": "att-2", "prop": "att-3"})
    with factory() as db:
        full_report = capability_report(db, settings, "image", installation={"root": "r"}, project_id=None)
    assert full_report["facts"]["RENDER_VERIFIED"] is True
    assert full_report["facts"]["PRODUCTION_READY"] is True
    assert full_report["state"] == "VERIFIED_RENDER"
    assert full_report["two_step"]["run"]["state"] == "READY"
    assert _next_action({"choice_required": False}, {"image": full_report}, project_id=None) is None

def test_image_production_verdict_is_single_binding_gate_without_re_auditing(studio, monkeypatch):
    """生产的唯一准入事实就是基础配置是否已绑定出图运行时（binding_state == READY）。

    不再在生产阶段重扫磁盘文件、重审工作流合同或要求验证样片：基础配置绑定好后，
    Qwen 与 MOSS 各模式/变体一律直通；未绑定或未生成运行配置时只指向基础配置。"""
    from shine.comfyops import setup_summary
    from shine.comfyops.setup_summary import image_production_verdict, refuse_unprepared_image

    _, factory, _tmp, settings = studio
    binding = {"state": "READY"}
    monkeypatch.setattr(
        setup_summary,
        "_image_binding_state",
        lambda st: {"binding_state": binding["state"], "recipe": {"state": "READY"}},
    )

    with factory() as db:
        ready = image_production_verdict(db, settings)
        assert ready["admitted"] is True
        assert ready["state"] == "READY"
        assert ready["next_step"] is None

        moss_ready = image_production_verdict(
            db, settings, engine_params={"moss_variant": "base", "use_moss_fast_lora": False},
        )
        assert moss_ready["admitted"] is True
        assert moss_ready["key"] == "moss_base"
        assert moss_ready["modes"]["T2I"]["admitted"] is True
        assert moss_ready["modes"]["I2I"]["admitted"] is True

        binding["state"] = "PENDING_RECIPE"
        pending = image_production_verdict(db, settings)
        assert pending["admitted"] is False
        assert pending["next_step"]["label"] == "完善本机运行配置"
        assert refuse_unprepared_image(pending) == (
            "出图运行时已绑定，尚需在基础配置完善本机运行配置。下一步：完善本机运行配置（基础配置）。"
        )

        binding["state"] = "NOT_BOUND"
        missing = image_production_verdict(db, settings)
        assert missing["admitted"] is False
        assert missing["state"] == "MISSING"
        assert missing["next_step"]["label"] == "前往基础配置"

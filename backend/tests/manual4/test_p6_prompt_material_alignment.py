"""Regression tests for Manual4 Stage 1/2/3 prompt-material alignment and Chinese-numbered H3 scripts."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from fastapi.testclient import TestClient

from shine.foundation.director_styles import compose_material_image_prompt
from shine.manual4.h3.spec_review import evaluate_prompt_reference_alignment
from shine.manual4.storyboard.parser import chunk_storyboard_text, match_shot_heading
from tests.manual4.test_p4_production import _setup_m4_client

LOCAL_ACTION_HEADERS = {"x-shine-local-action": "1"}


def _minimal_png(width: int = 32, height: int = 32, rgb: tuple[int, int, int] = (40, 80, 120)) -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def _setup_m4_app(tmp_path: Path):
    app, _data_dir = _setup_m4_client(tmp_path)
    return app


def _jiangnan_style_markdown() -> str:
    shots = [
        ("二", 1, "临河街道 → 回廊入口收伞", "holding an oil-paper umbrella", "walking along a wet stone street"),
        ("三", 2, "回廊漫步", "carrying a folded oil-paper umbrella", "walking slowly through a wooden corridor"),
        ("四", 3, "回廊出口张望 → 撑伞", "holding an oil-paper umbrella", "opening the umbrella at the exit"),
        ("五", 4, "过露天河岸 → 拾级登桥", "holding an open oil-paper umbrella", "climbing stone steps to the bridge"),
        (
            "六",
            5,
            "桥中驻足 → 烟雨河面收尾",
            "holding an open oil-paper umbrella",
            "pausing at the center of the bridge",
        ),
    ]
    blocks = [
        "# 江南水乡雨夜漫步 · MiniMax-H3 `ref2va` 重构分镜脚本",
        "",
        "## 一、 工作流与核心重构说明",
        "",
        "1. 引入独立人物锚点 (`<Subject 1>`)，在全部 5 个镜头中统一作为 `<Subject 1>` 传入。",
        "",
        "---",
        "",
    ]
    for cn, idx, title, umb, action in shots:
        blocks.extend(
            [
                f"## {cn}、 镜 {idx} · {title}（5s）",
                "",
                "* **参考图配置**：`<Subject 1>` = 人物定妆参考图",
                f"* **核心动作**：{title}",
                "",
                "```text",
                "subject_definitions:",
                (
                    "<Subject 1> is the young woman from the reference image: "
                    f"plain linen dress, black hair in a low bun secured by a wooden hairpin, {umb}."
                ),
                "",
                "summary:",
                f"[reference generation] A 5-second shot of <Subject 1> {action}.",
                "",
                "retention_analysis:",
                "<Subject 1> (appears in [Shot 1]): fully_preserved - facial identity, hairstyle, plain linen dress.",
                "",
                "detailed_description:",
                (
                    "Live-action cinematic Chinese Jiangnan water-town realism, deep midnight rainy night.\n"
                    f"[Shot 1] <Subject 1> is {action} under fine rain in a cool desaturated ink-grey palette."
                ),
                "",
                "overall_soundscape:",
                "Steady fine rain pattering on stone slabs and the oil-paper umbrella.",
                "",
                "non_diegetic_music:",
                "None.",
                "```",
                "",
                "---",
                "",
            ]
        )
    return "\n".join(blocks)


def test_chinese_section_headings_and_chunk_boundaries():
    assert match_shot_heading("## 二、 镜 1 · 临河街道 → 回廊入口收伞（5s）") == (
        None,
        1,
        " · 临河街道 → 回廊入口收伞（5s）",
    )
    assert match_shot_heading("## 三、镜 2 · 回廊漫步（5s）") == (None, 2, " · 回廊漫步（5s）")
    assert match_shot_heading("## 一、 工作流与核心重构说明") is None

    doc = _jiangnan_style_markdown()
    chunks = chunk_storyboard_text(doc, max_chunk_chars=1200)
    assert len(chunks) >= 3
    for ch in chunks[1:]:
        first_line = ch.text.lstrip("\n").splitlines()[0]
        assert first_line.startswith("## "), f"chunk sliced mid-section: {first_line!r}"


def _create_m4_project(client: TestClient, title: str) -> str:
    resp = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL_ACTION_HEADERS,
        json={"title": title, "max_shot_seconds": 15.0},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_literary_pipeline_storyboard_and_prompts_modes_unify_subject_and_prefill_verbatim(tmp_path: Path):
    doc = _jiangnan_style_markdown()
    app = _setup_m4_app(tmp_path)

    with TestClient(app) as client:
        for mode in ("storyboard", "prompts"):
            pid = _create_m4_project(client, f"江南文学复核-{mode}")

            imp = client.post(
                f"/api/v1/manual4/projects/{pid}/storyboard/import",
                headers=LOCAL_ACTION_HEADERS,
                data={"text": doc, "filename": "jiangnan_v2.md", "import_mode": mode},
            )
            assert imp.status_code == 201, imp.text
            draft = imp.json()["draft"]
            shots = draft["payload"]["episodes"][0]["shots"]
            assert len(shots) == 5
            assert [s["target_seconds"] for s in shots] == [5.0] * 5
            assert all(s["source_prompt_verbatim_verified"] is True for s in shots)
            assert all(s["source_prompt_text"].startswith("subject_definitions:\n<Subject 1> is ") for s in shots)
            assert all(s["source_prompt_text"].endswith("non_diegetic_music:\nNone.") for s in shots)
            assert all("参考图配置" not in s["source_prompt_text"] for s in shots)
            assert all(
                any(a["family"] == "character" and a["name"] == "<Subject 1>" for a in s["requested_assets"])
                for s in shots
            )
            assert all(any(a["family"] == "scene" for a in s["requested_assets"]) for s in shots)
            assert all(any(a["family"] == "prop" for a in s["requested_assets"]) for s in shots)

            conf = client.post(
                f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
                headers=LOCAL_ACTION_HEADERS,
                json={"expected_revision": draft["revision"]},
            )
            assert conf.status_code == 200, conf.text
            assert conf.json()["requirements_count"] >= 3
            assert conf.json()["prefilled_prompts"] == [f"ep01-s0{i}" for i in range(1, 6)]

            mats = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
            req_families = {r["family"] for r in mats["requirements"]}
            assert {"character", "scene", "prop"}.issubset(req_families)
            req = next(
                r
                for r in mats["requirements"]
                if r["family"] == "character" and r["entity_name"] == "<Subject 1>"
            )
            assert len(req["shot_ids"]) == 5
            assert "plain linen dress" in req["description"]

            # T2I prompt composer omits raw <Subject 1> placeholder when visual description is present
            composed = compose_material_image_prompt(
                req["family"],
                subject=req["entity_name"],
                variant=req["variant_name"],
                description=req["description"],
            )
            assert "<Subject 1>" not in composed["prompt"]
            assert "plain linen dress" in composed["prompt"]

            # Promote single character master -> binds to all 5 shots
            up = client.post(
                f"/api/v1/manual4/projects/{pid}/assets/upload",
                headers=LOCAL_ACTION_HEADERS,
                data={"family": "character", "entity_name": "<Subject 1>", "requirement_id": req["id"]},
                files={"file": ("woman.png", _minimal_png(), "image/png")},
            )
            assert up.status_code == 200
            prom = client.post(
                f"/api/v1/manual4/projects/{pid}/assets/{up.json()['asset']['id']}/promote",
                headers=LOCAL_ACTION_HEADERS,
                json={"requirement_id": req["id"]},
            )
            assert prom.status_code == 200
            assert len(prom.json()["bound_shots"]) == 5

            # Stage 3 state: all 5 shots have prefilled drafts AND aligned <Subject 1>
            prod = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
            ep_shots = prod["episodes"][0]["shots"]
            assert len(ep_shots) == 5
            for sh in ep_shots:
                assert sh["prompt_reference_alignment"]["status"] == "aligned"
                assert sh["prompt_reference_alignment"]["unresolved_labels"] == []
                assert sh["prompt_reference_alignment"]["unreferenced_bindings"] == []
                assert not any(w["code"] in {"H3_LABELS", "H3_UNUSED_BINDING"} for w in sh["active_prompt"]["warnings"])

            # Stage 3 bulk prompt parse also matches 5/5 deterministically with aligned badges
            parsed_bulk = client.post(
                f"/api/v1/manual4/projects/{pid}/prompts/bulk-parse",
                headers=LOCAL_ACTION_HEADERS,
                data={"text": doc, "filename": "jiangnan_v2.md"},
            )
            assert parsed_bulk.status_code == 200, parsed_bulk.text
            bulk_body = parsed_bulk.json()
            assert bulk_body["summary"]["extractor"] == "deterministic"
            assert bulk_body["summary"]["matched_count"] == 5
            assert bulk_body["summary"]["mismatch_count"] == 0
            assert all(seg["verbatim_verified"] for seg in bulk_body["segments"])
            assert all(seg["reference_alignment"]["status"] == "aligned" for seg in bulk_body["segments"])

            # Batch freeze + snapshot preview (literary-stage check without GPU render)
            frozen = client.post(
                f"/api/v1/manual4/projects/{pid}/prompts/batch-freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"items": [{"shot_id": sh["id"]} for sh in ep_shots]},
            )
            assert frozen.status_code == 200
            assert len(frozen.json()["frozen_shot_ids"]) == 5
            assert frozen.json()["errors"] == []

            snap = client.post(
                f"/api/v1/manual4/projects/{pid}/production/snapshot/preview",
                headers=LOCAL_ACTION_HEADERS,
                json={"scope_kind": "project", "provider": "mock"},
            )
            assert snap.status_code == 200, snap.text
            snap_items = snap.json()["items"]
            assert len(snap_items) == 5
            assert all(it["prompt_reference_alignment"]["status"] == "aligned" for it in snap_items)


def test_stage3_live_alignment_refresh_unused_bindings_continuity_and_readiness(tmp_path: Path):
    app = _setup_m4_app(tmp_path)
    with TestClient(app) as client:
        pid = _create_m4_project(client, "三原则对齐动态刷新测试")

        payload = {
            "episodes": [
                {
                    "episode_no": 1,
                    "episode_code": "ep01",
                    "title": "第 1 集",
                    "target_total_seconds": 10,
                    "shots": [
                        {
                            "episode_code": "ep01",
                            "shot_no": 1,
                            "shot_code": "ep01-s01",
                            "target_seconds": 5,
                            "summary": "回廊入口",
                            "dialogue": [],
                            "requested_assets": [{"family": "scene", "name": "回廊入口", "variant": ""}],
                        },
                        {
                            "episode_code": "ep01",
                            "shot_no": 2,
                            "shot_code": "ep01-s02",
                            "target_seconds": 5,
                            "summary": "石桥延续",
                            "dialogue": [],
                            "requested_assets": [{"family": "character", "name": "林晚", "variant": ""}],
                            "continuity_mode": "last_frame",
                        },
                    ],
                }
            ],
            "ambiguities": [],
            "extractor": "manual",
        }
        saved = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"payload": payload},
        ).json()["draft"]
        assert (
            client.post(
                f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
                headers=LOCAL_ACTION_HEADERS,
                json={"expected_revision": saved["revision"]},
            ).status_code
            == 200
        )

        mats = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        scene_req = next(r for r in mats["requirements"] if r["family"] == "scene")
        char_req = next(r for r in mats["requirements"] if r["family"] == "character")

        scene_asset = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "scene", "entity_name": "回廊入口", "requirement_id": scene_req["id"]},
            files={"file": ("corridor.png", _minimal_png(rgb=(10, 20, 30)), "image/png")},
        ).json()["asset"]
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{scene_asset['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={"requirement_id": scene_req["id"]},
        ).status_code == 200

        char_asset = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": char_req["id"]},
            files={"file": ("linwan.png", _minimal_png(rgb=(90, 50, 40)), "image/png")},
        ).json()["asset"]
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{char_asset['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={"requirement_id": char_req["id"]},
        ).status_code == 200

        prod0 = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        s1, s2 = prod0["episodes"][0]["shots"]

        # Save draft on s1 referencing <Subject 1> while ONLY scene (<Picture 1>) is bound -> mismatch
        p1 = (
            "subject_definitions:\n<Subject 1> is the young woman.\n\n"
            "detailed_description:\n<Subject 1> walks under the eaves.\n\n"
            "overall_soundscape:\nRain on stone.\n\nnon_diegetic_music:\nNone."
        )
        assert client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1['id']}/prompt/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": p1},
        ).status_code == 200

        prod1 = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        s1_state = prod1["episodes"][0]["shots"][0]
        assert s1_state["prompt_reference_alignment"]["status"] == "mismatch"
        assert s1_state["prompt_reference_alignment"]["unresolved_labels"] == ["<Subject 1>"]
        assert any(w["code"] == "H3_LABELS" for w in s1_state["active_prompt"]["warnings"])

        # Bind char_asset alongside scene_asset -> WITHOUT re-saving draft, live warnings refresh to partial
        assert client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1['id']}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={"bindings": [{"asset_version_id": scene_asset["id"]}, {"asset_version_id": char_asset["id"]}]},
        ).status_code == 200

        prod2 = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        s1_state2 = prod2["episodes"][0]["shots"][0]
        assert s1_state2["prompt_reference_alignment"]["status"] == "partial"
        assert s1_state2["prompt_reference_alignment"]["unresolved_labels"] == []
        assert [u["h3_label"] for u in s1_state2["prompt_reference_alignment"]["unreferenced_bindings"]] == [
            "<Picture 2>"
        ]
        assert not any(w["code"] == "H3_LABELS" for w in s1_state2["active_prompt"]["warnings"])
        assert any(w["code"] == "H3_UNUSED_BINDING" for w in s1_state2["active_prompt"]["warnings"])

        # Remove unused scene -> aligned immediately without re-saving draft
        assert client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1['id']}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={"bindings": [{"asset_version_id": char_asset["id"]}]},
        ).status_code == 200

        prod3 = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        s1_state3 = prod3["episodes"][0]["shots"][0]
        assert s1_state3["prompt_reference_alignment"]["status"] == "aligned"
        assert not any(w["code"] in {"H3_LABELS", "H3_UNUSED_BINDING"} for w in s1_state3["active_prompt"]["warnings"])

        # Shot 2 has continuity_mode=last_frame + 1 bound char (<Subject 1>):
        # latent-hold keeps shot 1's tail rows without binding a <Picture 2> pixel guide.
        p2 = (
            "subject_definitions:\n<Subject 1> is the young woman.\n\n"
            "detailed_description:\nContinuing smoothly, <Subject 1> steps onto the bridge.\n\n"
            "overall_soundscape:\nRain on canal.\n\nnon_diegetic_music:\nNone."
        )
        fr2 = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": p2},
        )
        assert fr2.status_code == 200
        assert not any(w["code"] == "H3_LABELS" for w in fr2.json()["prompt"]["warnings"])
        s2_state = fr2.json()["state"]["episodes"][0]["shots"][1]
        assert s2_state["prompt_reference_alignment"]["status"] == "aligned"

        # Freeze s1 too -> readiness marks both frozen; changing s1 bindings invalidates readiness via same adjudicator
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s1['id']}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        ).status_code == 200
        ov_ok = client.get(f"/api/v1/manual4/projects/{pid}/overview").json()
        prod_stage_ok = next(st for st in ov_ok["readiness"]["stages"] if st["key"] == "production")
        assert not any(b["code"] == "M4_SHOT_PROMPT_NOT_FROZEN" for b in prod_stage_ok["blockers"])

        # Mutate s1 binding -> frozen prompt invalidated and readiness immediately reflects it
        assert client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1['id']}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={"bindings": [{"asset_version_id": char_asset["id"]}, {"asset_version_id": scene_asset["id"]}]},
        ).status_code == 200
        ov_stale = client.get(f"/api/v1/manual4/projects/{pid}/overview").json()
        prod_stage_stale = next(st for st in ov_stale["readiness"]["stages"] if st["key"] == "production")
        assert any(
            b["code"] == "M4_SHOT_PROMPT_NOT_FROZEN" and b.get("shot_code") == "ep01-s01"
            for b in prod_stage_stale["blockers"]
        )


def test_evaluate_prompt_reference_alignment_handles_slot_mismatch():
    manifest = [
        {
            "asset_version_id": "a1",
            "h3_label": "<Subject 1>",
            "image_slot": 1,
            "family": "character",
            "entity_name": "林晚",
            "role_label": "林晚",
            "use_as": "image",
        },
        {
            "asset_version_id": "a2",
            "h3_label": "<Picture 2>",
            "image_slot": 2,
            "family": "scene",
            "entity_name": "石桥",
            "role_label": "石桥",
            "use_as": "image",
        },
    ]
    res = evaluate_prompt_reference_alignment(
        "subject_definitions:\n<Subject 1> is shown in <Picture 2>.\ndetailed_description:\n<Subject 1> walks.",
        manifest,
    )
    assert res["status"] == "mismatch"
    assert len(res["slot_mismatches"]) == 1
    assert res["slot_mismatches"][0]["expected_picture_label"] == "<Picture 1>"


def test_preamble_picture_anchors_and_llm_descriptions_extract_all_three_families(tmp_path: Path):
    import json

    app = _setup_m4_app(tmp_path)
    doc = (
        "# 雨夜测试脚本\n\n"
        "### 场景设定\n"
        "- 青石长街：夜雨反光的江南老街，两侧挂暖黄灯笼。\n\n"
        "### 道具清单\n"
        "- 油纸伞：桐油半透明竹骨伞。\n\n"
        "## 一、 镜 1 · 青石长街（5s）\n"
        "* **参考图配置**：`<Picture 2>` = 青石长街\n\n"
        "```text\n"
        "subject_definitions:\n"
        "<Subject 1>: 林晚\n"
        "<Picture 2>: 青石长街\n"
        "detailed_description:\n"
        "<Subject 1> 撑着油纸伞走过青石长街。\n"
        "overall_soundscape:\n"
        "细雨滴答。\n"
        "non_diegetic_music:\n"
        "None.\n"
        "```\n"
    )
    with TestClient(app) as client:
        # 1. Deterministic prompts mode extracts character + scene + prop + preamble description
        pid_det = _create_m4_project(client, "序言与Picture确定性抽取")
        imp = client.post(
            f"/api/v1/manual4/projects/{pid_det}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": doc, "filename": "preamble.md", "import_mode": "prompts"},
        )
        assert imp.status_code == 201, imp.text
        draft = imp.json()["draft"]
        assets = draft["payload"]["episodes"][0]["shots"][0]["requested_assets"]
        assert {(a["family"], a["name"]) for a in assets} >= {
            ("character", "林晚"),
            ("scene", "青石长街"),
            ("prop", "油纸伞"),
        }
        conf = client.post(
            f"/api/v1/manual4/projects/{pid_det}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": draft["revision"]},
        )
        assert conf.status_code == 200
        mats = client.get(f"/api/v1/manual4/projects/{pid_det}/materials/requirements").json()["requirements"]
        scene_req = next(r for r in mats if r["family"] == "scene" and r["entity_name"] == "青石长街")
        assert "暖黄灯笼" in scene_req["description"]

        # 2. LLM mode receives document_preamble + shot_heading + outside_notes and persists description
        captured_inputs: list[dict] = []

        def fake_llm(batch_json: str):
            data = json.loads(batch_json)
            captured_inputs.append(data)
            return {
                "shots": [
                    {
                        "segment_index": 0,
                        "summary": "林晚撑油纸伞走过青石长街",
                        "requested_assets": [
                            {
                                "family": "character",
                                "name": "林晚",
                                "variant": "",
                                "description": "黑发低盘发素布长裙女子",
                            },
                            {
                                "family": "scene",
                                "name": "青石长街",
                                "variant": "",
                                "description": "湿润青石板与暖黄灯笼",
                            },
                            {
                                "family": "prop",
                                "name": "油纸伞",
                                "variant": "",
                                "description": "半透明竹骨油纸伞",
                            },
                        ],
                        "dialogue": [],
                    }
                ]
            }

        app.state.m4_llm_responder = fake_llm
        pid_llm = _create_m4_project(client, "LLM上下文三类抽取")
        imp2 = client.post(
            f"/api/v1/manual4/projects/{pid_llm}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": doc, "filename": "preamble.md", "import_mode": "prompts", "use_llm": "true"},
        )
        assert imp2.status_code == 201, imp2.text
        assert captured_inputs and "青石长街" in captured_inputs[0].get("document_preamble", "")
        assert captured_inputs[0]["segments"][0].get("shot_heading")
        draft2 = imp2.json()["draft"]
        assert client.post(
            f"/api/v1/manual4/projects/{pid_llm}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": draft2["revision"]},
        ).status_code == 200
        mats2 = client.get(f"/api/v1/manual4/projects/{pid_llm}/materials/requirements").json()["requirements"]
        prop_req = next(r for r in mats2 if r["family"] == "prop" and r["entity_name"] == "油纸伞")
        assert "竹骨油纸伞" in prop_req["description"]


def test_stage2_create_material_requirement_and_stage4_open_delivery_folder(tmp_path: Path, monkeypatch):
    from shine.manual4.storage.files import store_m4_bytes
    from shine.manual4.storage.models import M4Delivery, M4EpisodePlan

    app = _setup_m4_app(tmp_path)
    revealed: list[Path] = []
    monkeypatch.setattr(
        "shine.foundation.folder_reveal.reveal_file_in_explorer",
        lambda p: (revealed.append(p) or p.resolve()),
    )

    with TestClient(app) as client:
        pid = _create_m4_project(client, "阶段二新增素材与阶段四打开文件夹")
        payload = {
            "episodes": [
                {
                    "episode_no": 1,
                    "episode_code": "ep01",
                    "title": "第 1 集",
                    "target_total_seconds": 5,
                    "shots": [
                        {
                            "episode_code": "ep01",
                            "shot_no": 1,
                            "shot_code": "ep01-s01",
                            "target_seconds": 5,
                            "summary": "雨夜街头",
                            "dialogue": [],
                            "requested_assets": [{"family": "character", "name": "林晚", "variant": ""}],
                        }
                    ],
                }
            ],
            "ambiguities": [],
            "extractor": "manual",
        }
        saved = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"payload": payload},
        ).json()["draft"]
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": saved["revision"]},
        ).status_code == 200

        mats0 = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        shot_id = mats0["shots"][0]["id"]
        mat_stage_blockers = next(
            s["blockers"] for s in mats0["readiness"]["stages"] if s["key"] == "materials"
        )
        assert any("[人物]林晚" in b["message"] for b in mat_stage_blockers)

        # Create a new prop requirement directly in Stage 2
        created = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/requirements",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "family": "prop",
                "entity_name": "古铜灯笼",
                "description": "雕花铜框暖黄纸灯笼",
                "shot_ids": [shot_id],
            },
        )
        assert created.status_code == 201, created.text
        req_id = created.json()["requirement_id"]
        assert created.json()["restored"] is False

        # Duplicate active creation returns 409
        dup = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/requirements",
            headers=LOCAL_ACTION_HEADERS,
            json={"family": "prop", "entity_name": "古铜灯笼", "shot_ids": [shot_id]},
        )
        assert dup.status_code == 409
        assert dup.json()["detail"]["code"] == "M4_REQUIREMENT_ALREADY_EXISTS"

        # Decline then recreate restores existing requirement cleanly
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{req_id}/decline",
            headers=LOCAL_ACTION_HEADERS,
            json={"reason": "暂跳过"},
        ).status_code == 200
        restored = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/requirements",
            headers=LOCAL_ACTION_HEADERS,
            json={"family": "prop", "entity_name": "古铜灯笼", "shot_ids": [shot_id]},
        )
        assert restored.status_code == 201
        assert restored.json()["restored"] is True
        assert restored.json()["requirement_id"] == req_id

        # Upload & promote -> automatically binds to the chosen shot
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "prop", "entity_name": "古铜灯笼", "requirement_id": req_id},
            files={"file": ("lantern.png", _minimal_png(), "image/png")},
        )
        assert up.status_code == 200
        prom = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up.json()['asset']['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={"requirement_id": req_id},
        )
        assert prom.status_code == 200
        assert prom.json()["bound_shots"] == [shot_id]

        # Stage 4 open delivery folder
        rel_path, digest, abs_path = store_m4_bytes(
            app.state.m4_root, pid, "deliveries", "ep01_v1.mp4", b"\x00\x00\x00\x18ftypmp42"
        )
        with app.state.m4_session_factory() as mdb:
            ep = mdb.query(M4EpisodePlan).filter_by(project_id=pid).one()
            deliv = M4Delivery(
                project_id=pid,
                run_id="run-open-folder-test",
                episode_id=ep.id,
                version=1,
                idempotency_key="open-folder-test-v1",
                status="DELIVERED",
                shots_digest="a" * 64,
                storage_path=rel_path,
                sha256=digest,
            )
            mdb.add(deliv)
            mdb.commit()
            deliv_id = deliv.id

        opened = client.post(
            f"/api/v1/manual4/projects/{pid}/deliveries/{deliv_id}/open-folder",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert opened.status_code == 200, opened.text
        assert Path(opened.json()["file"]) == abs_path.resolve()
        assert Path(opened.json()["folder"]) == abs_path.resolve().parent
        assert len(revealed) == 1

        missing = client.post(
            f"/api/v1/manual4/projects/{pid}/deliveries/non-existent/open-folder",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert missing.status_code == 404


def test_stage1_prompt_passthrough_and_non_contiguous_multi_shot_schedule(tmp_path: Path):
    app = _setup_m4_app(tmp_path)
    unfenced_doc = (
        "第1集：雨夜\n"
        "第1镜（5s）\n"
        "subject_definitions:\n"
        "<Subject 1>: 林晚\n"
        "detailed_description:\n"
        "<Subject 1> walks down the wet stone street.\n"
        "overall_soundscape:\n"
        "Rain.\n"
        "non_diegetic_music:\n"
        "None.\n\n"
        "第2镜（5s）：普通分镜正文描述林晚穿过木质回廊。\n"
        "人物：林晚\n\n"
        "第3镜（5s）：林晚登上石桥远望河面。\n"
        "人物：林晚\n"
    )
    with TestClient(app) as client:
        pid = _create_m4_project(client, "阶段一透传与多镜勾选排片测试")
        imp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": unfenced_doc, "filename": "mixed.txt", "import_mode": "storyboard"},
        )
        assert imp.status_code == 201, imp.text
        draft = imp.json()["draft"]
        conf = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": draft["revision"]},
        )
        assert conf.status_code == 200, conf.text

        # Promote one character asset -> binds all 3 shots
        mats = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        char_req = next(r for r in mats["requirements"] if r["family"] == "character")
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": char_req["id"]},
            files={"file": ("linwan.png", _minimal_png(), "image/png")},
        )
        assert up.status_code == 200
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up.json()['asset']['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={"requirement_id": char_req["id"]},
        ).status_code == 200

        # Stage 3 state: Shot 1 (unfenced H3) auto-persisted as DRAFT; Shot 2 & 3 pass through stage1 summary cleanly
        prod = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        shots = prod["episodes"][0]["shots"]
        assert len(shots) == 3
        assert shots[0]["stage1_prompt_origin"] == "source_prompt"
        assert "subject_definitions:" in shots[0]["draft_prompt"]["prompt_text"]
        assert shots[1]["stage1_prompt_origin"] == "storyboard_summary"
        assert "普通分镜正文描述林晚穿过木质回廊" in shots[1]["stage1_source_prompt"]
        assert shots[2]["stage1_prompt_origin"] == "storyboard_summary"
        assert "林晚登上石桥远望河面" in shots[2]["stage1_source_prompt"]

        # Freeze ONLY shot 1 (already DRAFT from Stage 1) and shot 3 (using stage1_source_prompt), leave shot 2 unfrozen
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{shots[0]['id']}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        ).status_code == 200
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{shots[2]['id']}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": shots[2]["stage1_source_prompt"]},
        ).status_code == 200

        snap = client.post(
            f"/api/v1/manual4/projects/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "shot",
                "scope_target_ids": [shots[0]["id"], shots[2]["id"]],
                "provider": "mock",
            },
        )
        assert snap.status_code == 200, snap.text
        assert [it["shot_code"] for it in snap.json()["items"]] == ["ep01-s01", "ep01-s03"]

        # If shot 3 is last_frame while shot 2 is skipped & has no PASSED job, must refuse (never chain to shot 1)
        assert client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{shots[2]['id']}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"continuity_mode": "last_frame"},
        ).status_code == 200
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{shots[2]['id']}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": shots[2]["stage1_source_prompt"]},
        ).status_code == 200
        blocked_snap = client.post(
            f"/api/v1/manual4/projects/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "shot",
                "scope_target_ids": [shots[0]["id"], shots[2]["id"]],
                "provider": "mock",
            },
        )
        assert blocked_snap.status_code == 409
        assert blocked_snap.json()["detail"]["code"] == "M4_CONTINUITY_SOURCE_MISSING"


def test_stage4_delivery_state_shot_preview_media_and_retake_adjudicator(tmp_path: Path):
    from shine.manual4.storage.files import store_m4_bytes
    from shine.manual4.storage.models import M4Job, M4ProductionRun

    app = _setup_m4_app(tmp_path)
    with TestClient(app) as client:
        pid = _create_m4_project(client, "阶段四单镜预览与重制裁决")
        payload = {
            "episodes": [
                {
                    "episode_no": 1,
                    "episode_code": "ep01",
                    "title": "第 1 集",
                    "target_total_seconds": 5,
                    "shots": [
                        {
                            "episode_code": "ep01",
                            "shot_no": 1,
                            "shot_code": "ep01-s01",
                            "target_seconds": 5,
                            "summary": "林晚撑油纸伞走过青石长街",
                            "dialogue": [],
                            "requested_assets": [{"family": "character", "name": "林晚", "variant": ""}],
                        }
                    ],
                }
            ],
            "ambiguities": [],
            "extractor": "manual",
        }
        saved = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"payload": payload},
        ).json()["draft"]
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": saved["revision"]},
        ).status_code == 200

        mats = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        req = mats["requirements"][0]
        shot_id = mats["shots"][0]["id"]
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            files={"file": ("linwan.png", _minimal_png(rgb=(20, 30, 40)), "image/png")},
            data={"family": "character", "entity_name": "林晚", "requirement_id": req["id"]},
        ).json()["asset"]
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={"requirement_id": req["id"]},
        ).status_code == 200
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{shot_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": "林晚撑油纸伞走过青石长街"},
        ).status_code == 200

        # Create a run & mark its job PASSED with stored video bytes
        created_run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "shot",
                "scope_target_ids": [shot_id],
                "variant_id": "h3-ref2va-int8-convrot",
                "accelerator_id": "native20",
                "resolution_scale": 0.5,
                "seed": 88,
                "provider": "mock",
            },
        )
        assert created_run.status_code == 201, created_run.text
        run_id = created_run.json()["run"]["id"]
        job_id = created_run.json()["run"]["jobs"][0]["id"]
        rel_path, digest, _abs = store_m4_bytes(
            app.state.m4_root, pid, "jobs", "ep01-s01.mp4", b"\x00\x00\x00\x18ftypmp42preview-bytes"
        )
        with app.state.m4_session_factory() as m4_db:
            run_row = m4_db.get(M4ProductionRun, run_id)
            job_row = m4_db.get(M4Job, job_id)
            assert run_row is not None and job_row is not None
            run_row.status = "COMPLETED"
            job_row.status = "PASSED"
            job_row.output_storage_path = rel_path
            job_row.output_sha256 = digest
            job_row.measured_duration_s = 5.0
            job_row.measured_width = 832
            job_row.measured_height = 480
            m4_db.commit()

        dstate = client.get(f"/api/v1/manual4/projects/{pid}/delivery/state").json()
        assert dstate["has_active_run"] is False
        shot_info = dstate["episodes"][0]["shots"][0]
        assert shot_info["summary"] == "林晚撑油纸伞走过青石长街"
        assert shot_info["can_retake"] is True
        assert shot_info["retake_blocker"] is None
        passed = shot_info["passed_jobs"][0]
        assert passed["media_url"] == f"/api/v1/manual4/projects/{pid}/jobs/{job_id}/media"
        assert passed["measured_width"] == 832
        assert passed["measured_height"] == 480
        assert passed["run_config"]["seed"] == 88
        assert passed["run_config"]["provider"] == "mock"

        # Media URL streams the exact stored video bytes
        media_resp = client.get(passed["media_url"])
        assert media_resp.status_code == 200
        assert media_resp.content == b"\x00\x00\x00\x18ftypmp42preview-bytes"

        # Trigger single-shot retake through the existing single executor using run_config
        retake_body = {
            **passed["run_config"],
            "scope_kind": "shot",
            "scope_target_ids": [shot_id],
            "seed": passed["run_config"]["seed"] + 1,
        }
        retake_resp = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{shot_id}/retake",
            headers=LOCAL_ACTION_HEADERS,
            json=retake_body,
        )
        assert retake_resp.status_code == 201, retake_resp.text
        retake_run_id = retake_resp.json()["run"]["id"]
        retake_job_id = retake_resp.json()["run"]["jobs"][0]["id"]

        dstate_active = client.get(f"/api/v1/manual4/projects/{pid}/delivery/state").json()
        assert dstate_active["has_active_run"] is True
        shot_active = dstate_active["episodes"][0]["shots"][0]
        assert shot_active["can_retake"] is False
        assert shot_active["retake_blocker"]["code"] == "M4_RUN_ALREADY_ACTIVE"
        assert shot_active["latest_job"]["status"] == "QUEUED"
        assert len(shot_active["passed_jobs"]) == 1  # historical passed clip preserved

        # Cancel run & mark latest job NEEDS_REVIEW -> adjudicator refuses blind retake
        with app.state.m4_session_factory() as m4_db:
            r2 = m4_db.get(M4ProductionRun, retake_run_id)
            j2 = m4_db.get(M4Job, retake_job_id)
            assert r2 is not None and j2 is not None
            r2.status = "FAILED"
            j2.status = "NEEDS_REVIEW"
            m4_db.commit()

        dstate_review = client.get(f"/api/v1/manual4/projects/{pid}/delivery/state").json()
        assert dstate_review["has_active_run"] is False
        shot_review = dstate_review["episodes"][0]["shots"][0]
        assert shot_review["can_retake"] is False
        assert shot_review["retake_blocker"]["code"] == "M4_SHOT_NEEDS_REVIEW"


def test_stage4_manual_shot_combination_assembly_and_honest_readiness(tmp_path: Path):
    from shine.manual4.materials.probe import make_mp4_fixture
    from shine.manual4.storage.files import store_m4_bytes
    from shine.manual4.storage.models import M4Job, M4ProductionRun

    app = _setup_m4_app(tmp_path)
    seen_clip_orders: list[list[str]] = []

    def _stub_asm(*, episode_code, clips, **_kw):
        seen_clip_orders.append([c.shot_code for c in clips])
        return {
            "bytes": make_mp4_fixture(duration_s=10.0, width=672, height=384, fps=24)
            + ("-".join(c.shot_code for c in clips)).encode("utf-8"),
            "is_mock": False,
        }

    app.state.m4_delivery_assembler_stub = _stub_asm

    with TestClient(app) as client:
        pid = _create_m4_project(client, "阶段四手动勾选组合成片")
        payload = {
            "episodes": [
                {
                    "episode_no": 1,
                    "episode_code": "ep01",
                    "title": "第 1 集",
                    "target_total_seconds": 15,
                    "shots": [
                        {
                            "episode_code": "ep01",
                            "shot_no": idx,
                            "shot_code": f"ep01-s0{idx}",
                            "target_seconds": 5,
                            "summary": f"第{idx}镜",
                            "dialogue": [],
                            "requested_assets": [{"family": "character", "name": "林晚", "variant": ""}],
                        }
                        for idx in (1, 2, 3)
                    ],
                }
            ],
            "ambiguities": [],
            "extractor": "manual",
        }
        saved = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"payload": payload},
        ).json()["draft"]
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": saved["revision"]},
        ).status_code == 200

        mats = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        req = mats["requirements"][0]
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            files={"file": ("linwan.png", _minimal_png(), "image/png")},
            data={"family": "character", "entity_name": "林晚", "requirement_id": req["id"]},
        ).json()["asset"]
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={"requirement_id": req["id"]},
        ).status_code == 200

        prod = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        ep_id = prod["episodes"][0]["id"]
        shots = prod["episodes"][0]["shots"]
        for sh in (shots[0], shots[2]):
            assert client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": f"detailed_description:\n{sh['summary']}"},
            ).status_code == 200

        run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "shot",
                "scope_target_ids": [shots[0]["id"], shots[2]["id"]],
                "provider": "comfyui",
                "resolution_scale": 0.5,
            },
        ).json()["run"]
        with app.state.m4_session_factory.begin() as mdb:
            mdb.get(M4ProductionRun, run["id"]).status = "COMPLETED"
            for idx, jdict in enumerate(run["jobs"]):
                raw = make_mp4_fixture(duration_s=5.0, width=672, height=384, fps=24) + f"-{idx}".encode()
                rel, sha, _ = store_m4_bytes(app.state.m4_root, pid, "renders", f"partial_{idx}.mp4", raw)
                jrow = mdb.get(M4Job, jdict["id"])
                jrow.status = "PASSED"
                jrow.output_storage_path = rel
                jrow.output_sha256 = sha
                jrow.output_bytes = len(raw)
                jrow.measured_duration_s = 5.0
                jrow.measured_width = 672
                jrow.measured_height = 384

        dstate = client.get(f"/api/v1/manual4/projects/{pid}/delivery/state").json()
        ep_state = dstate["episodes"][0]
        assert ep_state["ready_to_assemble"] is False
        assert ep_state["passed_shots_count"] == 2
        assert ep_state["can_assemble_selected"] is True
        assert dstate["readiness"]["can_assemble_delivery"] is True

        # Default full-episode assemble still refuses because shot 2 has no passed job
        full_refused = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"include_subtitles": False},
        )
        assert full_refused.status_code == 409
        assert full_refused.json()["detail"]["code"] == "M4_DELIVERY_MISSING_PASSED_SHOT"

        # Invalid selections rejected cleanly
        empty_sel = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"shot_ids": []},
        )
        assert empty_sel.status_code == 422
        assert empty_sel.json()["detail"]["code"] == "M4_DELIVERY_EMPTY_SHOT_SELECTION"

        dup_sel = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"shot_ids": [shots[0]["id"], shots[0]["id"]]},
        )
        assert dup_sel.status_code == 422
        assert dup_sel.json()["detail"]["code"] == "M4_DELIVERY_INVALID_SHOT_SELECTION"

        # Manual combination of completed shots in custom order [shot 3, shot 1] succeeds
        combo = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"shot_ids": [shots[2]["id"], shots[0]["id"]], "include_subtitles": False},
        )
        assert combo.status_code == 201, combo.text
        d1 = combo.json()["delivery"]
        assert d1["is_partial"] is True
        assert d1["included_shot_codes"] == ["ep01-s03", "ep01-s01"]
        assert seen_clip_orders[-1] == ["ep01-s03", "ep01-s01"]

        # Accepting a partial combination does NOT falsely mark full episode/stage 4 done
        acc = client.post(
            f"/api/v1/manual4/projects/{pid}/deliveries/{d1['id']}/accept",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "decision": "accepted",
                "watched": True,
                "evidence": "阶段性双镜组合预览通过",
                "expected_sha256": d1["sha256"],
            },
        )
        assert acc.status_code == 200, acc.text
        stage4 = next(s for s in acc.json()["state"]["readiness"]["stages"] if s["key"] == "delivery")
        assert stage4["done"] is False
        assert stage4["facts"]["accepted_deliveries"] == 0

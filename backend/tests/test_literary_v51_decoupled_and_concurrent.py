"""V5.1 integration tests: decoupled Step 1B supervisor, local beat repair,
non-continuous concurrent drama_scene execution, and StoryMemorySnapshot injection/writeback.
"""

from __future__ import annotations

import copy
import json
import threading

import pytest
from sqlalchemy import select

from shine.director import streamline
from shine.literary import drama, memory
from shine.literary.models import StoryMemoryFact, StoryMemorySnapshot
from shine.literary.requests import SCHEMA_INSTRUCTION
from shine.llm.gateway import LLMGateway
from shine.llm.secrets import SecretStore
from shine.models import AgentArtifact, AgentTaskRecord
from tests.test_director_streamline import (
    LOCAL,
    _chain_responder,
    _document,
    _prepare_project,
    _storyboard_book,
)
from tests.test_film_crew import prepare, upload_asset

pytestmark = pytest.mark.integration


def _approved_outline_with_cast(factory, project: str, document: dict, rows: list[dict], characters: list[dict]):
    from shine.director.package import digest_of
    from shine.models import utcnow

    payload = {
        "production_sections": rows,
        "document_id": document["id"],
        "document_sha256": document["sha256"],
        "summary": "宁采臣夜宿兰若寺，遇小倩与姥姥。",
        "story_line": ["借宿兰若寺", "发现异象"],
        "timeline": ["入夜", "子时"],
        "relationships": ["姥姥控制小倩"],
        "questions": [],
        "characters": characters,
        "locked_facts": ["主角为宁采臣"],
    }
    with factory.begin() as db:
        source = AgentTaskRecord(
            project_id=project,
            role_id="story_outline_run",
            request_identity=f"outline-{document['id']}-{len(rows)}",
            input_hash="0" * 64,
            asset_manifest_hash="0" * 64,
            rulepack_id="test",
            rulepack_hash="0" * 64,
            model_profile_id="test",
            model_id="test",
            status="SUCCEEDED",
            trace={},
        )
        db.add(source)
        db.flush()
        artifact = AgentArtifact(
            project_id=project,
            kind="StoryOutline",
            schema_version="1.0",
            payload_json=payload,
            sha256=digest_of(payload),
            producer_role="scriptwriter",
            source_task_id=source.id,
            approved_by="local-user",
            approved_at=utcnow(),
        )
        db.add(artifact)
        db.flush()
        return {"id": artifact.id, "sha256": artifact.sha256, "sections": rows}


def _master(client, project: str) -> str:
    assets = client.get(f"/api/v1/projects/{project}/assets").json()
    return next(a["id"] for a in assets if a["role"] == "character" and a["entity_id"])


def test_step_1b_supervisor_patch_and_targeted_local_repair_preserve_untouched_beats(api):
    client, factory, settings = api
    project, _style, _profile = prepare(
        client, freeze=False, character_entity_id="宁采臣", character_filename="宁采臣.png"
    )
    xiaoqian_master = upload_asset(
        client, project, filename="小倩.png", role="character", entity_id="小倩"
    )
    body = "第1场 兰若寺夜宿\n宁采臣借宿破庙，忽然见空中异象与白骨现形。\n" + "夜风吹过古刹。" * 30
    doc = _document(client, project, "倩女节选.txt", body)
    _approved_outline_with_cast(
        factory,
        project,
        doc,
        [{
            "production_section_id": "sec-01",
            "order": 1,
            "title": "第1场 兰若寺夜宿",
            "estimated_duration_s": 30.0,
            "start_offset": 0,
            "end_offset": len(body),
        }],
        characters=[
            {"name": "宁采臣", "entity_id": "宁采臣"},
            {"name": "小倩", "entity_id": "小倩"},
            {"name": "姥姥", "entity_id": "姥姥"},
        ],
    )
    book = _storyboard_book(client, project, episode_count=1, target_seconds=40)
    confirmed = client.post(
        f"/api/v1/projects/{project}/director/storyboard-book/confirm",
        json={
            "plan_version": book["plan_version"],
            "expected_sha256": book["plan_sha256"],
            "style": {"profile_id": "wong-kar-wai", "film_type": "live_action", "dialogue_ratio_percent": 60},
        },
        headers=LOCAL,
    )
    assert confirmed.status_code == 200, confirmed.text
    client.post(f"/api/v1/projects/{project}/director/storyboard/generate", json={}, headers=LOCAL)

    base = _chain_responder({"asset": _master(client, project)})
    seen_schemas: list[str] = []
    untouched_beat_0 = {
        "beat_type": "establishing",
        "visible_action": "宁采臣提着纸灯笼跨过破损门槛，把金元宝放在门外石阶地面。",
        "characters": ["宁采臣"],
        "spoken_lines": [{"speaker": "宁采臣", "emotion": "试探", "text": "这古刹怎么连半个人影也没有？"}],
        "subtext": "心存戒备",
    }
    untouched_beat_3 = {
        "beat_type": "transition_out",
        "visible_action": "宁采臣吹灭残烛合衣靠墙坐下，门槛上的金元宝泛着微光。",
        "characters": ["宁采臣"],
        "spoken_lines": [{"speaker": "宁采臣", "emotion": "低声", "text": "先守到天亮再作打算。"}],
        "subtext": "强自镇定",
    }
    repair_requests: list[dict] = []

    def responder(messages, schema):
        title = schema.get("title")
        seen_schemas.append(str(title))
        context = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
        if title == "SeriesArchitecture":
            return {
                "locations": [{"name": "兰若寺大殿", "description": "破败古寺正殿。", "time_variants": ["night"]}],
                "episodes": [{
                    "episode_id": "ep-01",
                    "opening_hook": "雨夜荒寺门槛坠落铜铃",
                    "climax_beat": "白骨手现形",
                    "cliffhanger": "厢房木门自行合拢",
                }],
                "scene_slots": [{
                    "production_section_id": "sec-01",
                    "location": "兰若寺大殿",
                    "time_of_day": "night",
                    "dramatic_goal": "宁采臣借宿破庙发现异常",
                    "transition_from_prev": "episode_open",
                    "expected_exit_state": "宁采臣退回殿角，金元宝留在门外石阶地面。",
                    "weight": 1.0,
                }],
            }
        if title == "DramaSceneScript":
            # Beat 0 & Beat 3 are completely valid; Beat 1 hits DRAMA_UNFILMABLE_ON_SCREEN_TEXT.
            return {
                "location": "兰若寺大殿",
                "time_of_day": "night",
                "weather_atmosphere": "夜雨冷风",
                "entry_bridge": "暴雨倾盆。",
                "exit_state": "金元宝仍留在门外石阶地面。",
                "beats": [
                    copy.deepcopy(untouched_beat_0),
                    {
                        "beat_type": "reveal",
                        "visible_action": "墙面忽然浮现出几行血色毛笔字，书页上写着宁采情缘。",
                        "characters": ["宁采臣", "小倩"],
                        "spoken_lines": [{"speaker": "小倩", "emotion": "幽怨", "text": "公子为何偏要踏入此地？"}],
                    },
                    {
                        "beat_type": "reaction",
                        "visible_action": "宁采臣脸色大变，踉跄后退撞上木柱。",
                        "characters": ["宁采臣", "小倩"],
                        "spoken_lines": [{"speaker": "宁采臣", "emotion": "惊慌", "text": "姑娘究竟是什么人！"}],
                    },
                    copy.deepcopy(untouched_beat_3),
                ],
            }
        if title == "BeatAnnotationPatch":
            return {
                "annotations": [
                    {"beat_index": 0, "prop_anchors": {"金元宝": "门外石阶地面"}},
                    {"beat_index": 1, "reveal_visibility": "public"},
                ],
            }
        if title == "DramaLocalRepairPatch":
            repair_requests.append(context)
            win = context["windows"][0]
            assert win["start_index"] == 1 and win["end_index"] == 1
            assert win["before_context"]["visible_action"] == untouched_beat_0["visible_action"]
            assert win["after_context"]["characters"] == ["宁采臣", "小倩"]
            return {
                "patches": [{
                    "start_index": 1,
                    "end_index": 1,
                    "replacement_beats": [{
                        "beat_type": "reveal",
                        "visible_action": "小倩从帷幔阴影迈步而出，袖口滑出一截森白白骨指节。",
                        "characters": ["宁采臣", "小倩"],
                        "spoken_lines": [{"speaker": "小倩", "emotion": "幽怨", "text": "公子为何偏要踏入此地？"}],
                        "reveal_visibility": "public",
                    }],
                }],
            }
        if title == "SceneShotBoard":
            board = base(messages, schema)
            angles = ["front", "reverse", "left", "right"]
            for idx, shot in enumerate(board.get("shots") or []):
                shot.setdefault("scene_angle", angles[idx % len(angles)])
                last_end = max((float(d.get("end_s") or 0.0) for d in (shot.get("dialogue") or [])), default=0.0)
                if last_end and float(shot.get("duration_s") or 0.0) - last_end < 0.6:
                    new_dur = min(10.0, round(last_end + 0.6, 2))
                    shot["duration_s"] = new_dur
                    if shot.get("timeline"):
                        shot["timeline"][-1]["end_s"] = new_dur
                placed = {
                    p.get("character")
                    for p in ((shot.get("blocking") or {}).get("placements") or [])
                    if isinstance(p, dict)
                }
                if "小倩" in placed and xiaoqian_master["id"] not in (shot.get("asset_ids") or []):
                    shot["asset_ids"] = [*list(shot.get("asset_ids") or []), xiaoqian_master["id"]]
            return board
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(20):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-v51", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["status"] == "SUCCEEDED", json.dumps(state, ensure_ascii=False)
    # Step 1A ran ONCE, Step 1B ran ONCE, local repair ran ONCE (never re-bought full DramaSceneScript).
    assert seen_schemas.count("DramaSceneScript") == 1
    assert seen_schemas.count("BeatAnnotationPatch") == 1
    assert seen_schemas.count("DramaLocalRepairPatch") == 1
    assert len(repair_requests) == 1

    with factory() as db:
        scene = db.scalars(
            select(AgentArtifact).where(AgentArtifact.project_id == project, AgentArtifact.kind == "DramaSceneScript")
        ).one()
        beats = scene.payload_json["beats"]
        # Untouched beats 0 and 3 preserved verbatim (with beat 0 keeping Step 1B prop_anchors!).
        assert beats[0]["visible_action"] == untouched_beat_0["visible_action"]
        assert beats[0]["spoken_lines"] == untouched_beat_0["spoken_lines"]
        assert beats[0]["prop_anchors"] == {"金元宝": "门外石阶地面"}
        assert beats[1]["visible_action"] == "小倩从帷幔阴影迈步而出，袖口滑出一截森白白骨指节。"
        assert beats[3]["visible_action"] == untouched_beat_3["visible_action"]
        assert beats[3]["spoken_lines"] == untouched_beat_3["spoken_lines"]

        task = db.scalars(
            select(AgentTaskRecord).where(
                AgentTaskRecord.project_id == project,
                AgentTaskRecord.role_id == "scriptwriter",
                AgentTaskRecord.status == "SUCCEEDED",
            ).order_by(AgentTaskRecord.created_at.desc())
        ).first()
        assert task is not None
        assert task.trace["drama_supervisor"]["supervisor_status"] == "applied"
        assert task.trace["drama_supervisor"]["local_repair_status"] == "repaired"


def test_local_repair_rejects_out_of_scope_window_and_falls_back_cleanly(api):
    payload = {
        "location": "兰若寺大殿",
        "beats": [
            {"visible_action": "宁采臣推门走入。", "characters": ["宁采臣"], "spoken_lines": []},
            {"visible_action": "墙上浮现毛笔字。", "characters": ["宁采臣"], "spoken_lines": []},
            {"visible_action": "宁采臣合衣而卧。", "characters": ["宁采臣"], "spoken_lines": []},
        ],
    }
    allowed = [(1, 1, [{"code": "DRAMA_UNFILMABLE_ON_SCREEN_TEXT", "beat": 1}])]
    with pytest.raises(ValueError, match="LOCAL_REPAIR_OUT_OF_SCOPE"):
        drama.apply_local_repair_patch(
            payload,
            {
                "patches": [{
                    "start_index": 0,
                    "end_index": 1,
                    "replacement_beats": [{"visible_action": "改写越界。", "characters": ["宁采臣"]}],
                }],
            },
            allowed,
        )

    # When a 1-beat scene is ineligible for local repair, standard retry carries the English repair note.
    client, factory, settings = api
    prepared = _prepare_project(client, sections=1)
    project = prepared["project"]
    book = _storyboard_book(client, project, episode_count=1, target_seconds=60)
    confirmed = client.post(
        f"/api/v1/projects/{project}/director/storyboard-book/confirm",
        json={
            "plan_version": book["plan_version"],
            "expected_sha256": book["plan_sha256"],
            "style": {"profile_id": "wong-kar-wai", "film_type": "live_action"},
        },
        headers=LOCAL,
    )
    assert confirmed.status_code == 200, confirmed.text
    client.post(f"/api/v1/projects/{project}/director/storyboard/generate", json={}, headers=LOCAL)
    base = _chain_responder({"asset": _master(client, project)})
    bad_once = {"done": False}
    writer_prompts: list[str] = []

    def responder(messages, schema):
        title = schema.get("title")
        if title == "DramaSceneScript":
            writer_prompts.append(messages[0].content)
            if not bad_once["done"]:
                bad_once["done"] = True
                return {
                    "location": "钟表铺",
                    "beats": [{"visible_action": "老周面前浮现毛笔字。", "characters": ["老周"], "spoken_lines": []}],
                }
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(20):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-fallback", gateway=gateway):
            break
    assert len(writer_prompts) == 2
    assert "unfilmable on-screen calligraphy" in writer_prompts[1]


def test_non_continuous_scenes_run_concurrently_with_expected_exit_state_and_memory_injection(api):
    client, factory, settings = api
    prepared = _prepare_project(client, sections=4, section_seconds=15.0)
    project = prepared["project"]

    # Seed authoritative + secret StoryMemoryFacts before storyboard generation.
    with factory.begin() as db:
        obs, _ = memory.parse_observations(
            {
                "observations": [
                    {
                        "kind": "clue",
                        "subjects": ["老周", "钟表铺", "铜钥匙"],
                        "statement": "铜钥匙在柜台左侧暗格内",
                        "visibility": {"scope": "audience_known"},
                    },
                    {
                        "kind": "foreshadow",
                        "subjects": ["老周"],
                        "statement": "只有制作组知道的终极秘密",
                        "visibility": {"scope": "production_only"},
                    },
                ]
            },
            unit_id="seed",
        )
        res = memory.record_observations(db, project_id=project, observations=obs, origin="source_fact")
        for fact in res.facts:
            memory.promote(db, fact.id)
        memory.snapshot(db, project)

    book = _storyboard_book(client, project, episode_count=1, target_seconds=60)
    confirmed = client.post(
        f"/api/v1/projects/{project}/director/storyboard-book/confirm",
        json={
            "plan_version": book["plan_version"],
            "expected_sha256": book["plan_sha256"],
            "style": {"profile_id": "wong-kar-wai", "film_type": "live_action", "dialogue_ratio_percent": 60},
        },
        headers=LOCAL,
    )
    assert confirmed.status_code == 200, confirmed.text
    client.post(f"/api/v1/projects/{project}/director/storyboard/generate", json={}, headers=LOCAL)

    base = _chain_responder({"asset": _master(client, project)})
    lock = threading.Lock()
    active_drama = 0
    max_concurrent_drama = 0
    drama_contexts: dict[str, dict] = {}
    drama_call_count = 0
    expected_parallel_sids = {"sec-02", "sec-03"}
    ready_parallel_dramas = threading.Barrier(len(expected_parallel_sids))
    rendezvoused_drama_sids: set[str] = set()

    def responder(messages, schema):
        nonlocal active_drama, max_concurrent_drama, drama_call_count
        title = schema.get("title")
        context = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
        if title == "SeriesArchitecture":
            plan = context["production_context"]["plan"]
            return {
                "locations": [{"name": "钟表铺", "description": "老旧钟表铺。", "time_variants": ["night"]}],
                "episodes": [
                    {
                        "episode_id": ep["episode_id"],
                        "opening_hook": "柜台怀表倒转",
                        "climax_beat": "钥匙打开暗格",
                        "cliffhanger": "门铃自己响起",
                    }
                    for ep in plan["episodes"]
                ],
                "scene_slots": [
                    {
                        "production_section_id": "sec-01",
                        "location": "钟表铺",
                        "time_of_day": "night",
                        "dramatic_goal": "发现怀表停走",
                        "transition_from_prev": "episode_open",
                        "expected_exit_state": "老周把怀表留在丝绒柜台中央，门闩虚掩。",
                        "weight": 1.0,
                    },
                    {
                        "production_section_id": "sec-02",
                        "location": "钟表铺",
                        "time_of_day": "night",
                        "dramatic_goal": "同夜稍后客人推门试探",
                        "transition_from_prev": "same_day_later",
                        "expected_exit_state": "客人把铜钥匙按在柜台左边。",
                        "weight": 1.0,
                    },
                    {
                        "production_section_id": "sec-03",
                        "location": "钟表铺",
                        "time_of_day": "night",
                        "dramatic_goal": "暗处发现线索",
                        "transition_from_prev": "location_switch",
                        "expected_exit_state": "窗外黑影掠过钟表铺屋檐，铜钥匙仍在柜台左边。",
                        "weight": 1.0,
                    },
                    {
                        "production_section_id": "sec-04",
                        "location": "钟表铺",
                        "time_of_day": "night",
                        "dramatic_goal": "连续接续交锋",
                        "transition_from_prev": "continuous_time",
                        "expected_exit_state": "两人对峙停在柜台前。",
                        "weight": 1.0,
                    },
                ],
            }
        if title == "DramaSceneScript":
            sid = context["production_context"]["production_section_id"]
            with lock:
                drama_call_count += 1
                drama_contexts[sid] = context
                active_drama += 1
                if active_drama > max_concurrent_drama:
                    max_concurrent_drama = active_drama
            try:
                if sid in expected_parallel_sids:
                    # Both mocks must be in flight at once. A serial dispatcher still fails;
                    # an arbitrary 80 ms sleep can miss overlap on a busy Windows host.
                    ready_parallel_dramas.wait(timeout=8)
                    with lock:
                        rendezvoused_drama_sids.add(sid)
            finally:
                with lock:
                    active_drama -= 1
            return {
                "location": "钟表铺",
                "time_of_day": "night",
                "weather_atmosphere": "雨",
                "entry_bridge": f"衔接{sid}开场动作。",
                "exit_state": f"{sid}结束时怀表仍在丝绒垫上。",
                "beats": [
                    {
                        "beat_type": "action",
                        "visible_action": "老周把怀表贴近耳朵，又放回丝绒垫上。",
                        "characters": ["老周"],
                        "spoken_lines": [{"speaker": "老周", "emotion": "压低声音", "text": "又停在十二点。"}],
                    },
                    {
                        "beat_type": "transition_out",
                        "visible_action": "老周抬头望向柜台边的铜钥匙。",
                        "characters": ["老周"],
                        "spoken_lines": [],
                    },
                ],
            }
        if title == "BeatAnnotationPatch":
            return {"annotations": [{"beat_index": 0, "prop_anchors": {"怀表": "丝绒垫上"}}]}
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(40):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-conc", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["status"] == "SUCCEEDED", json.dumps(state, ensure_ascii=False)
    # sec-02 & sec-03 ran concurrently in Wave 0 after sec-01 built SeriesArchitecture; sec-04 waited in Wave 1.
    assert rendezvoused_drama_sids == expected_parallel_sids
    assert max_concurrent_drama >= 2
    assert drama_call_count == 4  # Zero duplicate calls: sec-02 & sec-03 reused from concurrent prefetch.

    # sec-02 received sec-01's expected_exit_state as read-only boundary contract & active memory (without secret).
    sec2_ctx = drama_contexts["sec-02"]
    expected_exit = "老周把怀表留在丝绒柜台中央，门闩虚掩。"
    assert sec2_ctx["production_context"]["previous_scene_expected_exit_state"] == expected_exit
    assert "铜钥匙在柜台左侧暗格内" in sec2_ctx["memory"]["facts"]
    assert "终极秘密" not in sec2_ctx["memory"]["facts"]

    # sec-04 (continuous_time) ran serially AFTER sec-03 and received real exit_state + candidate prop anchor.
    sec4_ctx = drama_contexts["sec-04"]
    assert sec4_ctx["production_context"]["previous_scene"]["exit_state"] == "sec-03结束时怀表仍在丝绒垫上。"
    assert "丝绒垫上" in sec4_ctx["memory"]["facts"]

    # Incremental writeback recorded candidate facts + preserved authoritative StoryMemorySnapshot.
    with factory() as db:
        candidate_facts = list(db.scalars(select(StoryMemoryFact).where(
            StoryMemoryFact.project_id == project,
            StoryMemoryFact.authority == "candidate",
        )))
        assert any("丝绒垫上" in f.statement for f in candidate_facts)
        snaps = list(db.scalars(select(StoryMemorySnapshot).where(StoryMemorySnapshot.project_id == project)))
        assert len(snaps) == 1
        sw_tasks = list(db.scalars(select(AgentTaskRecord).where(
            AgentTaskRecord.project_id == project,
            AgentTaskRecord.role_id == "scriptwriter",
            AgentTaskRecord.status == "SUCCEEDED",
        )))
        assert any((t.trace.get("memory_writeback") or {}).get("saved", 0) >= 1 for t in sw_tasks)

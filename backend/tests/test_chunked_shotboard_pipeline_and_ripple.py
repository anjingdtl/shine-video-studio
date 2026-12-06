"""Integration tests for Phase 2 chunked ShotBoard pipeline:
- Stage A -> parallel Stage B fan-out -> Stage C merge & single SceneShotBoard artifact
- Stage A skeleton refusal retries ONLY Stage A
- Stage C single-shot local repair + Ripple Repair on S[i+1] when S[i] seam mutates
- Translation caching across scenes & one-click fallback SHINE_CHUNKED_SHOTBOARD=off
"""

from __future__ import annotations

import json
import threading

import pytest
from sqlalchemy import select

from shine.director import streamline
from shine.literary.requests import SCHEMA_INSTRUCTION
from shine.llm.base import LLMFormatError, LLMServerError
from shine.llm.gateway import LLMGateway
from shine.llm.secrets import SecretStore
from shine.models import AgentArtifact, AgentTaskRecord
from tests.test_director_streamline import (
    LOCAL,
    _chain_responder,
    _document,
    _storyboard_book,
)
from tests.test_film_crew import prepare, upload_asset
from tests.test_literary_v51_decoupled_and_concurrent import _approved_outline_with_cast, _master

pytestmark = pytest.mark.integration


def _setup_qiannu_project(api, *, sections: int = 1):
    client, factory, settings = api
    project, _style, _profile = prepare(
        client, freeze=False, character_entity_id="宁采臣", character_filename="宁采臣.png"
    )
    yanchixia = upload_asset(client, project, filename="燕赤霞.png", role="character", entity_id="燕赤霞")
    laolao = upload_asset(client, project, filename="姥姥.png", role="character", entity_id="姥姥")
    xiaoqian = upload_asset(client, project, filename="小倩.png", role="character", entity_id="小倩")

    body = "第1场 兰若寺夜宿\n宁采臣借宿破庙，姥姥与小倩窗外密谋以金元宝相诱。\n" + "夜雨古刹。" * 30
    doc = _document(client, project, "新倩女01.txt", body)
    rows = []
    chunk = max(1, len(body) // sections)
    for i in range(sections):
        start = i * chunk
        end = len(body) if i + 1 == sections else (i + 1) * chunk
        rows.append({
            "production_section_id": f"sec-{i + 1:02d}",
            "order": i + 1,
            "title": f"第{i + 1}场 兰若寺",
            "estimated_duration_s": 35.0,
            "start_offset": start,
            "end_offset": end,
        })
    _approved_outline_with_cast(
        factory,
        project,
        doc,
        rows,
        characters=[
            {"name": "宁采臣", "entity_id": "宁采臣"},
            {"name": "燕赤霞", "entity_id": "燕赤霞"},
            {"name": "姥姥", "entity_id": "姥姥"},
            {"name": "小倩", "entity_id": "小倩"},
        ],
    )
    book = _storyboard_book(client, project, episode_count=1, target_seconds=40 * sections)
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
    return client, factory, settings, project, {
        "宁采臣": _master(client, project),
        "燕赤霞": yanchixia["id"],
        "姥姥": laolao["id"],
        "小倩": xiaoqian["id"],
    }


def _six_beat_drama_script() -> dict:
    return {
        "location": "兰若寺大殿",
        "time_of_day": "night",
        "weather_atmosphere": "雨夜寒风",
        "entry_bridge": "宁采臣推门入寺。",
        "exit_state": "宁采臣握紧门闩退守门内，金元宝留在门外石阶地面。",
        "beats": [
            {
                "beat_type": "establishing",
                "visible_action": "宁采臣抖落雨衣水珠，环顾空荡大殿。",
                "characters": ["宁采臣"],
                "spoken_lines": [{"speaker": "宁采臣", "emotion": "喘息", "text": "雨下得真急，总算找着座古刹避风。"}],
                "beat_energy": "calm",
            },
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "宁采臣向柱旁燕赤霞拱手施礼借宿。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [{"speaker": "宁采臣", "emotion": "礼貌", "text": "大侠，可否容小生借宿一宵？"}],
                "beat_energy": "probe",
            },
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "燕赤霞抱剑靠柱抬眼，示意西厢空房。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [{"speaker": "燕赤霞", "emotion": "冷肃", "text": "西厢自便，子时莫推门。"}],
                "beat_energy": "pressure",
            },
            {
                "beat_type": "action",
                "visible_action": "西厢外回廊阴影下，姥姥把金元宝递入小倩掌中。",
                "characters": ["姥姥", "小倩"],
                "spoken_lines": [{"speaker": "姥姥", "emotion": "低沉", "text": "把这金元宝丢在他门前。"}],
                "beat_energy": "pressure",
                "staging_isolation": "separate_subzone",
                "prop_anchors": {"金元宝": "小倩掌心"},
            },
            {
                "beat_type": "reveal",
                "visible_action": "小倩屈指将金元宝落于门外石阶地面，指尖露出森白骨节。",
                "characters": ["小倩"],
                "spoken_lines": [],
                "beat_energy": "erupt",
                "reveal_visibility": "audience_only",
                "prop_anchors": {"金元宝": "门外石阶地面"},
            },
            {
                "beat_type": "reaction",
                "visible_action": "门内宁采臣听见异响，透过门缝瞥见门外石阶金元宝却按住门闩不动。",
                "characters": ["宁采臣"],
                "spoken_lines": [],
                "beat_energy": "aftermath",
                "prop_anchors": {"金元宝": "门外石阶地面"},
            },
        ],
    }


def _skeleton_answer(*, bad_angles: bool = False, s6_motivation: str = "time_or_space_jump") -> dict:
    angles = ["front", "front", "front", "front", "front", "front"] if bad_angles else [
        "front", "front", "reverse", "left", "right", "front"
    ]
    return {
        "scene_stage": {
            "layout_summary": "Main hall doorway separates the interior pillar from the exterior corridor stone steps.",
            "actors": [
                {"character": "宁采臣", "world_zone": "left_mg", "faces_target": "燕赤霞", "stance": "standing"},
                {"character": "燕赤霞", "world_zone": "right_mg", "faces_target": "宁采臣", "stance": "leaning"},
                {"character": "姥姥", "world_zone": "left_mg", "faces_target": "小倩", "stance": "standing"},
                {"character": "小倩", "world_zone": "right_mg", "faces_target": "姥姥", "stance": "standing"},
            ],
            "extras_ecology": "Steady rain sweeps across the stone steps.",
        },
        "shots": [
            {
                "id": "S1", "beat_ids": ["B1"], "duration_s": 5.0,
                "camera_setup": "establishing_wide", "focus_subject": "{{C1}}",
                "scene_angle": angles[0], "transition_motivation": "establishing_reset",
                "framed_characters": ["宁采臣"],
            },
            {
                "id": "S2", "beat_ids": ["B2"], "duration_s": 6.0,
                "camera_setup": "single_focus", "focus_subject": "{{C1}}",
                "scene_angle": angles[1], "transition_motivation": "shot_reverse_shot",
                "framed_characters": ["宁采臣"],
            },
            {
                "id": "S3", "beat_ids": ["B3"], "duration_s": 6.0,
                "camera_setup": "reverse_focus", "focus_subject": "{{C2}}",
                "scene_angle": angles[2], "transition_motivation": "shot_reverse_shot",
                "framed_characters": ["燕赤霞"],
            },
            {
                "id": "S4", "beat_ids": ["B4"], "duration_s": 6.0,
                "camera_setup": "flank_axis_two_shot", "focus_subject": "{{C3}}",
                "scene_angle": angles[3], "transition_motivation": "time_or_space_jump",
                "framed_characters": ["姥姥", "小倩"],
            },
            {
                "id": "S5", "beat_ids": ["B5"], "duration_s": 5.0,
                "camera_setup": "insert_detail", "focus_subject": "{{C4}}",
                "scene_angle": angles[4], "transition_motivation": "match_on_action",
                "framed_characters": ["小倩"],
            },
            {
                "id": "S6", "beat_ids": ["B6"], "duration_s": 5.0,
                "camera_setup": "single_focus", "focus_subject": "{{C1}}",
                "scene_angle": angles[5], "transition_motivation": s6_motivation,
                "framed_characters": ["宁采臣"],
            },
        ],
    }


def _default_b1_patch(shot_row: dict, *, s5_conflict: bool = False) -> dict:
    sid = shot_row["shot_id"]
    framed = shot_row["framed_characters"]
    tok_map = {"宁采臣": "{{C1}}", "燕赤霞": "{{C2}}", "姥姥": "{{C3}}", "小倩": "{{C4}}"}
    placements = []
    for _idx, ch in enumerate(framed):
        gaze = (
            "{{C2}}" if ch == "宁采臣"
            else "{{C1}}" if ch == "燕赤霞"
            else "{{C4}}" if ch == "姥姥"
            else "stone steps"
        )
        pl = {
            "character": ch,
            "zone": "left_mg" if ch in {"宁采臣", "姥姥"} else "right_mg",
            "facing": "facing_right" if ch in {"宁采臣", "姥姥"} else "facing_left",
            "posture": "standing steadily",
            "props": [],
            "gaze_target": gaze,
        }
        if sid == "S4" and ch == "小倩":
            pl["props"] = ["gold ingot"]
            pl["prop_state"] = "planted_or_placed"
        elif sid == "S5" and ch == "小倩":
            pl["props"] = ["gold ingot"]
            pl["prop_state"] = "held" if s5_conflict else "planted_or_placed"
        elif sid == "S6" and ch == "宁采臣":
            pl["props"] = ["wooden door latch"]
            pl["prop_state"] = "held"
        placements.append(pl)
    lead_tok = tok_map.get(framed[0], "{{C1}}")
    entry_state = (
        "The gold ingot rests on the stone steps beneath {{C4}}'s fingers."
        if sid == "S5" and not s5_conflict
        else f"{lead_tok} holds position inside the frame."
    )
    exit_state = (
        "The gold ingot lies on the stone steps outside the threshold."
        if sid in {"S4", "S5"}
        else f"{lead_tok} holds gaze across the frame."
    )
    return {
        "shot_id": sid,
        "camera": {
            "composition": f"Medium framing on {lead_tok}.",
            "shot_size": "MCU" if sid in {"S2", "S3", "S5", "S6"} else "MS",
            "angle": "eye-level",
            "lens": "50mm",
            "move": "static",
            "motive": "",
            "movement": "The camera holds still.",
            "lighting": "Dim lantern key against cool night rain.",
        },
        "blocking": {"axis": "corridor" if sid in {"S4", "S5"} else "hall", "placements": placements},
        "environment": {
            "depth": "Stone steps and wooden doorway foreground, dark temple rafters behind.",
            "light": "Warm oil lamp spilling across cool rain.",
            "micro_motion": "Raindrops splash along the threshold.",
        },
        "entry_state": entry_state,
        "exit_state": exit_state,
    }


def _default_b2_patch(shot_row: dict) -> dict:
    toks = list(shot_row["allowed_tokens"]) or ["{{C1}}"]
    subj = toks[0]
    return {
        "shot_id": shot_row["shot_id"],
        "visual_description": f"{subj} holds position in the rain-washed temple frame.",
        "windows": [
            {
                "start_s": w["start_s"],
                "end_s": w["end_s"],
                "action": f"{subj} shifts shoulders slightly in the dim light",
                "expression": "brows draw inward while lips remain set",
            }
            for w in shot_row["window_slots"]
        ],
        "deliveries": [
            {
                "line_index": dl["line_index"],
                "delivery": {"volume": "hushed", "pace": "measured", "voice_quality": "crisp", "pitch": "steady"},
            }
            for dl in shot_row["dialogue_lines"]
        ],
        "exit_acting_state": "restrained tension",
    }


def test_chunked_pipeline_runs_stage_a_parallel_stage_b_and_caches_translation(api, monkeypatch):
    monkeypatch.setenv("SHINE_CHUNKED_SHOTBOARD", "on")
    client, factory, settings, project, masters = _setup_qiannu_project(api, sections=2)
    base = _chain_responder({"asset": masters["宁采臣"]})

    barrier = threading.Barrier(5, timeout=5.0)
    seen_titles: list[str] = []
    stage_b_threads: set[int] = set()
    lock = threading.Lock()

    def responder(messages, schema):
        title = str(schema.get("title") or "")
        with lock:
            seen_titles.append(title)
        payload = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
        if title == "SeriesArchitecture":
            return {
                "locations": [{"name": "兰若寺大殿", "description": "破败古寺。"}],
                "episodes": [{
                    "episode_id": "ep-01",
                    "opening_hook": "雨夜荒寺敲门声",
                    "climax_beat": "石阶白骨",
                    "cliffhanger": "木门合拢",
                }],
                "scene_slots": [
                    {
                        "production_section_id": "sec-01",
                        "location": "兰若寺大殿",
                        "dramatic_goal": "借宿",
                        "viewer_must_know": ["宁采臣守礼"],
                        "transition_from_prev": "episode_open",
                        "expected_exit_state": "门内持灯",
                    },
                    {
                        "production_section_id": "sec-02",
                        "location": "兰若寺大殿",
                        "dramatic_goal": "再探",
                        "viewer_must_know": ["金元宝在石阶"],
                        "transition_from_prev": "time_jump",
                        "expected_exit_state": "退守西厢",
                    },
                ],
            }
        if title == "DramaSceneScript":
            return _six_beat_drama_script()
        if title == "PromptStoryFactsTranslation":
            return {"prompt_story_facts": [f"Fact {i + 1}." for i in range(len(payload["locked_story_facts"]))]}
        if title == "SceneSkeleton":
            return _skeleton_answer()
        if title in {"DPBlockingGroupPatch", "PerformanceGroupPatch", "FoleyScenePatch"}:
            # Verify all 5 Stage B tasks execute concurrently inside ThreadPoolExecutor.
            with lock:
                stage_b_threads.add(threading.get_ident())
            if len(payload["shots"]) >= 2:
                barrier.wait()
            if title == "DPBlockingGroupPatch":
                return {"shots": [_default_b1_patch(s) for s in payload["shots"]]}
            if title == "PerformanceGroupPatch":
                return {"shots": [_default_b2_patch(s) for s in payload["shots"]]}
            return {
                "shots": [
                    {
                        "shot_id": s["shot_id"],
                        "ambience": "Steady night rain against wooden eaves.",
                        "timeline_sfx": ["Rain drops patter on stone." for _ in s["window_slots"]],
                    }
                    for s in payload["shots"]
                ]
            }
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(40):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-chunked", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["status"] == "SUCCEEDED", json.dumps(state, ensure_ascii=False)
    assert "SceneShotBoard" not in seen_titles
    assert seen_titles.count("SceneSkeleton") == 2
    assert len(stage_b_threads) >= 2  # proved concurrent multi-thread fan-out

    with factory() as db:
        boards = list(db.scalars(
            select(AgentArtifact).where(AgentArtifact.project_id == project, AgentArtifact.kind == "SceneShotBoard")
        ).all())
        assert len(boards) == 2
        # Mechanical fields intact: verbatim Chinese dialogue & music="none".
        assert boards[0].payload_json["shots"][1]["dialogue"][0]["text"] == "大侠，可否容小生借宿一宵？"
        assert all(s["music"] == "none" for s in boards[0].payload_json["shots"])

        dir_tasks = list(db.scalars(
            select(AgentTaskRecord).where(
                AgentTaskRecord.project_id == project,
                AgentTaskRecord.role_id == "director",
                AgentTaskRecord.status == "SUCCEEDED",
            ).order_by(AgentTaskRecord.created_at)
        ).all())
        assert len(dir_tasks) == 2
        t0 = dir_tasks[0].trace["chunked_shotboard"]
        assert t0["stage_b_parallel"] is True
        assert t0["stage_b_chunks"] == 2
        assert t0["stage_b_calls"] == 5
        assert t0["json_first_pass_rate"] == 1.0
        # Scene 2 reused cached translations (0 translation calls if locked facts existed).
        assert dir_tasks[1].trace["chunked_shotboard"]["translation_calls"] == 0


@pytest.mark.parametrize("http_status", [529, None], ids=["provider-529", "format-without-receipt"])
def test_stage_b_unknown_does_not_send_a_correction(api, monkeypatch, http_status):
    monkeypatch.setenv("SHINE_CHUNKED_SHOTBOARD", "on")
    client, factory, settings, project, masters = _setup_qiannu_project(api)
    base = _chain_responder({"asset": masters["宁采臣"]})
    failed_calls = []
    error_code = "LLM_SERVER" if http_status is not None else "LLM_FORMAT"

    def responder(messages, schema):
        title = schema["title"]
        if title == "SeriesArchitecture":
            result = base(messages, schema)
            result["locations"][0]["name"] = "兰若寺大殿"
            result["scene_slots"][0]["location"] = "兰若寺大殿"
            return result
        if title == "DramaSceneScript":
            return _six_beat_drama_script()
        if title == "PromptStoryFactsTranslation":
            payload = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
            return {"prompt_story_facts": [f"Fact {i + 1}." for i in range(len(payload["locked_story_facts"]))]}
        if title == "SceneSkeleton":
            return _skeleton_answer()
        if title == "FoleyScenePatch":
            failed_calls.append(title)
            if http_status is not None:
                raise LLMServerError("Provider returned a server error", details={"status": http_status})
            raise LLMFormatError("Provider result has no response receipt")
        if title in {"DPBlockingGroupPatch", "PerformanceGroupPatch"}:
            payload = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
            patch_shot = _default_b1_patch if title == "DPBlockingGroupPatch" else _default_b2_patch
            return {"shots": [patch_shot(shot) for shot in payload["shots"]]}
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    assert streamline.run_pending_director_storyboard(factory, settings, "worker-unknown", gateway=gateway)
    assert failed_calls == ["FoleyScenePatch"]
    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    blocker = state["episodes"][0]["blocker"]
    assert blocker["uncertain"] is True
    assert blocker["rejections"][0]["code"] == error_code
    assert set(blocker["resume_steps"]) == {"series_architecture", "drama_scene"}
    with factory() as db:
        task = db.get(AgentTaskRecord, blocker["reconcile_task_id"])
        assert task.trace["external_outcome"] == "UNKNOWN"
        assert task.trace["received_result_sha256"], "the earlier skeleton receipt still exists"
        assert task.trace.get("http_status") == http_status


def test_stage_a_refusal_retries_only_stage_a_without_wasting_stage_b(api, monkeypatch):
    monkeypatch.setenv("SHINE_CHUNKED_SHOTBOARD", "on")
    client, factory, settings, project, masters = _setup_qiannu_project(api, sections=1)
    base = _chain_responder({"asset": masters["宁采臣"]})
    stage_a_calls = {"n": 0}
    stage_b_calls = {"n": 0}

    def responder(messages, schema):
        title = str(schema.get("title") or "")
        payload = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
        if title == "SeriesArchitecture":
            return {
                "locations": [{"name": "兰若寺大殿", "description": "破败古寺。"}],
                "episodes": [{
                    "episode_id": "ep-01",
                    "opening_hook": "雨夜荒寺敲门声",
                    "climax_beat": "石阶白骨",
                    "cliffhanger": "木门合拢",
                }],
                "scene_slots": [{
                    "production_section_id": "sec-01",
                    "location": "兰若寺大殿",
                    "dramatic_goal": "借宿",
                    "viewer_must_know": ["宁采臣守礼"],
                    "transition_from_prev": "episode_open",
                    "expected_exit_state": "退守门内",
                }],
            }
        if title == "DramaSceneScript":
            return _six_beat_drama_script()
        if title == "PromptStoryFactsTranslation":
            return {"prompt_story_facts": [f"Fact {i + 1}." for i in range(len(payload["locked_story_facts"]))]}
        if title == "SceneSkeleton":
            stage_a_calls["n"] += 1
            sk = _skeleton_answer()
            if stage_a_calls["n"] == 1:
                # Inject a real Stage A hard refusal (MISSING_VISIBLE_CAST) to verify Stage A retries
                # without wasting Stage B calls.
                sk["shots"][0].pop("framed_characters", None)
            return sk
        if title in {"DPBlockingGroupPatch", "PerformanceGroupPatch", "FoleyScenePatch"}:
            stage_b_calls["n"] += 1
            if title == "DPBlockingGroupPatch":
                return {"shots": [_default_b1_patch(s) for s in payload["shots"]]}
            if title == "PerformanceGroupPatch":
                return {"shots": [_default_b2_patch(s) for s in payload["shots"]]}
            return {
                "shots": [
                    {
                        "shot_id": s["shot_id"],
                        "ambience": "Night rain.",
                        "timeline_sfx": ["" for _ in s["window_slots"]],
                    }
                    for s in payload["shots"]
                ]
            }
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(30):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-stage-a", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["status"] == "SUCCEEDED", state
    assert stage_a_calls["n"] == 2
    assert stage_b_calls["n"] == 5  # never triggered on failed Stage A attempt 1!


@pytest.mark.parametrize("repair_reply", ["correct", "wrong_first", "wrong_always"])
def test_stage_c_local_repair_and_targeted_ripple_repair_on_s5_to_s6(
    api, monkeypatch, repair_reply,
):
    monkeypatch.setenv("SHINE_CHUNKED_SHOTBOARD", "on")
    client, factory, settings, project, masters = _setup_qiannu_project(api, sections=1)
    base = _chain_responder({"asset": masters["宁采臣"]})
    b1_requested_shot_ids: list[list[str]] = []
    local_repair_feedback: list[str] = []

    def responder(messages, schema):
        title = str(schema.get("title") or "")
        payload = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
        if title == "SeriesArchitecture":
            return {
                "locations": [{"name": "兰若寺大殿", "description": "破败古寺。"}],
                "episodes": [{
                    "episode_id": "ep-01",
                    "opening_hook": "雨夜荒寺敲门声",
                    "climax_beat": "石阶白骨",
                    "cliffhanger": "木门合拢",
                }],
                "scene_slots": [{
                    "production_section_id": "sec-01",
                    "location": "兰若寺大殿",
                    "dramatic_goal": "借宿",
                    "viewer_must_know": ["宁采臣守礼"],
                    "transition_from_prev": "episode_open",
                    "expected_exit_state": "退守门内",
                }],
            }
        if title == "DramaSceneScript":
            return _six_beat_drama_script()
        if title == "PromptStoryFactsTranslation":
            return {"prompt_story_facts": [f"Fact {i + 1}." for i in range(len(payload["locked_story_facts"]))]}
        if title == "SceneSkeleton":
            skeleton = _skeleton_answer(s6_motivation="eyeline_match")
            skeleton["scene_stage"]["scale"] = "A doorway separates the hall from the steps."
            skeleton["scene_stage"]["regions"] = [{"id": "threshold", "description": "The temple threshold."}]
            return skeleton
        if title == "DPBlockingGroupPatch":
            sids = [s["shot_id"] for s in payload["shots"]]
            b1_requested_shot_ids.append(sids)
            is_retry = bool(payload.get("retry_feedback"))
            # Initial B-1 chunk 2 injects CROSS_SHOT_PROP_STATE_CONFLICT on S5 (planted -> held without pull).
            if not is_retry and "S5" in sids:
                return {
                    "shots": [
                        _default_b1_patch(s, s5_conflict=(s["shot_id"] == "S5"))
                        for s in payload["shots"]
                    ]
                }
            # Local repair on S5 fixes entry_state/prop_state AND updates S5 exit_state -> triggers Ripple on S6!
            if is_retry and sids == ["S5"]:
                assert schema == {"title": "DPBlockingGroupPatch", "type": "object"}
                assert payload["current_patch"]["blocking"]["placements"][0]["prop_state"] == "held"
                target = payload["shots"][0]
                actor = next(actor for actor in target["world"]["actors"] if actor["character"] == "小倩")
                assert actor["prop_state"] == "planted_or_placed"
                fixed = _default_b1_patch(target, s5_conflict=False)
                local_repair_feedback.append(payload["retry_feedback"])
                wrong_first = repair_reply == "wrong_first" and len(local_repair_feedback) == 1
                if repair_reply == "wrong_always" or wrong_first:
                    fixed["shot_id"] = "S4"
                changes = {
                    "shot_id": fixed["shot_id"],
                    "blocking": {"placements": fixed["blocking"]["placements"]},
                    "entry_state": fixed["entry_state"],
                    "exit_state": "{{C4}} leaves the gold ingot on the steps and withdraws into mist.",
                    "camera": {"composition": fixed["camera"]["composition"]
                               + " The stone steps remain in the lower frame." * 25},
                }
                if repair_reply == "correct":
                    # The provider's JSON parser rejected a trailing comma.
                    # Recover the small complete patch without asking again.
                    raw = json.dumps(changes, ensure_ascii=False)[:-1] + ",}"
                    raise LLMFormatError("Malformed JSON", details={
                        "http_status": 200, "finish_reason": "stop", "provider_text": raw,
                    })
                return {"shots": [changes]}
            if is_retry and sids == ["S6"]:
                return {"shots": [{"shot_id": "S6", "entry_state":
                                   "{{C1}} peers out as the gold ingot rests on the steps."}]}
            return {"shots": [_default_b1_patch(s) for s in payload["shots"]]}
        if title == "PerformanceGroupPatch":
            return {"shots": [_default_b2_patch(s) for s in payload["shots"]]}
        if title == "FoleyScenePatch":
            return {
                "shots": [
                    {
                        "shot_id": s["shot_id"],
                        "ambience": "Night rain.",
                        "timeline_sfx": ["Soft footsteps." for _ in s["window_slots"]],
                    }
                    for s in payload["shots"]
                ]
            }
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(30):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-ripple", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert "Copy the requested shot_id 'S5' verbatim" in local_repair_feedback[0]
    if repair_reply != "correct":
        assert "missing_in_response" in local_repair_feedback[1]
    if repair_reply == "wrong_always":
        episode = state["episodes"][0]
        rejection = episode["blocker"]["rejections"][0]
        assert episode["landed_shot_count"] == 0
        assert rejection["rejection_reason_code"] == "STAGE_C_REPAIR_SHOT_MISSING"
        assert rejection["refusal_details"][0]["shot_id"] == "S5"
        assert rejection["refusal_details"][0]["worker"] == "B1"
        assert ["S6"] not in b1_requested_shot_ids
        return
    assert state["status"] == "SUCCEEDED", state
    # Initial 2 chunks ([S1,S2,S3], [S4,S5,S6]), then ONLY targeted S5 local repair, then ONLY S6 ripple!
    assert ["S1", "S2", "S3"] in b1_requested_shot_ids
    assert ["S4", "S5", "S6"] in b1_requested_shot_ids
    assert ["S5"] in b1_requested_shot_ids
    assert ["S6"] in b1_requested_shot_ids
    assert sum(1 for x in b1_requested_shot_ids if "S1" in x) == 1  # S1..S4 never re-run!

    with factory() as db:
        dir_task = db.scalars(
            select(AgentTaskRecord).where(
                AgentTaskRecord.project_id == project,
                AgentTaskRecord.role_id == "director",
                AgentTaskRecord.status == "SUCCEEDED",
            )
        ).one()
        tel = dir_task.trace["chunked_shotboard"]
        assert tel["stage_c_local_repairs"] == 1
        assert tel["stage_c_ripple_repairs"] == 1
        board = db.scalars(select(AgentArtifact).where(
            AgentArtifact.source_task_id == dir_task.id, AgentArtifact.kind == "SceneShotBoard",
        )).one()
        s5 = next(shot for shot in board.payload_json["shots"] if shot["id"] == "S5")
        assert s5["camera"]["movement"] == _default_b1_patch({
            "shot_id": "S5", "framed_characters": ["小倩"],
        })["camera"]["movement"]
        assert any("composition:clamped_to" in note for note in dir_task.trace["salvage_notes"])


def test_one_click_rollback_flag_restores_monolithic_scene_board(api, monkeypatch):
    monkeypatch.setenv("SHINE_CHUNKED_SHOTBOARD", "off")
    client, factory, settings, project, masters = _setup_qiannu_project(api, sections=1)
    base = _chain_responder({"asset": masters["宁采臣"]})
    seen_titles: list[str] = []

    def responder(messages, schema):
        seen_titles.append(str(schema.get("title") or ""))
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(30):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-off", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["status"] == "SUCCEEDED", state
    assert "SceneShotBoard" in seen_titles
    assert "SceneSkeleton" not in seen_titles


def test_stage_a_cjk_scene_stage_retries_only_stage_a(api, monkeypatch):
    monkeypatch.setenv("SHINE_CHUNKED_SHOTBOARD", "on")
    client, factory, settings, project, masters = _setup_qiannu_project(api, sections=1)
    base = _chain_responder({"asset": masters["宁采臣"]})
    stage_a_feedbacks: list[str] = []
    stage_b_seen: list[str] = []

    def responder(messages, schema):
        title = str(schema.get("title") or "")
        payload = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
        if title == "SeriesArchitecture":
            return {
                "locations": [{"name": "兰若寺大殿", "description": "破败古寺。"}],
                "episodes": [{
                    "episode_id": "ep-01",
                    "opening_hook": "雨夜敲门",
                    "climax_beat": "骨节揭示",
                    "cliffhanger": "闭门",
                }],
                "scene_slots": [{
                    "production_section_id": "sec-01",
                    "location": "兰若寺大殿",
                    "dramatic_goal": "借宿",
                    "viewer_must_know": ["宁采臣守礼"],
                    "transition_from_prev": "episode_open",
                    "expected_exit_state": "退守门内",
                }],
            }
        if title == "DramaSceneScript":
            return _six_beat_drama_script()
        if title == "PromptStoryFactsTranslation":
            return {"prompt_story_facts": [f"Fact {i + 1}." for i in range(len(payload["locked_story_facts"]))]}
        if title == "SceneSkeleton":
            fb = str(payload.get("retry_feedback") or "")
            if not fb:
                sk = _skeleton_answer()
                sk["scene_stage"]["layout_summary"] = "兰若寺大殿门口内外分层。"
                return sk
            stage_a_feedbacks.append(fb)
            return _skeleton_answer()
        if title in {"DPBlockingGroupPatch", "PerformanceGroupPatch", "FoleyScenePatch"}:
            stage_b_seen.append(title)
            if title == "DPBlockingGroupPatch":
                return {"shots": [_default_b1_patch(s) for s in payload["shots"]]}
            if title == "PerformanceGroupPatch":
                return {"shots": [_default_b2_patch(s) for s in payload["shots"]]}
            return {
                "shots": [
                    {
                        "shot_id": s["shot_id"],
                        "ambience": "Night rain.",
                        "timeline_sfx": ["Rain drops." for _ in s["window_slots"]],
                    }
                    for s in payload["shots"]
                ]
            }
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(30):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-cjk", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["status"] == "SUCCEEDED", state
    assert len(stage_a_feedbacks) == 1
    assert "scene_stage" in stage_a_feedbacks[0]
    assert set(stage_b_seen) == {"DPBlockingGroupPatch", "PerformanceGroupPatch", "FoleyScenePatch"}


def test_stage_c_adjacent_targets_do_not_double_repair_b1(api, monkeypatch):
    monkeypatch.setenv("SHINE_CHUNKED_SHOTBOARD", "on")
    client, factory, settings, project, masters = _setup_qiannu_project(api, sections=1)
    base = _chain_responder({"asset": masters["宁采臣"]})
    b1_requested_shot_ids: list[list[str]] = []
    s6_prev_shots: list[dict | None] = []
    updated_s5_exit = "{{C4}} leaves the gold ingot on the steps and withdraws into mist."
    stitched_s6_entry = "{{C1}} peers out as the gold ingot rests on the steps."

    def responder(messages, schema):
        title = str(schema.get("title") or "")
        payload = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
        if title == "SeriesArchitecture":
            return {
                "locations": [{"name": "兰若寺大殿", "description": "破败古寺。"}],
                "episodes": [{
                    "episode_id": "ep-01",
                    "opening_hook": "雨夜荒寺敲门声",
                    "climax_beat": "石阶白骨",
                    "cliffhanger": "木门合拢",
                }],
                "scene_slots": [{
                    "production_section_id": "sec-01",
                    "location": "兰若寺大殿",
                    "dramatic_goal": "借宿",
                    "viewer_must_know": ["宁采臣守礼"],
                    "transition_from_prev": "episode_open",
                    "expected_exit_state": "退守门内",
                }],
            }
        if title == "DramaSceneScript":
            return _six_beat_drama_script()
        if title == "PromptStoryFactsTranslation":
            return {"prompt_story_facts": [f"Fact {i + 1}." for i in range(len(payload["locked_story_facts"]))]}
        if title == "SceneSkeleton":
            return _skeleton_answer(s6_motivation="eyeline_match")
        if title == "DPBlockingGroupPatch":
            sids = [s["shot_id"] for s in payload["shots"]]
            b1_requested_shot_ids.append(sids)
            is_retry = bool(payload.get("retry_feedback"))
            if not is_retry and "S5" in sids:
                patches = []
                for s in payload["shots"]:
                    p = _default_b1_patch(s, s5_conflict=(s["shot_id"] == "S5"))
                    if s["shot_id"] == "S6":
                        # Inject a real Stage B-1 hard refusal (PLACEMENT_NOT_IN_CAST) on S6
                        # so S5 and S6 are adjacent Stage C local-repair targets.
                        p["blocking"]["placements"].append({
                            "character": "燕赤霞",
                            "zone": "right_mg",
                            "facing": "facing_left",
                            "posture": "standing",
                            "props": [],
                            "gaze_target": "{{C1}}",
                        })
                    patches.append(p)
                return {"shots": patches}
            if is_retry and sids == ["S5"]:
                fixed = _default_b1_patch(payload["shots"][0], s5_conflict=False)
                fixed["exit_state"] = updated_s5_exit
                return {"shots": [fixed]}
            if is_retry and sids == ["S6"]:
                s6_prev_shots.append(payload.get("previous_shot"))
                stitched = _default_b1_patch(payload["shots"][0])
                stitched["entry_state"] = stitched_s6_entry
                return {"shots": [stitched]}
            return {"shots": [_default_b1_patch(s) for s in payload["shots"]]}
        if title == "PerformanceGroupPatch":
            return {"shots": [_default_b2_patch(s) for s in payload["shots"]]}
        if title == "FoleyScenePatch":
            return {
                "shots": [
                    {
                        "shot_id": s["shot_id"],
                        "ambience": "Night rain.",
                        "timeline_sfx": ["Soft footsteps." for _ in s["window_slots"]],
                    }
                    for s in payload["shots"]
                ]
            }
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(30):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-adj", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["status"] == "SUCCEEDED", state
    assert b1_requested_shot_ids.count(["S5"]) == 1
    assert b1_requested_shot_ids.count(["S6"]) == 1
    assert b1_requested_shot_ids.index(["S5"]) < b1_requested_shot_ids.index(["S6"])
    assert len(s6_prev_shots) == 1
    assert s6_prev_shots[0] is not None
    assert s6_prev_shots[0]["exit_state"] == updated_s5_exit

    with factory() as db:
        dir_task = db.scalars(
            select(AgentTaskRecord).where(
                AgentTaskRecord.project_id == project,
                AgentTaskRecord.role_id == "director",
                AgentTaskRecord.status == "SUCCEEDED",
            )
        ).one()
        tel = dir_task.trace["chunked_shotboard"]
        assert tel["stage_c_local_repairs"] == 2
        assert tel["stage_c_ripple_repairs"] == 0
        board = db.scalars(
            select(AgentArtifact).where(AgentArtifact.project_id == project, AgentArtifact.kind == "SceneShotBoard")
        ).one()
        assert board.payload_json["shots"][5]["entry_state"] == stitched_s6_entry


def test_stage_c_ripple_skips_break_motivation_next_shot(api, monkeypatch):
    monkeypatch.setenv("SHINE_CHUNKED_SHOTBOARD", "on")
    client, factory, settings, project, masters = _setup_qiannu_project(api, sections=1)
    base = _chain_responder({"asset": masters["宁采臣"]})
    b1_requested_shot_ids: list[list[str]] = []

    def responder(messages, schema):
        title = str(schema.get("title") or "")
        payload = json.loads(messages[-1].content.split(SCHEMA_INSTRUCTION)[0])
        if title == "SeriesArchitecture":
            return {
                "locations": [{"name": "兰若寺大殿", "description": "破败古寺。"}],
                "episodes": [{
                    "episode_id": "ep-01",
                    "opening_hook": "雨夜荒寺敲门声",
                    "climax_beat": "石阶白骨",
                    "cliffhanger": "木门合拢",
                }],
                "scene_slots": [{
                    "production_section_id": "sec-01",
                    "location": "兰若寺大殿",
                    "dramatic_goal": "借宿",
                    "viewer_must_know": ["宁采臣守礼"],
                    "transition_from_prev": "episode_open",
                    "expected_exit_state": "退守门内",
                }],
            }
        if title == "DramaSceneScript":
            return _six_beat_drama_script()
        if title == "PromptStoryFactsTranslation":
            return {"prompt_story_facts": [f"Fact {i + 1}." for i in range(len(payload["locked_story_facts"]))]}
        if title == "SceneSkeleton":
            return _skeleton_answer(s6_motivation="time_or_space_jump")
        if title == "DPBlockingGroupPatch":
            sids = [s["shot_id"] for s in payload["shots"]]
            b1_requested_shot_ids.append(sids)
            is_retry = bool(payload.get("retry_feedback"))
            if not is_retry and "S5" in sids:
                return {
                    "shots": [
                        _default_b1_patch(s, s5_conflict=(s["shot_id"] == "S5"))
                        for s in payload["shots"]
                    ]
                }
            if is_retry and sids == ["S5"]:
                fixed = _default_b1_patch(payload["shots"][0], s5_conflict=False)
                fixed["exit_state"] = "{{C4}} leaves the gold ingot on the steps and withdraws into mist."
                return {"shots": [fixed]}
            return {"shots": [_default_b1_patch(s) for s in payload["shots"]]}
        if title == "PerformanceGroupPatch":
            return {"shots": [_default_b2_patch(s) for s in payload["shots"]]}
        if title == "FoleyScenePatch":
            return {
                "shots": [
                    {
                        "shot_id": s["shot_id"],
                        "ambience": "Night rain.",
                        "timeline_sfx": ["Soft footsteps." for _ in s["window_slots"]],
                    }
                    for s in payload["shots"]
                ]
            }
        return base(messages, schema)

    gateway = LLMGateway(SecretStore(settings.secret_store_dir), mock_responder=responder)
    for _ in range(30):
        if not streamline.run_pending_director_storyboard(factory, settings, "worker-skip", gateway=gateway):
            break

    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["status"] == "SUCCEEDED", state
    assert ["S5"] in b1_requested_shot_ids
    assert ["S6"] not in b1_requested_shot_ids

    with factory() as db:
        dir_task = db.scalars(
            select(AgentTaskRecord).where(
                AgentTaskRecord.project_id == project,
                AgentTaskRecord.role_id == "director",
                AgentTaskRecord.status == "SUCCEEDED",
            )
        ).one()
        tel = dir_task.trace["chunked_shotboard"]
        assert tel["stage_c_local_repairs"] == 1
        assert tel["stage_c_ripple_repairs"] == 0

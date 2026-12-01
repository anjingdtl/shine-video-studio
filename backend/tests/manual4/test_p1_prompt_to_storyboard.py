"""Tests for Manual4 Stage 1 prompt-to-storyboard reverse extraction and Stage 3 draft prefill."""

from __future__ import annotations

import json
import struct
import zlib

import httpx
import pytest
from fastapi.testclient import TestClient

from shine.config import Settings
from shine.db import Base, make_engine, make_session_factory
from shine.http_env import build_text_client
from shine.main import create_app
from shine.manual4.prompts.bulk_import import split_prompt_document
from shine.manual4.storage.models import (
    M4AuditEvent,
    M4ManualPromptRevision,
    M4Shot,
)
from shine.manual4.storyboard.parser import parse_m4_document
from shine.manual4.storyboard.prompt_extractor import (
    extract_dialogue_from_prompt,
    extract_prompt_shot_duration,
)
from shine.models import ProviderProfile

pytestmark = pytest.mark.integration

LOCAL_ACTION_HEADERS = {"x-shine-local-action": "1"}


def _minimal_png(width: int = 16, height: int = 16) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanlines = b"".join(b"\x00" + (b"\x30\x70\xc0" * width) for _ in range(height))
    idat = zlib.compress(raw_scanlines)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _setup_m4_client(tmp_path):
    db_path = tmp_path / "shine.db"
    database_url = f"sqlite:///{db_path.as_posix()}"
    engine = make_engine(database_url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    settings = Settings(data_dir=tmp_path, database_url=database_url, node_pack_gate="diagnose")
    app = create_app(settings=settings, database_url=database_url, asset_root=tmp_path)
    app.state.engine.dispose()
    app.state.engine = engine
    app.state.session_factory = factory
    return app, tmp_path


def _create_m4_project(client: TestClient, title: str = "提示词直导测试") -> str:
    resp = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL_ACTION_HEADERS,
        json={"title": title, "max_shot_seconds": 15.0},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


def test_split_prompt_document_and_three_tier_duration_adjudication():
    # Structured JSON path
    raw_json = json.dumps(
        {
            "prompts": [
                {"episode_no": 1, "shot_no": 1, "parsed_seconds": 6, "prompt_text": "Shot 1 body\nline 2"},
                {"shot_code": "ep02-s07", "prompt_text": "[0-4s] intro [4-8.5s] ending"},
            ]
        },
        ensure_ascii=False,
    ).encode("utf-8")
    parsed_json = parse_m4_document("prompts.json", raw_json)
    segs, extractor = split_prompt_document(parsed_json)
    assert extractor == "structured_json"
    assert len(segs) == 2
    assert segs[0]["shot_code"] == "ep01-s01"
    assert segs[0]["verbatim_verified"] is True
    assert segs[1]["parsed_seconds"] is None
    assert (segs[1]["episode_no"], segs[1]["shot_no"]) == (2, 7)

    formatted = parse_m4_document(
        "prompts.md", "## 第1镜\n**推荐时长**：**8s**\n描述一  \n  描述二".encode(),
    )
    formatted_shots, _ = split_prompt_document(formatted)
    assert formatted_shots[0]["parsed_seconds"] == 8.0
    assert formatted_shots[0]["prompt_text"] == "描述一  \n  描述二"

    # Three-tier duration adjudication
    assert extract_prompt_shot_duration(6.0, "[0-9s] body") == (6.0, "header")
    assert extract_prompt_shot_duration(None, "[0-4s] walks [4-8.5s] turns") == (8.5, "timeline")
    assert extract_prompt_shot_duration(None, "0:00-0:07 steady pan") == (7.0, "timeline")
    assert extract_prompt_shot_duration(None, "walks for 10s in rain") == (None, "none")
    assert extract_prompt_shot_duration(None, "<d>请等5-10秒</d>") == (None, "none")

    # Deterministic <d> dialogue extraction
    d_lines, from_d = extract_dialogue_from_prompt(
        '林晚低声说：<d>你怎么才来？</d> 然后转身说 <d>[Chinese] 陈默：快走吧！</d>'
    )
    assert from_d is True
    assert d_lines == [
        {"speaker": "林晚", "text": "你怎么才来？"},
        {"speaker": "陈默", "text": "快走吧！"},
    ]
    assert len(extract_dialogue_from_prompt("<d>快走！</d> [cut] <d>快走！</d>")[0]) == 2


def test_prompt_to_storyboard_header_seconds_llm_reverse_and_verbatim_isolation(tmp_path):
    app, _ = _setup_m4_client(tmp_path)

    def mock_reverse_llm(batch_json: str):
        req = json.loads(batch_json)
        assert len(req["segments"]) == 2
        return {
            "shots": [
                {
                    "segment_index": 0,
                    "summary": "雨夜窄巷中林晚撑伞回头",
                    # Attempted unauthorized overwrites MUST be ignored
                    "prompt_text": "ILLEGAL REWRITE",
                    "target_seconds": 99.0,
                    "requested_assets": [
                        {"family": "character", "name": "林晚（女主，雨衣版）", "variant": ""},
                        {"family": "scene", "name": "雨夜窄巷", "variant": ""},
                        {"family": "prop", "name": "油纸伞", "variant": ""},
                    ],
                    "dialogue": [{"speaker": "林晚", "text": "你怎么才来？"}],
                },
                {
                    "segment_index": 1,
                    "summary": "林晚撑伞走近路灯",
                    "prompt_text": "ANOTHER ILLEGAL REWRITE",
                    "target_seconds": 12.0,
                    "requested_assets": [
                        {"family": "character", "name": "林晚", "variant": ""},
                        {"family": "scene", "name": "雨夜窄巷", "variant": ""},
                    ],
                    "dialogue": [],
                },
            ]
        }

    app.state.m4_llm_responder = mock_reverse_llm
    prompt_body_1 = (
        "subject_definitions:\n"
        "<Subject 1>: 林晚（雨衣版）\n"
        "detailed_description:\n"
        "雨夜窄巷中 <Subject 1> 撑着油纸伞缓缓回头，低声说：<d>你怎么才来？</d>"
    )
    prompt_body_2 = (
        "subject_definitions:\n"
        "<Subject 1>: 林晚\n"
        "detailed_description:\n"
        "<Subject 1> 走向巷口昏黄的路灯，雨水顺伞沿滑落。"
    )
    doc = f"第1集：雨夜重逢\n第1镜（6s）\n{prompt_body_1}\n第2镜（8s）\n{prompt_body_2}\n"

    with TestClient(app) as client:
        pid = _create_m4_project(client)
        imp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": doc, "filename": "prompts.txt", "import_mode": "prompts", "use_llm": "true"},
        )
        assert imp.status_code == 201, imp.text
        draft = imp.json()["draft"]
        payload = draft["payload"]
        assert payload["import_mode"] == "prompts"
        assert payload["extractor"] == "llm_assisted"

        shots = payload["episodes"][0]["shots"]
        assert len(shots) == 2

        # Verbatim prompt and header seconds must be preserved untouched
        assert shots[0]["target_seconds"] == 6.0
        assert shots[0]["source_prompt_text"] == prompt_body_1
        assert shots[0]["source_prompt_parsed_seconds"] == 6.0
        assert shots[0]["source_prompt_duration_source"] == "header"
        assert shots[0]["source_prompt_verbatim_verified"] is True
        assert shots[0]["summary"] == "雨夜窄巷中林晚撑伞回头"
        assert shots[0]["dialogue"] == [{"speaker": "林晚", "text": "你怎么才来？"}]
        # Intro variant unified cleanly across Shot 1 & Shot 2
        assert shots[0]["requested_assets"] == [
            {"family": "character", "name": "林晚", "variant": ""},
            {"family": "scene", "name": "雨夜窄巷", "variant": ""},
            {"family": "prop", "name": "油纸伞", "variant": ""},
        ]

        assert shots[1]["target_seconds"] == 8.0
        assert shots[1]["source_prompt_text"] == prompt_body_2
        assert shots[1]["source_prompt_duration_source"] == "header"
        assert shots[1]["source_prompt_verbatim_verified"] is True

        with app.state.m4_session_factory() as mdb:
            imp_audit = (
                mdb.query(M4AuditEvent)
                .filter_by(project_id=pid, event_type="M4_STORYBOARD_IMPORTED")
                .one()
            )
            assert imp_audit.payload["import_mode"] == "prompts"


def test_prompt_to_storyboard_timeline_fallback_missing_duration_prefill_and_freeze(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    prompt_doc = (
        "ep01-s01\n"
        "[0-4s] <Subject 1> stands under the eaves in heavy rain.\n"
        "[4-8.5s] <Subject 1> steps forward and says: <d>你来了？</d>\n"
        "ep01-s02\n"
        "[0:00-0:07] Wide shot of the wet stone bridge under warm lanterns.\n"
        "ep01-s03\n"
        "Silence falls over the empty alley for a long moment.\n"
    )

    with TestClient(app) as client:
        pid = _create_m4_project(client, title="时间轴兜底与预填测试")
        imp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": prompt_doc, "filename": "timeline_prompts.txt", "import_mode": "prompts"},
        )
        assert imp.status_code == 201, imp.text
        draft = imp.json()["draft"]
        payload = draft["payload"]
        shots = payload["episodes"][0]["shots"]
        assert len(shots) == 3

        # Shot 1: timeline 8.5s
        assert shots[0]["target_seconds"] == 8.5
        assert shots[0]["source_prompt_duration_source"] == "timeline"
        assert shots[0]["source_prompt_parsed_seconds"] == 8.5
        assert shots[0]["dialogue"] == [{"speaker": "", "text": "你来了？"}]

        # Shot 2: clock timeline 7.0s
        assert shots[1]["target_seconds"] == 7.0
        assert shots[1]["source_prompt_duration_source"] == "timeline"

        # Shot 3: no duration -> strictly None, NOT guessed
        assert shots[2]["target_seconds"] is None
        assert shots[2]["source_prompt_duration_source"] == "none"

        amb_codes = {(a["shot_code"], a["code"]) for a in payload["ambiguities"]}
        assert ("ep01-s01", "M4_DURATION_INFERRED_FROM_TIMELINE") in amb_codes
        assert ("ep01-s02", "M4_DURATION_INFERRED_FROM_TIMELINE") in amb_codes
        assert ("ep01-s03", "M4_MISSING_EXPLICIT_DURATION") in amb_codes

        # Confirm must block until Shot 3 duration is filled
        blocked_conf = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": draft["revision"]},
        )
        assert blocked_conf.status_code == 422
        assert blocked_conf.json()["detail"]["code"] == "M4_SHOT_DURATION_MISSING"

        # User fills Shot 3 duration and adds a character requirement for binding
        payload["episodes"][0]["shots"][2]["target_seconds"] = 6.0
        for sh in payload["episodes"][0]["shots"]:
            sh["requested_assets"] = [{"family": "character", "name": "林晚", "variant": ""}]
        saved = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": draft["revision"], "payload": payload},
        )
        assert saved.status_code == 200
        # Verify source_prompt_text survives draft save
        saved_shots = saved.json()["draft"]["payload"]["episodes"][0]["shots"]
        assert all(sh.get("source_prompt_text") for sh in saved_shots)

        # Confirm with default prefill_prompt_drafts=True
        conf = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": saved.json()["draft"]["revision"]},
        )
        assert conf.status_code == 200, conf.text
        conf_body = conf.json()
        assert conf_body["prefilled_prompts"] == ["ep01-s01", "ep01-s02", "ep01-s03"]
        assert conf_body["prefill_skipped"] == []

        with app.state.m4_session_factory() as mdb:
            db_shots = mdb.query(M4Shot).filter_by(project_id=pid).order_by(M4Shot.shot_no).all()
            assert len(db_shots) == 3
            revs = [
                mdb.query(M4ManualPromptRevision).filter_by(shot_id=s.id, status="DRAFT").one()
                for s in db_shots
            ]
            # save_prompt_draft normalized <d> in shot 1 while preserving verbatim prompt wording
            assert "<d>[Chinese] 你来了？</d>" in revs[0].prompt_text
            assert "[0-4s] <Subject 1> stands under the eaves in heavy rain." in revs[0].prompt_text
            assert revs[1].prompt_text == "[0:00-0:07] Wide shot of the wet stone bridge under warm lanterns."
            assert revs[2].prompt_text == "Silence falls over the empty alley for a long moment."

            prefill_audit = (
                mdb.query(M4AuditEvent)
                .filter_by(project_id=pid, event_type="M4_PROMPT_PREFILLED_FROM_STORYBOARD")
                .one()
            )
            assert prefill_audit.stage == "prompts"
            assert prefill_audit.payload["prefilled_prompts"] == ["ep01-s01", "ep01-s02", "ep01-s03"]

        # Promote reference asset and chain directly into batch-freeze without re-sending prompt_text
        mat = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        req_id = mat["requirements"][0]["id"]
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
            files={"file": ("linwan.png", _minimal_png(), "image/png")},
        ).json()["asset"]
        prom = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        ).json()
        shot_ids = [s["id"] for s in prom["state"]["shots"]]

        frozen = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/batch-freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"items": [{"shot_id": sid} for sid in shot_ids]},
        )
        assert frozen.status_code == 200, frozen.text
        assert frozen.json()["frozen_shot_ids"] == shot_ids
        assert frozen.json()["errors"] == []


def test_reconfirm_preserves_existing_draft_and_frozen_prompts_without_overwriting(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    doc = (
        "ep01-s01 (6s)\nOriginal shot 1 prompt.\n"
        "ep01-s02 (6s)\nOriginal shot 2 prompt.\n"
    )
    with TestClient(app) as client:
        pid = _create_m4_project(client, title="重确认防覆盖测试")
        imp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": doc, "import_mode": "prompts"},
        ).json()["draft"]
        payload = imp["payload"]
        for sh in payload["episodes"][0]["shots"]:
            sh["requested_assets"] = [{"family": "character", "name": "林晚", "variant": ""}]
        saved1 = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": imp["revision"], "payload": payload},
        ).json()["draft"]
        conf1 = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": saved1["revision"], "prefill_prompt_drafts": True},
        )
        assert conf1.status_code == 200
        assert conf1.json()["prefilled_prompts"] == ["ep01-s01", "ep01-s02"]

        # Bind reference so Shot 1 can be frozen
        mat = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        req_id = mat["requirements"][0]["id"]
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
            files={"file": ("linwan.png", _minimal_png(), "image/png")},
        ).json()["asset"]
        shots_v1 = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        ).json()["state"]["shots"]
        s1_id, s2_id = shots_v1[0]["id"], shots_v1[1]["id"]

        # User customizes & freezes Shot 1; user customizes Shot 2 draft without freezing
        frozen_text = "User frozen custom prompt for shot 1."
        edited_draft_text = "User edited draft prompt for shot 2."
        r_freeze = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": frozen_text},
        )
        assert r_freeze.status_code == 200
        newer_draft_text = "New draft for shot 1 after freezing."
        newer_draft = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": newer_draft_text},
        )
        assert newer_draft.status_code == 200
        r_draft = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s2_id}/prompt/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": edited_draft_text},
        )
        assert r_draft.status_code == 200

        # Add Shot 3 with source_prompt_text and re-confirm storyboard
        payload2 = client.get(f"/api/v1/manual4/projects/{pid}/storyboard/draft").json()["draft"]["payload"]
        payload2["episodes"][0]["shots"].append(
            {
                "episode_code": "ep01",
                "shot_no": 3,
                "shot_code": "ep01-s03",
                "target_seconds": 5.0,
                "summary": "新增第三镜",
                "dialogue": [],
                "requested_assets": [{"family": "character", "name": "林晚", "variant": ""}],
                "source_prompt_text": "Brand new shot 3 prompt.",
                "source_prompt_parsed_seconds": 5.0,
                "source_prompt_duration_source": "header",
                "source_prompt_verbatim_verified": True,
            }
        )
        saved2 = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"payload": payload2},
        ).json()["draft"]
        conf2 = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": saved2["revision"], "prefill_prompt_drafts": True},
        )
        assert conf2.status_code == 200, conf2.text
        c2 = conf2.json()
        assert c2["confirmed"]["source_sha256"] == imp["source_sha256"]
        assert c2["prefilled_prompts"] == ["ep01-s03"]
        assert c2["prefill_skipped"] == [
            {"shot_code": "ep01-s01", "reason": "existing_prompt_preserved"},
            {"shot_code": "ep01-s02", "reason": "existing_prompt_preserved"},
        ]

        # Verify Stage 3 production state preserves Shot 1 FROZEN, Shot 2 edited DRAFT, and prefilled Shot 3
        prod_shots = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()["episodes"][0]["shots"]
        by_code = {s["shot_code"]: s for s in prod_shots}
        assert by_code["ep01-s01"]["frozen_prompt"]["prompt_text"] == frozen_text
        assert by_code["ep01-s01"]["draft_prompt"]["prompt_text"] == newer_draft_text
        assert by_code["ep01-s01"]["prompt_valid_for_run"] is True
        assert by_code["ep01-s02"]["draft_prompt"]["prompt_text"] == edited_draft_text
        assert by_code["ep01-s03"]["draft_prompt"]["prompt_text"] == "Brand new shot 3 prompt."


def test_prompt_import_remote_consent_loopback_trust_env_batching_and_malformed_json(tmp_path, monkeypatch):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app, raise_server_exceptions=False) as client:
        pid = _create_m4_project(client, title="外调安全测试")
        with app.state.session_factory.begin() as sdb:
            sdb.add(
                ProviderProfile(
                    id="llm-remote-p1",
                    name="Remote DeepSeek",
                    kind="openai_compatible",
                    model="deepseek-chat",
                    base_url="https://api.deepseek.com",
                )
            )
            sdb.add(
                ProviderProfile(
                    id="llm-local-p1",
                    name="Local Ollama",
                    kind="ollama",
                    model="qwen2.5:7b",
                    base_url="http://127.0.0.1:11434",
                )
            )

        # 1. Remote LLM without consent -> 409 M4_REMOTE_LLM_CONSENT_REQUIRED
        denied = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={
                "text": "ep01-s01 (6s)\nRainy street shot.",
                "import_mode": "prompts",
                "use_llm": "true",
                "llm_profile_id": "llm-remote-p1",
                "remote_consent": "false",
            },
        )
        assert denied.status_code == 409
        assert denied.json()["detail"]["code"] == "M4_REMOTE_LLM_CONSENT_REQUIRED"

        # 2. Loopback LLM must pass trust_env=False and batch >6 shots without truncation
        eight_shots_doc = "\n".join(
            f"ep01-s{i:02d} (5s)\nShot {i} cinematic alley scene with character walking."
            for i in range(1, 9)
        )
        observed_calls: list[dict] = []

        def complete_batch(request):
            body = json.loads(request.content)
            user_msg = json.loads(body["messages"][1]["content"])
            observed_calls.append({"count": len(user_msg["segments"])})
            shots_out = [
                {
                    "segment_index": seg["segment_index"],
                    "summary": f"镜头{seg['segment_index'] + 1}摘要",
                    "requested_assets": [],
                    "dialogue": [],
                }
                for seg in user_msg["segments"]
            ]
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps({"shots": shots_out})}}]},
            )

        observed_trust_env: list[bool] = []

        def mock_client(url, timeout, **options):
            client = build_text_client(url, timeout, transport=httpx.MockTransport(complete_batch), **options)
            observed_trust_env.append(client.trust_env)
            return client

        monkeypatch.setattr("shine.llm.openai_compatible.build_text_client", mock_client)
        ok_local = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={
                "text": eight_shots_doc,
                "import_mode": "prompts",
                "use_llm": "true",
                "llm_profile_id": "llm-local-p1",
            },
        )
        assert ok_local.status_code == 201, ok_local.text
        assert len(observed_calls) == 2  # 6 + 2 batched, zero silent truncation
        assert observed_trust_env == [False, False]
        assert sum(c["count"] for c in observed_calls) == 8
        shots = ok_local.json()["draft"]["payload"]["episodes"][0]["shots"]
        assert [shot["target_seconds"] for shot in shots] == [5.0] * 8
        assert shots[-1]["source_prompt_text"] == "Shot 8 cinematic alley scene with character walking."

        # 3. Malformed LLM JSON -> 502 M4_LLM_EXTRACT_FAILED
        def bad_completion(_request):
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"shots": [broken'}}]},
            )

        monkeypatch.setattr(
            "shine.llm.openai_compatible.build_text_client",
            lambda *_args, **options: httpx.Client(transport=httpx.MockTransport(bad_completion), **options),
        )
        bad_resp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={
                "text": "ep01-s01 (6s)\nRainy street shot.",
                "import_mode": "prompts",
                "use_llm": "true",
                "llm_profile_id": "llm-local-p1",
            },
        )
        assert bad_resp.status_code == 502
        assert bad_resp.json()["detail"]["code"] == "M4_LLM_EXTRACT_FAILED"


def test_unverified_llm_segment_is_not_prefilled_and_failed_import_preserves_draft(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    source_body = "The camera holds on a window and then follows the shadow. " * 5
    source_body = source_body.strip()
    altered_prompt = source_body + "\nNew line!"

    def responder(text):
        if text.startswith('{"segments"'):
            return {"shots": []}
        return {"segments": [{"prompt_text": altered_prompt, "parsed_seconds": 6.0}]}

    app.state.m4_llm_responder = responder
    with TestClient(app) as client:
        pid = _create_m4_project(client)
        root = f"/api/v1/manual4/projects/{pid}/storyboard"
        imported = client.post(f"{root}/import", headers=LOCAL_ACTION_HEADERS, data={
            "text": source_body, "import_mode": "prompts", "use_llm": "true",
        })
        assert imported.status_code == 201, imported.text
        draft = imported.json()["draft"]
        shot = draft["payload"]["episodes"][0]["shots"][0]
        assert shot["target_seconds"] is None
        assert shot["source_prompt_verbatim_verified"] is False

        for data in (
            {"text": "无法识别的输入"},
            {"text": '{"prompts":[{"shot_no":"错","prompt_text":"镜头"}]}', "filename": "broken.json"},
            {"text": '{"prompts":[{"parsed_seconds":1e999,"prompt_text":"镜头","shot_no":1}]}',
             "filename": "wrong.json"},
        ):
            rejected = client.post(f"{root}/import", headers=LOCAL_ACTION_HEADERS, data={
                **data, "import_mode": "prompts",
            })
            assert rejected.status_code == 422, rejected.text
            assert client.get(f"{root}/draft").json()["draft"] == draft

        shot["target_seconds"] = 6
        saved = client.put(f"{root}/draft", headers=LOCAL_ACTION_HEADERS, json={
            "payload": draft["payload"], "expected_revision": draft["revision"],
        }).json()["draft"]
        stale = client.post(f"{root}/confirm", headers=LOCAL_ACTION_HEADERS, json={
            "expected_revision": draft["revision"], "expected_summary_sha256": draft["summary_sha256"],
        })
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "M4_STORYBOARD_REVISION_CONFLICT"
        confirmed = client.post(f"{root}/confirm", headers=LOCAL_ACTION_HEADERS, json={
            "expected_revision": saved["revision"], "expected_summary_sha256": saved["summary_sha256"],
        })
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["prefilled_prompts"] == []
        assert confirmed.json()["prefill_skipped"] == [{"shot_code": "ep01-s01", "reason": "verbatim_unverified"}]

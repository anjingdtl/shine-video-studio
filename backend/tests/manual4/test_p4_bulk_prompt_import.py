"""Tests for Manual4 bulk H3 prompt import, ±2s duration gate, and verbatim safety."""

from __future__ import annotations

import json
import struct
import zlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from shine.config import Settings
from shine.db import Base, make_engine, make_session_factory
from shine.http_env import build_text_client
from shine.main import create_app
from shine.manual4.prompts.bulk_import import (
    M4_PROMPT_DURATION_TOLERANCE_S,
    evaluate_prompt_duration_mismatch,
    split_prompts_deterministic,
)
from shine.manual4.storage.models import (
    M4AuditEvent,
    M4EpisodePlan,
    M4ManualPromptRevision,
    M4Shot,
    M4StoryboardRevision,
)
from shine.models import ProviderProfile

pytestmark = pytest.mark.integration

LOCAL_ACTION_HEADERS = {"x-shine-local-action": "1"}


def _minimal_png(width: int = 16, height: int = 16) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanlines = b"".join(b"\x00" + (b"\x20\x60\xd0" * width) for _ in range(height))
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


def _prepare_three_shots_materials_ready(client: TestClient) -> tuple[str, list[dict]]:
    pid = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL_ACTION_HEADERS,
        json={"title": "整份提示词批量导入测试", "max_shot_seconds": 15.0},
    ).json()["id"]
    raw_text = (
        "第1集：雨夜重逢（目标总时长：20s）\n"
        "第1镜（6s）：雨夜窄巷中林晚撑伞回头。\n"
        "人物：林晚\n"
        "第2镜（8s）：林晚独自走近路灯。\n"
        "人物：林晚\n"
        "第3镜（6s）：林晚停步望向巷口。\n"
        "人物：林晚\n"
    )
    imp = client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/import",
        headers=LOCAL_ACTION_HEADERS,
        data={"text": raw_text, "filename": "plan.txt"},
    )
    assert imp.status_code == 201
    conf = client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
        headers=LOCAL_ACTION_HEADERS,
        json={"acknowledge_duration_mismatch": False},
    )
    assert conf.status_code == 200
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
    return pid, prom["state"]["shots"]


def test_evaluate_prompt_duration_mismatch_boundaries():
    assert M4_PROMPT_DURATION_TOLERANCE_S == 2.0

    unlabeled = evaluate_prompt_duration_mismatch(None, 6.0)
    assert unlabeled["status"] == "unlabeled"
    assert unlabeled["blocking"] is False
    assert unlabeled["delta_seconds"] is None

    exact = evaluate_prompt_duration_mismatch(6.0, 6.0)
    assert exact["status"] == "exact"
    assert exact["blocking"] is False
    assert exact["delta_seconds"] == 0.0

    plus_two = evaluate_prompt_duration_mismatch(8.0, 6.0)
    assert plus_two["status"] == "within_tolerance"
    assert plus_two["blocking"] is False
    assert plus_two["delta_seconds"] == 2.0

    minus_two = evaluate_prompt_duration_mismatch(4.0, 6.0)
    assert minus_two["status"] == "within_tolerance"
    assert minus_two["blocking"] is False
    assert minus_two["delta_seconds"] == -2.0

    over_plus = evaluate_prompt_duration_mismatch(8.1, 6.0)
    assert over_plus["status"] == "mismatch"
    assert over_plus["blocking"] is True
    assert over_plus["code"] == "M4_PROMPT_DURATION_MISMATCH"
    assert "设置与提示词不符" in over_plus["message"]

    over_minus = evaluate_prompt_duration_mismatch(3.9, 6.0)
    assert over_minus["status"] == "mismatch"
    assert over_minus["blocking"] is True
    assert over_minus["code"] == "M4_PROMPT_DURATION_MISMATCH"


def test_deterministic_splitter_headers_and_body_duration_isolation():
    doc = (
        "## ep01-s01 (6s)\n"
        "subject_definitions:\n"
        "<Subject 1>: 林晚\n"
        "detailed_description:\n"
        "At 00:02.000, <Subject 1> walks for 12s under rain and says: <d>你来了？</d>\n"
        "### 第2镜 [8秒]\n"
        "detailed_description:\n"
        "[cut] Close-up on lantern.\n"
        "Shot 3 - 时长: 6s\n"
        "detailed_description:\n"
        "Wide alley view.\n"
        "S04：\n"
        "detailed_description:\n"
        "Silence for 10s at end.\n"
    )
    segs = split_prompts_deterministic(doc)
    assert len(segs) == 4
    assert segs[0]["shot_code_hint"] == "ep01-s01"
    assert segs[0]["parsed_seconds"] == 6.0
    assert "<d>你来了？</d>" in segs[0]["prompt_text"]
    assert "ep01-s01" not in segs[0]["prompt_text"]

    assert segs[1]["shot_no"] == 2
    assert segs[1]["parsed_seconds"] == 8.0
    assert "[cut] Close-up on lantern." in segs[1]["prompt_text"]

    assert segs[2]["shot_no"] == 3
    assert segs[2]["parsed_seconds"] == 6.0
    assert segs[2]["prompt_text"] == "detailed_description:\nWide alley view."

    # Body "10s" must NOT be mistaken for shot header duration
    assert segs[3]["shot_no"] == 4
    assert segs[3]["parsed_seconds"] is None


def test_bulk_parse_and_apply_preserves_storyboard_truth_and_blocks_over_2s(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_three_shots_materials_ready(client)
        s1, s2, s3 = shots[0], shots[1], shots[2]

        # Snapshot original storyboard ledger values to verify byte-for-byte immutability
        with app.state.m4_session_factory() as mdb:
            rev_before = mdb.query(M4StoryboardRevision).filter_by(project_id=pid, status="CONFIRMED").one()
            ep_before = mdb.query(M4EpisodePlan).filter_by(project_id=pid).one()
            shots_before = {
                sh.id: (sh.target_seconds, sh.revision, sh.content_sha256)
                for sh in mdb.query(M4Shot).filter_by(project_id=pid).all()
            }
            payload_before = json.dumps(rev_before.payload, sort_keys=True, ensure_ascii=False)
            planned_total_before = ep_before.planned_total_seconds

        bulk_text = (
            "ep01-s01 (8.0s)\n"  # planned=6s -> delta=+2.0s -> within_tolerance (ALLOWED)
            "subject_definitions:\n<Subject 1>: 林晚\n"
            "detailed_description:\n<Subject 1> turns back and says: <d>你好</d>\n"
            "ep01-s02 (10.1s)\n"  # planned=8s -> delta=+2.1s -> mismatch (BLOCKED)
            "subject_definitions:\n<Subject 1>: 林晚\n"
            "detailed_description:\n<Subject 1> walks slowly.\n"
            "第3镜\n"  # unlabeled -> uses planned 6s (ALLOWED)
            "subject_definitions:\n<Subject 1>: 林晚\n"
            "detailed_description:\n<Subject 1> stops at the corner.\n"
        )
        parsed = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/bulk-parse",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": bulk_text, "filename": "all_prompts.txt"},
        )
        assert parsed.status_code == 200
        body = parsed.json()
        assert body["summary"]["extractor"] == "deterministic"
        assert body["summary"]["total_segments"] == 3
        assert body["summary"]["matched_count"] == 3
        assert body["summary"]["mismatch_count"] == 1
        assert body["summary"]["missing_shot_codes"] == []

        seg1, seg2, seg3 = body["segments"]
        assert seg1["matched_shot_id"] == s1["id"]
        assert seg1["duration_check"]["status"] == "within_tolerance"
        assert seg1["duration_check"]["blocking"] is False
        assert seg1["verbatim_verified"] is True

        assert seg2["matched_shot_id"] == s2["id"]
        assert seg2["duration_check"]["status"] == "mismatch"
        assert seg2["duration_check"]["blocking"] is True
        assert seg2["duration_check"]["code"] == "M4_PROMPT_DURATION_MISMATCH"

        assert seg3["matched_shot_id"] == s3["id"]
        assert seg3["duration_check"]["status"] == "unlabeled"
        assert seg3["duration_check"]["blocking"] is False

        # Even if caller forces all 3 items into bulk-apply, server re-adjudicates and blocks seg2!
        applied = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/bulk-apply",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "items": [
                    {
                        "shot_id": s1["id"],
                        "prompt_text": seg1["prompt_text"],
                        "parsed_seconds": seg1["parsed_seconds"],
                    },
                    {
                        "shot_id": s2["id"],
                        "prompt_text": seg2["prompt_text"],
                        "parsed_seconds": seg2["parsed_seconds"],
                    },
                    {
                        "shot_id": s3["id"],
                        "prompt_text": seg3["prompt_text"],
                        "parsed_seconds": seg3["parsed_seconds"],
                    },
                ]
            },
        )
        assert applied.status_code == 200
        app_body = applied.json()
        assert app_body["applied_shot_ids"] == [s1["id"], s3["id"]]
        assert len(app_body["blocked"]) == 1
        assert app_body["blocked"][0]["shot_id"] == s2["id"]
        assert app_body["blocked"][0]["code"] == "M4_PROMPT_DURATION_MISMATCH"

        # Import saves the confirmed source verbatim and leaves s2 and the storyboard alone.
        with app.state.m4_session_factory() as mdb:
            s1_draft = mdb.query(M4ManualPromptRevision).filter_by(shot_id=s1["id"], status="DRAFT").one()
            assert s1_draft.prompt_text == seg1["prompt_text"]
            assert "<d>你好</d>" in s1_draft.prompt_text
            assert mdb.query(M4ManualPromptRevision).filter_by(shot_id=s2["id"]).count() == 0

            rev_after = mdb.query(M4StoryboardRevision).filter_by(project_id=pid, status="CONFIRMED").one()
            ep_after = mdb.query(M4EpisodePlan).filter_by(project_id=pid).one()
            shots_after = {
                sh.id: (sh.target_seconds, sh.revision, sh.content_sha256)
                for sh in mdb.query(M4Shot).filter_by(project_id=pid).all()
            }
            assert json.dumps(rev_after.payload, sort_keys=True, ensure_ascii=False) == payload_before
            assert ep_after.planned_total_seconds == planned_total_before
            assert shots_after == shots_before

            audit = (
                mdb.query(M4AuditEvent)
                .filter_by(project_id=pid, event_type="M4_PROMPT_BULK_IMPORTED")
                .one()
            )
            assert audit.payload["applied"] == 2
            assert audit.payload["blocked"] == 1

        # Applied drafts seamlessly chain into batch-freeze
        frozen = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/batch-freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"items": [{"shot_id": s1["id"]}, {"shot_id": s3["id"]}]},
        )
        assert frozen.status_code == 200
        assert frozen.json()["frozen_shot_ids"] == [s1["id"], s3["id"]]


def test_bulk_apply_reports_duplicate_target_and_keeps_first_prompt(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_three_shots_materials_ready(client)
        shot = shots[0]
        first_prompt = "detailed_description:\nThe first prompt stays."
        response = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/bulk-apply",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "items": [
                    {"shot_id": shot["id"], "prompt_text": first_prompt},
                    {"shot_id": shot["id"], "prompt_text": "detailed_description:\nA duplicate prompt."},
                ]
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["applied_shot_ids"] == [shot["id"]]
        assert result["skipped"] == [
            {
                "shot_id": shot["id"],
                "shot_code": shot["shot_code"],
                "code": "M4_PROMPT_DUPLICATE_SHOT",
                "reason": "同一批次中存在重复目标镜头，已保留首条并跳过此项。",
            }
        ]
        with app.state.m4_session_factory() as mdb:
            draft = mdb.query(M4ManualPromptRevision).filter_by(shot_id=shot["id"]).one()
            assert draft.prompt_text == first_prompt
            audit = mdb.query(M4AuditEvent).filter_by(project_id=pid, event_type="M4_PROMPT_BULK_IMPORTED").one()
            assert audit.payload["requested"] == 2
            assert audit.payload["skipped"] == 1


def test_bulk_parse_llm_chunking_remote_consent_and_loopback_trust_env(tmp_path, monkeypatch):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_three_shots_materials_ready(client)

        with app.state.session_factory.begin() as sdb:
            sdb.add(
                ProviderProfile(
                    id="llm-remote-bulk",
                    name="Remote DeepSeek",
                    kind="openai_compatible",
                    model="deepseek-chat",
                    base_url="https://api.deepseek.com",
                )
            )
            sdb.add(
                ProviderProfile(
                    id="llm-local-bulk",
                    name="Local Ollama",
                    kind="ollama",
                    model="qwen2.5:7b",
                    base_url="http://127.0.0.1:11434",
                )
            )

        # Remote LLM without consent -> 409 M4_REMOTE_LLM_CONSENT_REQUIRED
        denied = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/bulk-parse",
            headers=LOCAL_ACTION_HEADERS,
            data={
                "text": "Unstructured prompt paragraph one.\n\nParagraph two.",
                "use_llm": "true",
                "llm_profile_id": "llm-remote-bulk",
                "remote_consent": "false",
            },
        )
        assert denied.status_code == 409
        assert denied.json()["detail"]["code"] == "M4_REMOTE_LLM_CONSENT_REQUIRED"

        # Long unstructured text (> 4500 chars) triggers chunk_storyboard_text + mock responder
        para1 = "A rainy alley night with <Subject 1> holding an umbrella. " * 45
        para2 = "<Subject 1> walks slowly under the warm streetlamp. " * 45
        para3 = "<Subject 1> stops at the intersection looking ahead."
        long_unstructured = f"{para1}\n\n{para2}\n\n{para3}"
        assert len(long_unstructured) > 4500

        seen_chunks: list[str] = []

        def fake_bulk_llm(chunk_text: str):
            idx = len(seen_chunks)
            seen_chunks.append(chunk_text)
            if idx == 0:
                return {
                    "segments": [
                        {
                            "shot_code_hint": None,
                            "episode_no": None,
                            "shot_no": None,
                            "parsed_seconds": None,
                            "prompt_text": para1.strip(),
                        }
                    ]
                }
            return {
                "segments": [
                    {
                        "shot_code_hint": None,
                        "episode_no": None,
                        "shot_no": None,
                        "parsed_seconds": 8.0,
                        "prompt_text": "Rewritten summary that does not exist verbatim in source.",
                    }
                ]
            }

        app.state.m4_llm_responder = fake_bulk_llm
        ok_remote = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/bulk-parse",
            headers=LOCAL_ACTION_HEADERS,
            data={
                "text": long_unstructured,
                "use_llm": "true",
                "llm_profile_id": "llm-remote-bulk",
                "remote_consent": "true",
            },
        )
        assert ok_remote.status_code == 200
        assert len(seen_chunks) >= 2
        res_data = ok_remote.json()
        assert res_data["summary"]["extractor"] == "llm_assisted"
        assert res_data["segments"][0]["match_mode"] == "positional"
        assert res_data["segments"][0]["matched_shot_id"] == shots[0]["id"]
        assert res_data["segments"][0]["duration_check"]["status"] == "unlabeled"
        assert res_data["segments"][0]["verbatim_verified"] is True
        assert res_data["segments"][1]["verbatim_verified"] is False

        app.state.m4_llm_responder = None
        observed_trust_env: list[bool] = []

        def completed(_request):
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps({
                    "segments": [{"shot_code_hint": "ep01-s01", "prompt_text": "Unstructured prompt body."}],
                })}}],
            })

        def mock_client(url, timeout, **options):
            client = build_text_client(url, timeout, transport=httpx.MockTransport(completed), **options)
            observed_trust_env.append(client.trust_env)
            return client

        monkeypatch.setattr("shine.llm.openai_compatible.build_text_client", mock_client)
        local_ok = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/bulk-parse",
            headers=LOCAL_ACTION_HEADERS,
            data={
                "text": "Unstructured prompt body.",
                "use_llm": "true",
                "llm_profile_id": "llm-local-bulk",
            },
        )
        assert local_ok.status_code == 200
        assert observed_trust_env == [False]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param('{"segments": [', id="truncated"),
        pytest.param('{"segments": [invalid]}', id="invalid"),
    ],
)
def test_bulk_parse_returns_502_for_malformed_llm_json(tmp_path, monkeypatch, content):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app, raise_server_exceptions=False) as client:
        pid, _ = _prepare_three_shots_materials_ready(client)
        with app.state.session_factory.begin() as sdb:
            sdb.add(
                ProviderProfile(
                    id="llm-malformed-json",
                    name="Mock local LLM",
                    kind="ollama",
                    model="test-model",
                    base_url="http://127.0.0.1:11434",
                )
            )

        def malformed(_request):
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": content}}]},
            )

        monkeypatch.setattr(
            "shine.llm.openai_compatible.build_text_client",
            lambda *_args, **options: httpx.Client(transport=httpx.MockTransport(malformed), **options),
        )
        response = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/bulk-parse",
            headers=LOCAL_ACTION_HEADERS,
            data={
                "text": "Unstructured prompt body.",
                "use_llm": "true",
                "llm_profile_id": "llm-malformed-json",
            },
        )

        assert response.status_code == 502
        assert response.json()["detail"] == {
            "code": "M4_LLM_EXTRACT_FAILED",
            "message": "辅助切段模型返回了无法解析的 JSON，请重试或改用规则切段。",
        }


@pytest.mark.parametrize("outcome", ["timeout", "unavailable", "redirect", "invalid_segment"])
def test_bulk_parse_does_not_repost_failed_or_redirected_request(tmp_path, monkeypatch, outcome):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app, raise_server_exceptions=False) as client:
        pid, _ = _prepare_three_shots_materials_ready(client)
        with app.state.session_factory.begin() as db:
            db.add(ProviderProfile(
                id="local-transport-test", name="Test", kind="openai_compatible",
                model="test", base_url="http://localhost.localdomain:11434",
            ))

        calls = []

        def answer(request):
            calls.append(str(request.url))
            if outcome == "timeout":
                raise httpx.ReadTimeout("test timeout", request=request)
            if outcome == "unavailable":
                return httpx.Response(503, json={"error": "unavailable"})
            if outcome == "redirect":
                return httpx.Response(307, headers={"Location": "https://example.invalid/v1/chat/completions"})
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
                "segments": [{"shot_no": "not-an-integer", "prompt_text": "Test prompt"}],
            })}}]})

        def mock_client(url, timeout, **options):
            transport = build_text_client(url, timeout, transport=httpx.MockTransport(answer), **options)
            assert transport.trust_env is False
            return transport

        monkeypatch.setattr("shine.llm.openai_compatible.build_text_client", mock_client)
        result = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/bulk-parse",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": "Test prompt", "use_llm": "true", "llm_profile_id": "local-transport-test"},
        )
        assert result.status_code == 502, result.text
        assert result.json()["detail"]["code"] == "M4_LLM_EXTRACT_FAILED"
        assert calls == ["http://localhost.localdomain:11434/v1/chat/completions"]


def test_bulk_parse_keeps_health_responsive_during_provider_call(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    started, release = Event(), Event()

    def pending_provider(source_text):
        started.set()
        assert release.wait(timeout=8)
        return {"segments": [{"prompt_text": source_text}]}

    app.state.m4_llm_responder = pending_provider
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as callers:
        pid, _ = _prepare_three_shots_materials_ready(client)
        parse = callers.submit(
            client.post, f"/api/v1/manual4/projects/{pid}/prompts/bulk-parse",
            headers=LOCAL_ACTION_HEADERS, data={"text": "Test prompt", "use_llm": "true"},
        )
        try:
            assert started.wait(timeout=4)
            health = callers.submit(client.get, "/health").result(timeout=3)
            assert health.status_code == 200
            assert not parse.done()
        finally:
            release.set()
        assert parse.result(timeout=4).status_code == 200

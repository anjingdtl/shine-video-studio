import hashlib

from fastapi.testclient import TestClient

from shine.manual4.h3.spec_review import review_h3_prompt
from shine.manual4.prompts.service import classify_m4_prompt_completeness
from shine.manual4.storage.models import M4ManualPromptRevision
from tests.manual4.test_p4_production import (
    LOCAL_ACTION_HEADERS,
    _prepare_two_shots_materials_ready,
    _setup_m4_client,
)

_DIALOGUE = "<d> [zh] **原文**  punctuation.\nsummary: 台词仍留在同一段。 </d>"
_VISUAL = "On the left, <Subject 1> steps along the wall. The actor does not move again.  " + _DIALOGUE
_SOUND = "Rain patters along the alley."
_COMPLETE = (
    "## **Subject_Definitions:** <Subject 1> is shown in <Picture 2>.\n"
    "**DETAILED_DESCRIPTION**: Camera does not move. " + _VISUAL + "\n\n"
    "overall_soundscape: " + _SOUND
)


def test_native_split_line_and_user_language_survive_draft_and_freeze_verbatim(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        project_id, shots = _prepare_two_shots_materials_ready(client)
        shot_id = shots[0]["id"]
        prefix = f"/api/v1/manual4/projects/{project_id}/shots/{shot_id}/prompt"
        raw = (
            "  [Shot 1] The sign reads 「等你」. Do not change the user's own phrasing. "
            "Both (S1,S2) say together: <d>[Chinese] 我一定<scenetrans></d>\n"
            "[Shot 2] At 00:03.000, hard cut. The same voices (S1,S2) continue seamlessly across the cut: "
            "<d>[Chinese] <scenetrans>会回来。<cutoff></d>  \n"
        )
        expected = hashlib.sha256(raw.encode()).hexdigest()
        draft = client.put(prefix + "/draft", headers=LOCAL_ACTION_HEADERS, json={"prompt_text": raw})
        assert draft.status_code == 200, draft.text
        assert draft.json()["prompt"]["prompt_text"] == raw
        preview = client.put(prefix + "/draft", headers=LOCAL_ACTION_HEADERS, json={
            "operation": "preview", "prompt_text": raw,
        })
        assert preview.status_code == 200, preview.text
        frozen = client.post(prefix + "/freeze", headers=LOCAL_ACTION_HEADERS, json={})
        assert frozen.status_code == 200, frozen.text
        row = frozen.json()["prompt"]
        assert row["prompt_text"] == raw and row["prompt_sha256"] == expected
        with app.state.m4_session_factory() as db:
            actual = db.get(M4ManualPromptRevision, row["id"])
            assert actual.prompt_text == raw and actual.prompt_sha256 == expected
            assert actual.reference_manifest_sha256 == row["reference_manifest_sha256"]


def test_stage3_microfix_only_saves_an_explicit_revision(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        project_id, shots = _prepare_two_shots_materials_ready(client)
        shot_id = shots[0]["id"]
        prefix = f"/api/v1/manual4/projects/{project_id}/shots/{shot_id}/prompt"
        frozen_text = "  Original shot. " + _DIALOGUE + "\n"
        frozen = client.post(prefix + "/freeze", headers=LOCAL_ACTION_HEADERS, json={"prompt_text": frozen_text})
        assert frozen.status_code == 200, frozen.text
        frozen = frozen.json()["prompt"]
        assert frozen["prompt_text"] == frozen_text

        draft = client.put(prefix + "/draft", headers=LOCAL_ACTION_HEADERS, json={"prompt_text": _COMPLETE})
        assert draft.status_code == 200, draft.text
        draft = draft.json()["prompt"]
        assert draft["prompt_text"] == _COMPLETE

        response = client.put(prefix + "/draft", headers=LOCAL_ACTION_HEADERS, json={
            "operation": "preview", "prompt_text": _COMPLETE,
        })
        assert response.status_code == 200, response.text
        preview = response.json()["preview"]
        candidate = preview["prompt_text"]
        assert preview["tier"] == "A"
        assert "Camera position stays locked at a single point. " + _VISUAL in candidate
        assert "single continuous full-frame cinematic" not in candidate
        assert "subject_definitions:\n<Subject 1> is shown in <Picture 2>." in candidate
        assert "overall_soundscape:\n" + _SOUND in candidate
        assert candidate.endswith("non_diegetic_music:\nN/A")
        assert any(w["code"] == "H3_LABELS" for w in preview["warnings"])
        with app.state.m4_session_factory() as db:
            assert db.query(M4ManualPromptRevision).filter_by(shot_id=shot_id).count() == 2

        for _ in range(2):  # Repeated confirmation of the same snapshot is idempotent.
            saved = client.put(prefix + "/draft", headers=LOCAL_ACTION_HEADERS, json={
                "operation": "save_revision", "prompt_text": candidate,
            })
            assert saved.status_code == 200, saved.text
            assert saved.json()["prompt"]["revision"] == draft["revision"] + 1
            assert saved.json()["prompt"]["prompt_text"] == candidate

        with app.state.m4_session_factory() as db:
            assert db.get(M4ManualPromptRevision, draft["id"]).prompt_text == _COMPLETE
            assert db.get(M4ManualPromptRevision, frozen["id"]).status == "FROZEN"

        new_frozen = client.post(prefix + "/freeze", headers=LOCAL_ACTION_HEADERS, json={})
        assert new_frozen.status_code == 200, new_frozen.text
        assert new_frozen.json()["prompt"]["prompt_text"] == candidate
        assert new_frozen.json()["prompt"]["prompt_sha256"] == hashlib.sha256(candidate.encode()).hexdigest()
        with app.state.m4_session_factory() as db:
            old = db.get(M4ManualPromptRevision, frozen["id"])
            assert old.prompt_text == frozen_text and old.prompt_sha256 == frozen["prompt_sha256"]


def test_stage3_partial_and_outline_lock_written_content(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        project_id, shots = _prepare_two_shots_materials_ready(client)
        path = f"/api/v1/manual4/projects/{project_id}/shots/{shots[0]['id']}/prompt/draft"
        partial = "summary:\n**Use the user's camera plan.**\ndetailed_description:\n" + _VISUAL
        outline = "<Subject 1> turns to the left."
        assert classify_m4_prompt_completeness(partial) == "B"
        assert classify_m4_prompt_completeness(outline) == "C"
        candidates = {}
        previews = {}
        for text in (partial, outline):
            res = client.put(path, headers=LOCAL_ACTION_HEADERS, json={"prompt_text": text, "operation": "preview"})
            assert res.status_code == 200, res.text
            preview = res.json()["preview"]
            previews[preview["tier"]] = preview
            candidates[preview["tier"]] = preview["prompt_text"]
        assert "**Use the user's camera plan.**" in candidates["B"]
        assert _VISUAL in candidates["B"] and "time the foley to the visible actions" in candidates["B"]
        assert "single continuous full-frame cinematic" not in candidates["B"]
        assert outline in candidates["C"]
        assert (
            "detailed_description:\nA single continuous full-frame cinematic medium shot set in one unified scene, "
            "framing the action in a single natural environment. " + outline
        ) in candidates["C"]
        assert "subject_definitions:\n<Subject 1> is shown in <Picture 1>." in candidates["C"]
        assert "[reference generation] Single continuous full-frame shot" in candidates["C"]
        assert "within one unified full-frame scene." in candidates["C"]
        assert "fixed landmark" in candidates["C"] and "opening physical state" in candidates["C"]
        assert "time the foley to the visible actions" in candidates["C"]
        assert "non_diegetic_music:\nN/A" in candidates["C"]
        before_codes = {w["code"] for w in review_h3_prompt(outline, mode="Ref2VA", duration_s=5.0)}
        after_codes = {w["code"] for w in review_h3_prompt(candidates["C"], mode="Ref2VA", duration_s=5.0)}
        assert after_codes <= before_codes
        assert previews["C"]["warnings"] == []
        with app.state.m4_session_factory() as db:
            assert db.query(M4ManualPromptRevision).count() == 0

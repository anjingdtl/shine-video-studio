"""Dance remains an explicit MV timeline change, never an alternate producer."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from shine.comfy.graph_compiler import MotionLoraSpec, compile_mv_ref2va_workflow
from shine.comfyops.capability import catalog_capability
from shine.comfyops.deployment import MV_DANCE_CATALOGS, load_deployment_catalog
from shine.comfyops.loras import (
    MV_DANCE_PRESETS,
    h3_motion_lora_presets,
    resolve_mv_dance_loras,
)
from shine.comfyops.setup_summary import CAPABILITIES, preparation_capabilities
from shine.mv.api import MVSegmentInputBody, MVSettingsPatchBody
from shine.mv.dance import DANCE_PLAN_KEY, DanceChoices, accent_samples
from shine.mv.dance_arrangement import DanceAdoption, DanceChange, adopt_mv_dance, propose_mv_dance
from shine.mv.models import MVProject, MVRenderJob, MVSegment
from shine.mv.service import start_mv_production_run, update_mv_settings, upload_mv_reference_asset
from tests.mv_closeout_support import MVStudio, make_clip

pytestmark = pytest.mark.integration


def _propose(studio, keys=None, choices=None, **kwargs):
    with studio.factory() as db:
        proj = db.get(MVProject, studio.pid)
        from shine.mv.models import MVMusicMaster

        master = db.get(MVMusicMaster, proj.current_master_id)
        return propose_mv_dance(
            db, studio.settings, proj, master, keys=keys, choices=choices or DanceChoices(),
            use_llm=kwargs.get('use_llm', False), llm_profile_id=None,
        )[DANCE_PLAN_KEY]


def _apply(studio, plan, keys=None, preset='none'):
    with studio.factory.begin() as db:
        return adopt_mv_dance(db, studio.pid, DanceAdoption(
            expected_revision_no=plan['expected_revision_no'],
            expected_master_sha256=plan['expected_master_sha256'],
            source_analysis_id=plan['source_analysis_id'],
            changes=[
                DanceChange(segment_key=row['segment_key'], plan=row['plan'], preset=preset)
                for row in plan['rows'] if keys is None or row['segment_key'] in keys
            ],
        ))


def test_dance_resources_are_pin_scoped_and_publicly_enumerated_presets_unchanged(tmp_path):
    assert not set(MV_DANCE_CATALOGS).intersection(CAPABILITIES)
    assert set(preparation_capabilities(list(MV_DANCE_CATALOGS))) == set(MV_DANCE_CATALOGS)
    assert not set(MV_DANCE_PRESETS).intersection(h3_motion_lora_presets()['presets'])
    for cap, name in MV_DANCE_CATALOGS.items():
        catalog = load_deployment_catalog(name)
        assert catalog_capability(name, catalog) == cap
        item, = catalog['components']
        file, = item['files']
        assert len(file['sha256']) == 64 and len(item['origin_revision']) == 40
        assert file['size'] == catalog['total_bytes']
        assert item['component_id'] == cap.replace('_', '-')
    with pytest.raises(ValidationError):
        MVSettingsPatchBody(lora_selection={'motion_lora_preset': 'mv_dance_v1_combo'})
    assert MVSegmentInputBody(
        start_sample=0, end_sample=100, lora_selection={'motion_lora_preset': 'mv_dance_v1_combo'},
    ).lora_selection.motion_lora_preset == 'mv_dance_v1_combo'
    studio = MVStudio(tmp_path)
    with pytest.raises(ValueError) as exc:
        resolve_mv_dance_loras(studio.settings, 'mv_dance_v1_beat')
    assert exc.value.code == 'MV_DANCE_MODEL_MISSING'


def test_dance_adopt_is_partial_revision_safe_and_undo_keeps_new_operator_edits(tmp_path):
    studio = MVStudio(tmp_path)
    studio.arrange()
    old = studio.overview()
    first, second, third = old['timeline']['segments']
    old = studio.arrange(**{third['segment_key']: {'locked_by_user': True}})
    beta = _propose(studio, use_llm=True)
    assert [r['segment_key'] for r in beta['rows']] == [first['segment_key'], second['segment_key']]
    assert beta['skipped'] == [third['segment_key']]
    assert beta['rows'][1]['plan']['entry_support'] == beta['rows'][0]['plan']['exit_support']
    result = _apply(studio, beta, {second['segment_key']})
    assert result['changed_segment_keys'] == [second['segment_key']]
    after = studio.overview()
    for orig, now in zip(old['timeline']['segments'], after['timeline']['segments'], strict=True):
        for field in ('segment_key', 'start_sample', 'end_sample', 'seed', 'continuity_mode',
                      'audio_lock_mode', 'performance_mode', 'reference_bindings'):
            assert orig[field] == now[field]
    applied = after['timeline']['segments'][1]
    assert 'grounded side step-touches' in applied['prompt_text']
    assert applied['performance_plan'][DANCE_PLAN_KEY]['entry_support'] == 'neutral'
    assert 'Carry the existing right-side weight support' not in applied['prompt_text']
    assert after['timeline']['segments'][0]['prompt_text'] == first['prompt_text']
    with pytest.raises(HTTPException) as conflict:
        _apply(studio, beta, {second['segment_key']})
    assert conflict.value.detail['code'] == 'MV_TIMELINE_REVISION_CONFLICT'
    beta_new = _propose(studio)
    assert _apply(studio, beta_new, {second['segment_key']})['reused']
    manual = studio.arrange(**{second['segment_key']: {
        'prompt_text': 'Operator keeps this rewrite.', 'performance_plan': applied['performance_plan'],
    }})
    with studio.factory.begin() as db:
        undone = adopt_mv_dance(db, studio.pid, DanceAdoption(
            expected_master_sha256=manual['master']['sha256'], expected_revision_no=manual['timeline']['revision_no'],
            undo_revision_id=result['timeline_revision_id'],
        ))
    assert undone['preserved_segment_keys'] == [second['segment_key']]
    restored = studio.overview()['timeline']['segments'][1]
    assert restored['prompt_text'] == 'Operator keeps this rewrite.'
    assert not (restored['performance_plan'] or {}).get(DANCE_PLAN_KEY)


def test_accent_candidates_are_approximate_finite_bounded_hints():
    rows = [{'sample': n, 'strength': s} for n, s in [
        (0, 5.0), (100, 1.0), (131, 1.5), (150, 2), (180, float('nan')), (200, 10), (400, 5),
    ]]
    assert accent_samples(rows, 100, 200, 300) == [150]
    assert accent_samples(rows, 200, 201, 300) == [200]
    assert accent_samples([], 10, 50, 300) == []


def test_boundary_edit_removes_only_stale_dance_prompt_and_scoped_settings(tmp_path):
    studio = MVStudio(tmp_path)
    before = studio.arrange()
    first, second, _ = before['timeline']['segments']
    adopted = _apply(studio, _propose(studio), {first['segment_key'], second['segment_key']}, 'mv_dance_v1_combo')
    old = studio.overview()
    first_dance, second_dance, third = old['timeline']['segments']
    new_boundary = first['end_sample'] - old['master']['sample_rate'] // 2
    studio.save(old, **{
        first['segment_key']: {'end_sample': new_boundary, 'performance_plan': first_dance['performance_plan']},
        second['segment_key']: {
            'start_sample': new_boundary,
            'prompt_text': f"{second_dance['prompt_text']}\nKeep this custom director note.",
        },
    })
    new_first, new_second, new_third = studio.overview()['timeline']['segments']
    assert new_first['prompt_text'] == first['prompt_text']
    assert new_second['prompt_text'].endswith('Keep this custom director note.')
    for row in (new_first, new_second):
        assert DANCE_PLAN_KEY not in (row['performance_plan'] or {})
        assert row['lora_selection']['motion_lora_preset'] == 'none'
    for field in ('prompt_text', 'start_sample', 'end_sample', 'continuity_source_segment_key'):
        assert new_third[field] == third[field]
    with studio.factory() as db:
        old_first = db.scalar(select(MVSegment).where(
            MVSegment.timeline_revision_id == adopted['timeline_revision_id'],
            MVSegment.segment_key == first['segment_key'],
        ))
        assert old_first.prompt_text == first_dance['prompt_text']
        assert old_first.performance_plan_json[DANCE_PLAN_KEY]


def test_explicit_models_refuse_incompatible_recipies_and_never_fake_success(tmp_path, monkeypatch):
    studio = MVStudio(tmp_path)
    studio.arrange()
    _apply(studio, _propose(studio), preset='mv_dance_v1_combo')
    for provider, variant in [('comfyui', 'pika6'), ('tela', 'native20')]:
        with studio.factory.begin() as db, pytest.raises(HTTPException) as unsupported:
            start_mv_production_run(db, studio.settings, studio.pid, provider=provider, accelerator_id=variant)
        assert unsupported.value.detail['code'] == 'STRATEGY_BLOCKED'
    with studio.factory.begin() as db, pytest.raises(HTTPException) as missing:
        start_mv_production_run(db, studio.settings, studio.pid)
    assert missing.value.detail['code'] == 'MV_DANCE_MODEL_MISSING'
    monkeypatch.setattr('shine.comfyops.loras.resolve_mv_dance_loras', lambda *_: (
        MotionLoraSpec('mv-dance-groove', 'shine_mv_dance_groove.safetensors', 'a'*64, 0.85,
                       intent='mv_dance_v1_combo'),
        MotionLoraSpec('mv-dance-beat', 'shine_mv_dance_beat.safetensors', 'b'*64, 0.80, intent='mv_dance_v1_combo'),
    ))
    run = studio.start(idempotency_key='exact-dance-projection')
    with studio.factory() as db:
        jobs = list(db.scalars(select(MVRenderJob).where(
            MVRenderJob.run_id == run['run_id'],
        ).order_by(MVRenderJob.ordinal)))
        assert jobs[0].driving_audio_sha256 and jobs[1].continuity_source_job_id == jobs[0].id
        frozen = jobs[0].production_facts_json['frozen_loras']['motion_lora_resolution']
        assert [row['strength_model'] for row in frozen['motion_loras']] == [0.85, 0.80]
        assert [row['lora_id'] for row in frozen['motion_loras']] == ['mv-dance-groove', 'mv-dance-beat']
    graph = compile_mv_ref2va_workflow(
        image_count=1, video_count=0, audio_lock_mode='latent_mask',
        motion_loras=tuple(MotionLoraSpec(**row) for row in frozen['motion_loras']),
    )
    assert sum(node['class_type'] == 'LoraLoaderModelOnly' for node in graph.graph.values()) >= 2
    monkeypatch.setattr('shine.comfyops.loras.resolve_mv_dance_loras', lambda *_: pytest.fail('frozen replay'))
    assert studio.start(idempotency_key='exact-dance-projection')['reused']


def test_follow_video_is_frozen_silent_and_never_singer(tmp_path):
    studio = MVStudio(tmp_path)
    studio.arrange()
    with studio.factory.begin() as db:
        ref = upload_mv_reference_asset(
            db, studio.settings, studio.pid, filename="guide.mp4",
            raw_bytes=make_clip(tmp_path / "guide.mp4", frames=120, color='green').read_bytes(),
            content_type='video/mp4', role='motion', name='Guide',
        )
    original = studio.overview()
    chosen = original['timeline']['segments'][0]['segment_key']
    _apply(studio, _propose(studio, keys=[chosen], choices=DanceChoices(
        video_asset_id=ref['id'], video_start_ms=1000, video_length_ms=1800,
    )))
    run = studio.start(keys=[chosen])
    with studio.factory() as db:
        job = db.get(MVRenderJob, run['job_ids'][0])
        image, vid = job.reference_manifest_json
        assert image['role'] == 'subject' and vid['role'] == 'dance_motion'
        assert vid['motion_reference']['source_sha256'] == ref['sha256']
        assert vid['motion_reference']['start_frame'] == 24 and vid['motion_reference']['frames'] == 43
        assert vid['motion_reference']['audio_stripped']
        assert '<Video 1> is a silent choreography guide' in job.prompt_text
        assert job.compiler_version == "shine-h3-mv-compiler/1.5.0"
        assert '<Picture 1> is Singer' in job.prompt_text and job.driving_audio_sha256
        assert job.production_facts_json['source_master_sha256'] == original['master']['sha256']


def test_adopt_same_variant_is_optional_and_preserves_same_master(tmp_path):
    studio = MVStudio(tmp_path)
    studio.arrange()
    with studio.factory.begin() as db:
        update_mv_settings(db, studio.pid, lora_selection={'motion_lora_preset': 'motion_repair'})
    proposal = _propose(studio)
    result = _apply(studio, proposal, preset='inherit')
    assert len(result['changed_segment_keys']) == len(proposal['rows'])
    ov = studio.overview()
    assert ov['settings']['lora_selection'] == {'motion_lora_preset': 'motion_repair'}
    assert all(r['lora_selection'] is None for r in ov['timeline']['segments'])

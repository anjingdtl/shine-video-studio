from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from shine.comfy.graph_compiler import (
    LMS_DEFAULT_STRENGTH,
    LMS_REQUIRED_NODES,
    LMS_SECOND_PASS_RECIPE,
    SecondPassSpec,
)
from shine.comfyops import deployment, setup_reconcile, setup_summary
from shine.comfyops.capability import CAPABILITY_H3_LMS, LMS_CATALOG, catalog_capability
from shine.comfyops.mode_capabilities import probe_optional_capabilities
from shine.comfyops.models import ModelPackage
from shine.strategy import DEFAULT_STRATEGY, GenerationStrategy, SecondPassConfig, strategy_blockers, strategy_options
from tests.conftest import make_studio


def test_historical_second_pass_strategies_keep_their_digests():
    old = GenerationStrategy.model_validate({"second_pass": {"enabled": True, "latent_scale": 1.5}})
    assert old.strategy_sha256() == "8cc847c6b9caaecb1f01c5375237c615529903f5c919e7bf79f29f9b15cf85f4"
    assert DEFAULT_STRATEGY.strategy_sha256() == "a21c856921e3a8676c1ba2ac0f5f8a4f3c4e0b28e294e277175204e2fd3c3493"
    assert SecondPassSpec().recipe_hash() == "d864fc5bc840bd547104b959557818d5a92c692c474b825252a4623707454d35"
    assert "lms_strength" not in old.model_dump()["second_pass"]


@pytest.mark.parametrize("fields", [{"recipe_id": "missing"}, {"latent_scale": 1.5}, {"lms_strength": 0},
                                    {"lms_strength": 1.1}, {"lms_strength": float("nan")}])
def test_enabled_recipe_rejects_invalid_inputs(fields):
    with pytest.raises(ValidationError):
        SecondPassConfig.model_validate({"enabled": True, "recipe_id": LMS_SECOND_PASS_RECIPE, **fields})


def test_lms_identity_uses_the_locked_closure_and_effective_strength():
    catalog = deployment.load_deployment_catalog(LMS_CATALOG)
    assert catalog_capability(LMS_CATALOG, catalog) == CAPABILITY_H3_LMS
    assert not ({row["component_id"] for row in catalog["components"]}
                & {row["component_id"] for row in deployment.load_default_catalog()["components"]})
    first = GenerationStrategy(second_pass=SecondPassConfig(enabled=True, recipe_id=LMS_SECOND_PASS_RECIPE))
    second = GenerationStrategy(second_pass=SecondPassConfig(enabled=True, recipe_id=LMS_SECOND_PASS_RECIPE,
                                                             lms_strength=1.0, denoise=0.9))
    assert first.second_pass_spec().canonical_dict()["lms_strength"] == LMS_DEFAULT_STRENGTH
    assert second.second_pass_spec().canonical_dict()["lms_strength"] == 1.0
    assert first.strategy_sha256() != second.strategy_sha256()
    assert set(first.second_pass_spec().canonical_dict()["weights"]) == {"h3_lms_accelerator", "h3_lms_sharpness"}
    assert second.second_pass.denoise == 0.25
    # A stored LMS contract always carries the strength it was frozen with; the default
    # only fills a missing one, so nothing frozen moves when the default changes.
    assert first.model_dump()["second_pass"]["lms_strength"] == LMS_DEFAULT_STRENGTH


def test_the_default_strength_is_one_value_everywhere():
    assert LMS_DEFAULT_STRENGTH == 0.8
    recipe = strategy_options(None)["second_pass"]["recipe_options"][LMS_SECOND_PASS_RECIPE]
    assert recipe["lms_strength"]["default"] == LMS_DEFAULT_STRENGTH
    spec = SecondPassSpec(recipe_id=LMS_SECOND_PASS_RECIPE).canonical_dict()
    assert spec["lms_strength"] == LMS_DEFAULT_STRENGTH
    # The UI reads the default from the option matrix; its pre-load fallback must not drift.
    frontend = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "shared"
                / "SecondPassSelector.tsx").read_text(encoding="utf-8")
    assert f"LMS_FALLBACK_STRENGTH = {LMS_DEFAULT_STRENGTH}" in frontend


def test_lms_weight_is_registered_under_its_verified_upstream_terms():
    catalog = deployment.load_deployment_catalog(LMS_CATALOG)
    lms = next(row for row in catalog["components"] if row["role"] == "h3_lms_sharpness")
    # The author grants this LoRA no separate licence: LICENSES.md keeps every other LoRA
    # under its applicable upstream terms (the declared MiniMax H3 base model licence), and
    # the repository calls its LoRAs research models.  The pins are unchanged by this.
    assert lms["license_id"] == "mixed-asset-licenses+minimax-h3-community-license-agreement"
    assert lms["usage"] == "research"
    assert lms["license_url"] == (f"https://huggingface.co/{lms['origin_repo']}/blob/"
                                  f"{lms['origin_revision']}/LICENSES.md")
    assert lms["files"][0]["sha256"] == "16f3195bc6bffa431c0598dc2031e520ba058b4fcbc9f104db9e3fdfdeacf60c"


def test_disabled_recipe_never_reads_lms_setup_facts(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("The disabled LMS recipe read setup resources")

    monkeypatch.setattr(setup_summary, "capability_report", unexpected)
    strategy = GenerationStrategy(accelerator_id="native20",
                                  second_pass=SecondPassConfig(recipe_id=LMS_SECOND_PASS_RECIPE))
    assert not strategy_blockers(strategy, object())
    assert strategy.second_pass_spec() is None


def test_lms_uses_its_own_verified_resources_on_the_selected_instance(tmp_path, monkeypatch):
    app, factory, settings = make_studio(tmp_path)
    root = tmp_path / "ComfyUI"
    (root / "comfy").mkdir(parents=True)
    (root / "main.py").touch()
    catalog = deployment.load_deployment_catalog(LMS_CATALOG)
    real_load = deployment.load_deployment_catalog
    served = []
    for component in catalog["components"]:
        item = component["files"][0]
        path = root / "models" / item["relative_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = component["component_id"].encode()
        item.update(size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
        path.write_bytes(payload)
        served.append(path)

    def load(name):
        return catalog if name == LMS_CATALOG else real_load(name)

    monkeypatch.setattr(deployment, "load_deployment_catalog", load)
    installation = {"root": str(root), "instance_id": "instance", "adopted": True}
    monkeypatch.setattr(setup_summary, "resolve_installation", lambda *args, **kwargs: {"selected": installation})
    monkeypatch.setattr(setup_summary, "_runtime_instance_id", lambda *args: "instance")
    optional = probe_optional_capabilities(dict.fromkeys(LMS_REQUIRED_NODES, {}))
    monkeypatch.setattr(setup_summary, "sealed_optional_capabilities", lambda *args: optional)
    strategy = GenerationStrategy(accelerator_id="native20", second_pass={"enabled": True,
                                                                        "recipe_id": LMS_SECOND_PASS_RECIPE})
    try:
        with factory() as db:
            assert strategy_blockers(strategy, db, settings)[0]["code"] == "LMS_BACKEND_UNAVAILABLE"
            receipt = setup_reconcile.reconcile_installation(db, settings, path=str(root), capability=CAPABILITY_H3_LMS)
            assert receipt["complete"] and receipt["downloaded_bytes"] == 0
            # The preparation is what registers the licence in an environment: each package
            # row carries the catalog's terms, read from the same file the test pinned above.
            registered = {row.id: (row.payload["license_id"], row.payload["license_url"])
                          for row in db.scalars(select(ModelPackage))}
            assert registered == {row["component_id"]: (row["license_id"], row["license_url"])
                                  for row in catalog["components"]}
            options = strategy_options(db, settings)["second_pass"]
            assert not options["supported"]  # standard 3D refine is missing
            assert options["recipe_options"][LMS_SECOND_PASS_RECIPE]["supported"]
            assert not strategy_blockers(strategy, db, settings)
            assert not strategy_blockers(strategy, db)
            served[0].write_bytes(b"!" * served[0].stat().st_size)
            assert strategy_blockers(strategy, db, settings)[0]["code"] == "LMS_BACKEND_UNAVAILABLE"
            other_variant = strategy.model_copy(update={"model_variant_id": "ref2va-lowend-candidate"})
            codes = {row["code"] for row in strategy_blockers(other_variant, db, settings)}
            assert "VARIANT_RECIPE_UNVERIFIED" in codes
    finally:
        app.state.engine.dispose()


def test_optional_weight_placement_preserves_a_file_that_arrives_during_copy(tmp_path, monkeypatch):
    app, factory, settings = make_studio(tmp_path)
    models = tmp_path / "models"
    target = models / "loras" / "lms.safetensors"
    payload = b"verified LMS weight"
    sha = hashlib.sha256(payload).hexdigest()
    source = settings.comfyops_dir / "isolated-packages" / ".cache" / sha
    source.parent.mkdir(parents=True)
    source.write_bytes(payload)
    catalog = {"components": [{"kind": "model", "files": [
        {"relative_path": "loras/lms.safetensors", "sha256": sha, "size": len(payload)},
    ]}]}
    copyfile = setup_reconcile.shutil.copyfile

    def copy_and_publish(src, dst):
        copyfile(src, dst)
        target.write_bytes(b"file placed by another process")

    monkeypatch.setattr(setup_reconcile.shutil, "copyfile", copy_and_publish)
    try:
        with factory() as db:
            assert setup_reconcile._place_pinned_served_models(
                db, settings, catalog, models, actor="test", capability=CAPABILITY_H3_LMS,
            ) == []
        assert target.read_bytes() == b"file placed by another process"
        assert not list(target.parent.glob("*.shine-partial"))
    finally:
        app.state.engine.dispose()

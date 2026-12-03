import hashlib
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from shine.comfyops.review_runtime import (
    CP313_WHEEL_OVERRIDES,
    WHEEL_NAMES,
    prepare_review_runtime,
    review_wheel_specs,
)


def _catalog(tmp_path, *, unsafe=False):
    root = tmp_path / "isolated-packages" / "comfy-runtime-wheels"
    root.mkdir(parents=True)
    files = []
    for index, name in enumerate(WHEEL_NAMES):
        wheel = root / f"{name}-1-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("../escape.py" if unsafe and index == 0 else f"{name}/module.py", name)
        payload = wheel.read_bytes()
        files.append({"relative_path": wheel.name, "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})
    return {"components": [{"component_id": "comfy-runtime-wheels", "files": files}]}


def test_overlay_is_extracted_from_verified_wheels_and_never_overwrites(tmp_path):
    catalog = _catalog(tmp_path)
    settings = SimpleNamespace(comfyops_dir=tmp_path)
    assert prepare_review_runtime(settings, catalog) == "PREPARED_FROM_VERIFIED_WHEELS"
    target = tmp_path / "setup" / "review-runtime"
    assert (target / "interegular" / "module.py").read_text() == "interegular"
    (target / "user-file").write_text("keep")
    assert prepare_review_runtime(settings, catalog) == "EXISTING_UNCHANGED"
    assert (target / "user-file").read_text() == "keep"


def test_hash_mismatch_and_path_traversal_leave_no_overlay(tmp_path):
    settings = SimpleNamespace(comfyops_dir=tmp_path)
    catalog = _catalog(tmp_path, unsafe=True)
    with pytest.raises(HTTPException, match="REVIEW_WHEEL_CONTENT_INVALID"):
        prepare_review_runtime(settings, catalog)
    assert not (tmp_path / "escape.py").exists()
    assert not (tmp_path / "setup" / "review-runtime").exists()
    catalog["components"][0]["files"][0]["sha256"] = "0" * 64
    with pytest.raises(HTTPException, match="REVIEW_WHEEL_HASH_MISMATCH"):
        prepare_review_runtime(settings, catalog)


def test_cp313_abi_selects_pinned_cp313_native_wheels(tmp_path, monkeypatch):
    catalog = _catalog(tmp_path)
    cp313 = review_wheel_specs(catalog, python_abi="cp313")
    assert cp313 is not None
    by_name = {entry["relative_path"].split("-")[0]: entry for entry in cp313}
    assert by_name["nagisa"]["relative_path"] == CP313_WHEEL_OVERRIDES["nagisa"]["relative_path"]
    assert by_name["nagisa"]["sha256"] == CP313_WHEEL_OVERRIDES["nagisa"]["sha256"]
    assert by_name["dynet38"]["relative_path"] == CP313_WHEEL_OVERRIDES["dynet38"]["relative_path"]
    assert by_name["dynet38"]["sha256"] == CP313_WHEEL_OVERRIDES["dynet38"]["sha256"]

    # Default / cp312 keeps the catalog entries unchanged.
    cp312 = review_wheel_specs(catalog, python_abi="cp312")
    assert cp312 is not None
    assert all(entry["relative_path"].endswith("-py3-none-any.whl") for entry in cp312)

    # prepare_review_runtime extracts cp313 wheels when the target interpreter is cp313.
    root = tmp_path / "isolated-packages" / "comfy-runtime-wheels"
    cp313_overrides = {}
    for name in ("nagisa", "dynet38"):
        wheel = root / f"{name}-0.0.1-cp313-cp313-win_amd64.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr(f"{name}/cp313_marker.py", "cp313")
        payload = wheel.read_bytes()
        cp313_overrides[name] = {
            "relative_path": wheel.name,
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    monkeypatch.setattr("shine.comfyops.review_runtime.CP313_WHEEL_OVERRIDES", cp313_overrides)
    monkeypatch.setattr("shine.comfyops.review_runtime.python_abi_tag", lambda _exe: "cp313")
    settings = SimpleNamespace(comfyops_dir=tmp_path)
    assert prepare_review_runtime(settings, catalog, python_executable="fake-cp313") == "PREPARED_FROM_VERIFIED_WHEELS"
    assert (tmp_path / "setup" / "review-runtime" / "nagisa" / "cp313_marker.py").read_text() == "cp313"
    assert (tmp_path / "setup" / "review-runtime" / "dynet38" / "cp313_marker.py").read_text() == "cp313"


def test_definite_review_import_failure_does_not_wait_for_the_probe_timeout(monkeypatch):
    from shine.comfyops import service_validation

    calls = []

    def failure(*args, **kwargs):
        calls.append(1)
        raise HTTPException(409, "REVIEW_EXECUTOR_IMPORT_FAILED:ImportError")

    monkeypatch.setattr(service_validation, "_json_get", failure)
    with pytest.raises(HTTPException, match="REVIEW_EXECUTOR_IMPORT_FAILED"):
        service_validation._wait_json("http://127.0.0.1", timeout_s=300, predicate=lambda _: True)
    assert len(calls) == 1


def test_wait_json_honors_extended_request_timeout_for_slow_ready_imports(monkeypatch):
    from shine.comfyops import service_validation

    seen_timeouts = []

    def ok(_url, *, timeout=10.0, headers=None):
        seen_timeouts.append(timeout)
        return {"status": "ok"}

    monkeypatch.setattr(service_validation, "_json_get", ok)
    body = service_validation._wait_json(
        "http://127.0.0.1/ready", timeout_s=300, request_timeout=240.0, predicate=lambda b: b.get("status") == "ok"
    )
    assert body == {"status": "ok"}
    assert len(seen_timeouts) == 1 and seen_timeouts[0] == 240.0

"""One decision for "which file did this history record produce".

A node that previews its own input (``LoadVideo`` declares
``has_intermediate_output``) writes a ``type == "input"`` entry into the same
``images`` family that ``SaveVideo`` uses, and it executes *before* the save
node.  An unfiltered scan therefore hands back the **source** media.

Real incident (2026-12-07, four-stage relay): the RelayVSR X2 upscale really
ran and wrote a 2688x1536 artifact, but the collector downloaded the 1344x768
H3 source and failed its own contract with
``RELAYVSR_OUTPUT_SIZE_MISMATCH:1344x768:expected:2688x1536``.  The seven-stage
path survived only because it carried a private copy of the same scan that
already filtered on ``type``; both now read ``comfy.provider.find_output``.
"""
from __future__ import annotations

from shine.comfy.provider import _history_outcome, find_output
from shine.comfyops.relay_stage import _output_file
from shine.foundation.h3 import extract_video_output

#: What ComfyUI really records for the audited RelayVSR X2 graph: ``LoadVideo``
#: (node 12) previews its input first, ``SaveVideo`` (node 51) saves last.
RELAY_RECORD = {
    "outputs": {
        "12": {
            "images": [{"filename": "shine-m4-relay-8cb5508e47bf.mp4",
                        "subfolder": "", "type": "input"}],
            "animated": [True],
        },
        "51": {
            "images": [{"filename": "relayvsr-x2_00001_.mp4",
                        "subfolder": "shine", "type": "output"}],
            "animated": [True],
        },
    },
}


def test_find_output_skips_the_input_preview_and_returns_the_saved_file():
    found = find_output(RELAY_RECORD, ("videos", "gifs", "images"))
    assert found is not None
    assert found["filename"] == "relayvsr-x2_00001_.mp4"
    assert found["type"] == "output"


def test_extract_video_output_never_hands_back_the_source_media():
    assert extract_video_output(RELAY_RECORD) == ("relayvsr-x2_00001_.mp4", "shine", "output")


def test_seven_stage_reader_agrees_with_the_four_stage_reader():
    """Both relay paths must name the same file - one decision, two call sites."""
    assert _output_file(RELAY_RECORD) == find_output(RELAY_RECORD, ("gifs", "videos", "images"))


def test_a_later_item_in_the_same_node_wins_over_a_leading_preview():
    record = {
        "outputs": {
            "51": {"images": [
                {"filename": "preview.mp4", "subfolder": "", "type": "temp"},
                {"filename": "saved.mp4", "subfolder": "shine", "type": "output"},
            ]},
        },
    }
    found = find_output(record, ("videos", "gifs", "images"))
    assert found is not None and found["filename"] == "saved.mp4"


def test_a_record_without_any_real_output_is_not_reported_as_produced():
    preview_only = {
        "outputs": {
            "12": {"images": [{"filename": "source.mp4", "subfolder": "", "type": "input"}]},
        },
    }
    assert find_output(preview_only, ("videos", "gifs", "images")) is None
    assert _history_outcome(preview_only) == ("completed_without_output", None)


def test_an_entry_without_an_explicit_type_still_counts_as_output():
    """Older records omit ``type``; they must keep resolving as real outputs."""
    legacy = {"outputs": {"51": {"gifs": [{"filename": "legacy.mp4", "subfolder": "shine"}]}}}
    found = find_output(legacy, ("videos", "gifs", "images"))
    assert found is not None and found["filename"] == "legacy.mp4"


def test_a_plain_save_video_record_is_unchanged():
    """The H3 path loads images (no intermediate output), so it never saw the bug."""
    h3_record = {
        "outputs": {
            "51": {"images": [{"filename": "ref2va_00001_.mp4",
                               "subfolder": "shine", "type": "output"}]},
        },
    }
    assert extract_video_output(h3_record) == ("ref2va_00001_.mp4", "shine", "output")
    assert _history_outcome(h3_record)[0] == "completed"

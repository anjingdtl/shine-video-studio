# Phase 2 Acceptance Report — Chunked Parallel `scene_board` & Anti-Fragmentation Architecture (`chunked-shotboard-v1`)

- **Date**: 2026-11-30
- **Branch / Base**: `main` (in-place working tree edits over `710804b`, not committed/pushed)
- **Plan Reference**: `docs/plan_20261129_literary_v51_chunked_shotboard_v1.md` §4 (Phase 2)
- **Rules Compliance**: `AGENTS.md` §1 Three Principles (Single Truth / Single Verdict / Single Executor), character master reference supremacy preserved, `non_diegetic_music = N/A` preserved, `H3PromptCompiler 2.10.0` (`shine-h3-compiler/2.10.0`) & rulebook `shine-h3-rules/1.1.0` unchanged, **zero** new DB tables or migrations (`alembic heads`: `f180f0010010`).

---

## 1. Architecture Summary

1. **Deterministic Mechanical Takeover (`scene_director.py`)**:
   - `dialogue` verbatim lines & `spoken_seconds()` timestamps, `prompt_style` / `prompt_story_facts` translation cache (`film.py::_resolve_scene_board_translations()`), `music="none"`, and default `location` inheritance are populated deterministically in Python (`apply_mechanical_fields`, `populate_shot_dialogue`, `skeleton_to_board_stub`).
   - Eliminates `DIALOGUE_DROPPED` / mechanical schema drift before any Stage B LLM call.
2. **Stage A Light Skeleton + Instant L0 Gate (`continuity_engine.py`, `scene_director.py`, `film.py`)**:
   - `SceneSkeleton` emits structure, camera setups/angles, framed characters, and actors without Stage B prose.
   - `continuity_engine.review_scene_board(..., stage="skeleton")` validates coverage & camera-angle geometry immediately, including the fixed `_judge_reverse_angle_coverage()` empty `explicit_angles` loophole (`angles: ["unset"]` triggers `MISSING_REVERSE_ANGLE_COVERAGE`).
   - Single-speaker shots with `camera_setup != "insert_detail"` deterministically snap mismatched silent-watcher `focus_subject` to the sole speaker inside `skeleton_to_board_stub()`.
3. **Read-Only `Narrative Spine` + 1-Shot `Halo Context` & Disjoint Stage B Parallelism**:
   - `B-1` (DP & Blocking), `B-2` (Performance & Timeline), and `B-3` (Foley & Ambience) execute concurrently on disjoint JSON ownership with strict field checks (`merge_chunked_shotboard`).
4. **Stage C Deterministic Merge, Local Single-Shot Repair, Ripple Repair & Rollback Flag**:
   - Stage C merges patches directly into the authoritative `SceneShotBoard`, triggers targeted single-shot repair and neighbor ripple repair when boundary continuity fails, and supports `SHINE_CHUNKED_SHOTBOARD=off|shadow|on` rollback via `literary/flags.py`.

---

## 2. Offline Verification (Post-Final-Edit)

| Check | Command | Result | Evidence |
|---|---|---|---|
| Full 8-Shard Backend Suite | `.\run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8` | **8/8 shards clean**, 336 test files, `shards_with_failure_markers=0`, wall **759.9s** | [backend_shards_final.log](../evidence/20261129-chunked-shotboard-v1/backend_shards_final.log) |
| Chunked ShotBoard Targeted Tests | `pytest backend/tests/test_chunked_shotboard_contracts_and_l0.py backend/tests/test_chunked_shotboard_pipeline_and_ripple.py -q` | **10/10 passed** (5 unit + 5 integration) | Covered inside shard suite & post-edit run |
| Python Lint | `ruff check` on all modified/added Python files | **All checks passed!** | — |
| Copilot Contract Check | `backend\.venv\Scripts\python.exe -m shine.copilot.build --check` | **Exit 0** | — |
| Alembic Schema Head | `backend\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini heads` | **`f180f0010010 (head)`** (zero new migrations) | — |
| Frontend Build & Typecheck | `npx tsc --noEmit && npm run build` | **Clean** (`✓ built in 1.54s`) | — |

---

## 3. Live DeepSeek Benchmark — Before (`off`) vs After (`on`)

Apples-to-apples comparison on identical Episode 1 inputs (*《聂小倩》* Scenes 1–3) with DeepSeek (`deepseek-v4-flash`, isolated stack `127.0.0.1:18842`) using identical cloned frozen `StyleVersion`, `ProjectRuleLock`, `StoryOutline`, `SeriesArchitecture`, and `DramaSceneScript` artifacts. See [before_after_comparison.json](../evidence/20261129-chunked-shotboard-v1/before_after_comparison.json).

| Metric | Before (`chunked_shotboard=off`) | After (`chunked_shotboard=on`) |
|---|---:|---:|
| Ep 1 Scenes Completed | `3/3` | `3/3` (`15` landed shots, `ep_retries=0`) |
| First-Attempt Scene Pass Rate | **`0/3` (0.0%)** | Stage A: **`3/3` (100%)** · Stage B: **0 retries (100% first pass across 6 parallel chunks)** |
| Mean Per-Call LLM JSON First-Pass Rate | `0.0` (0/3 scenes clean on first try) | **`0.7111` (71.11%)** across succeeded runs (`0.6667` / `0.6667` / `0.8000`) |
| `DIALOGUE_DROPPED` Errors | `1` (Scene 01 attempt 1) | **`0`** (deterministic mechanical takeover) |
| Scene 02 Monolith Failures | **5 consecutive refusals** (`LLM_FORMAT`, `CAMERA_PROSE_MISMATCH`, `CROSS_SHOT_PROP_STATE_CONFLICT`, `LLM_FORMAT`, `SPEAKER_NOT_PRIMARY_FOCUS`) -> succeeded on **attempt 6** (`586.99s`) | Stage A 1st pass (`12.3s`), Stage B 3 parallel chunks 0 retries (`34.8s`), Stage C local=2, ripple=2 -> succeeded run **`138.17s`** |
| Outer `scene_board` Runs (incl. auto-replays) | `10` total attempts (`7` rejected/superseded) | `7` outer task runs (`4` superseded by `SCHEMA_OR_POLICY_REJECTED` / `PROSE_CHARACTER_NOT_IN_CAST`, auto-retried cleanly with `ep_retries=0`) |
| Sum of Succeeded `scene_board` Execution Time | `~849.17s` total wall span (incl. retries) | **`290.673s`** across the 3 succeeded runs (outer total incl. superseded runs `~785.11s`; full end-to-end director storyboard pipeline `880.906s`) |
| `H3PromptCompiler 2.10.0` Verification | — | **`15/15` shots compiled**, `non_diegetic_music == "N/A"` on 15/15 |

---

## 4. Fast GPU Render Verification (Strictly 8 Shots · 0.5x · PDD-8)

Executed on local RTX 5080 (ComfyUI `127.0.0.1:8188` managed by isolated worker) using Qwen-Image 2.1 generated & user-promoted master sheets (`8/8` locked) and **`CreateProductionSeries`** (`b4beeaa4-afb5-4726-8d1c-6bbb30d9de1d` + `aa11acbb-3de1-47d7-aa98-b26d14d1cd7d`).

- **Exact Render Strategy (`render_audit_summary.json`)**:
  - **Resolution**: **`672×384`** (`0.5x` of `1344×768` landscape, `24 fps`)
  - **Model Variant**: `h3-ref2va-int8-convrot` (`Ref2VA`, `shine-h3-rules/1.1.0`, `shine-h3-compiler/2.10.0`)
  - **Accelerator**: `pdd8` (PDD 8-step)
  - **Second Pass**: `enabled: false`
  - **Upscale (2X / RelayVSR)**: `enabled: false`
  - **Style LoRAs**: `[]`
- **Technical Decode & Metadata Audit** ([render_audit_summary.json](../evidence/20261129-chunked-shotboard-v1/render_audit_summary.json)):
  - **8/8 clips `PASSED`**, `8/8` confirmed `672×384`, `has_video=True`, `has_audio=True`, `ffmpeg -v error -f null -` exit 0 with zero decode errors, `active_leases_remaining=0`.
  - Note: Initial unified 8-shot batch `b4beeaa4` completed Shots `0–3` (`PASSED`) and paused cleanly (`NEEDS_REVIEW`, `PRODUCTION_SERIES_SOURCE_NOT_PASSED`) at Shot 4 (`135cbb05`) because `135cbb05` carried `continuity_mode="last_frame"` pointing to skipped Shot `eb5a08d6`; `135cbb05` was patched to `continuity_mode="cut"` via `PATCH /director/storyboard/shots/...` and the remaining 4 shots completed `4/4 PASSED` in `aa11acbb` (plus delivery assembly `DELIVERED`).

### Visual Checkpoint Inspection (Independent Subagent Read-Only Review)

Evidence: [contact_sheet_8shots.jpg](../evidence/20261129-chunked-shotboard-v1/contact_sheet_8shots.jpg)

| Checkpoint | Shot(s) | Verdict | Observed Findings | Frame Evidence |
|---|---|---|---|---|
| **CP1: Opening Hook (No Garbled Text / Spoiler)** | `01_opening_hook` (`f9991f1d`) | **PASS** | Clean dusk courtyard with flying crows, blue-grey robed Ning Caichen entering with cloth bundle; zero garbled text, watermarks, or overlays. Minor note: Yan Chixia visible in far-right doorway in later frames. | [cp1_opening.jpg](../evidence/20261129-chunked-shotboard-v1/cp1_opening.jpg) |
| **CP2: 2-Person Reverse-Angle Switch** | `02_dlg_left` (`bff55646`) -> `03_dlg_reverse` (`2d8e7f2f`) | **PASS** | Clear `left` -> `reverse` OTS cut keeping 180-degree screen direction (`Ning` screen-left facing right; `Yan` screen-right facing left). Minor fast-render quirks: ground mist appears and Yan's hand prop morphs from thin pick to gourd across shots. | [cp2_reverse_angle.jpg](../evidence/20261129-chunked-shotboard-v1/cp2_reverse_angle.jpg) |
| **CP3: Window Spatial Isolation** | `04_window_isolation` (`2c5f8f94`) | **FAIL (Render Spatial Bleed-Through)** | Although the compiled prompt specifies room interior behind sill vs courtyard conspiracy (`non_diegetic_music=N/A`), the wide `672×384` `pdd8` render placed Ning Caichen **outside** sitting on/standing beside the exterior window wall in the courtyard within the same space as Granny & Xiaoqian. | [cp3_window_isolation.jpg](../evidence/20261129-chunked-shotboard-v1/cp3_window_isolation.jpg) |
| **CP4: Gold Ingot Prop Anchor Consistency** | `05_ingot_on_quilt` (`135cbb05`), `06_ingot_thrown` (`09f961b5`), `07_xiaoqian_pickup` (`11c79910`) | **PARTIAL PASS** | Consistent boat-shaped gold ingot across quilt placement -> throw trajectory -> stone step/weeds pickup. Minor artifacts: ingot still visible on quilt at start of `06` while Ning winds up; `07` starts with a brief indoor close-up before exiting. | [cp4_gold_ingot.jpg](../evidence/20261129-chunked-shotboard-v1/cp4_gold_ingot.jpg) |
| **CP5: Bone-Hand Reveal & Reaction** | `07_xiaoqian_pickup` + `08_bone_reveal` (`ac3ca55b`) | **PARTIAL PASS** | Clear ingot pickup and shocked/distressed facial reaction from Xiaoqian with pale grey-white skeletal hand shading attempted; at `0.5x` PDD-8 without second pass/upscale, the knuckle exposure reads as dark grey skin shading with slight finger blur in close-up. | [cp5_bone_hand_reveal.jpg](../evidence/20261129-chunked-shotboard-v1/cp5_bone_hand_reveal.jpg) |

---

## 5. Closeout & Hygiene

- Managed processes & GPU leases released cleanly via `POST /api/v1/setup/managed-processes/release` (`0` active leases).
- Isolated test stack stopped cleanly via `scripts/stop_shine.ps1` and test scratch cleaned under `F:\ShineTest`.
- Repo `.env` untouched (`SHA-256: 931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`); daily data directory `D:\Shine\data` never written or touched.

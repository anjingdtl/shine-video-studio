"""Media contract of the shared Relay stage. The accepted reel is the source of pixels."""

from __future__ import annotations

import hashlib
import json
import subprocess
from fractions import Fraction

from sqlalchemy import select

from shine.comfyops import relayvsr
from shine.comfyops.relayvsr import mux_source_audio, source_digest
from shine.foundation.delivery_format import get_delivery_format_spec
from shine.media.artifacts import safe_asset_path
from shine.models import RelayUpscaleItem as Item
from shine.mv.delivery import MVAssemblySegmentInput, concat_mv_video_segments, mux_mv_with_master


class PostError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def require(ok, code="POST_FRAME_CONTRACT_MISMATCH", message="画面帧数、画幅或时序与原版不一致。"):
    if not ok:
        raise PostError(code, message)


def identity(obj) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def recipe_digest(fps, *, backend: str = "comfyui", tela_readiness: dict | None = None):
    if backend == "tela":
        from shine.tela.binding import tela_post_recipe_identity

        return identity(tela_post_recipe_identity(tela_readiness or {}, fps=fps))
    return identity([relayvsr.relayvsr_graph_identity(fps=fps), relayvsr.relayvsr_weight_pins()])


def items_for(db, oid):
    return list(db.scalars(select(Item).where(Item.order_id == oid).order_by(Item.ordinal)))


def geometry(width: int, height: int, profile: str) -> dict:
    require(
        width > 0 and height > 0 and width % 2 == height % 2 == 0,
        "POST_UNSUPPORTED_SOURCE_GEOMETRY",
        "此原版画幅暂不能无裁切增强。",
    )
    w, h = width * 2, height * 2
    if profile == "qhd_fit":
        bw, bh = (2560, 1440) if width >= height else (1440, 2560)
        scale = min(Fraction(bw, width), Fraction(bh, height))
        require(scale > 1, "POST_ALREADY_QHD", "原版已达到目标尺寸，无需重复放大。")
        w, h = (round(v * scale / 2) * 2 for v in (width, height))
    else:
        require(profile == "x2", "POST_PROFILE_UNKNOWN", "只支持原比例 2 倍或 2K。")
    return {
        "profile": profile,
        "native_model_width": width * 2,
        "native_model_height": height * 2,
        "delivery_width": w,
        "delivery_height": h,
        "final_fit": "none" if (w, h) == (width * 2, height * 2) else ("up" if w > width * 2 else "down"),
    }


def run(*args):
    proc = subprocess.run(list(map(str, args)), capture_output=True, timeout=7200)
    if proc.returncode:
        raise PostError("POST_MEDIA_IO_FAILED", "媒体处理失败，请检查文件、解码器及磁盘空间。")
    return proc.stdout


def probe(path, settings, *, clock=True):
    raw = json.loads(run(settings.ffprobe_path, "-v", "error", "-show_streams", "-show_chapters", "-of", "json", path))
    vs = [x for x in raw["streams"] if x["codec_type"] == "video"]
    require(len(vs) == 1)
    v = vs[0]
    rate = Fraction(v.get("avg_frame_rate", "0") if v.get("avg_frame_rate") not in (None, "0/0") else v["r_frame_rate"])
    require(
        rate > 0
        and v.get("sample_aspect_ratio", "N/A") in ("1:1", "N/A")
        and not any(int(x.get("rotation", 0)) % 360 for x in v.get("side_data_list", [])),
        "POST_UNSUPPORTED_SOURCE_GEOMETRY",
        "仅支持已正确转正、方形像素的标准成片，不会强行拉伸。",
    )
    tracks = []
    for x in raw["streams"]:
        if x["codec_type"] == "video":
            continue
        tracks.append(
            [
                x["codec_type"],
                x.get("codec_name"),
                x.get("channels"),
                x.get("sample_rate"),
                x.get("tags", {}).get("language", "und"),
                x.get("disposition", {}).get("default", 0),
                round(float(x.get("start_time", 0)) - float(v.get("start_time", 0)), 3),
            ]
        )
    data = {
        "width": v["width"],
        "height": v["height"],
        "fps": [rate.numerator, rate.denominator],
        "tracks": tracks,
        "chapters": len(raw.get("chapters", [])),
        "color": {k: v[k] for k in ("color_space", "color_primaries", "color_transfer", "color_range") if k in v},
    }
    if clock:
        # Compare sorted display PTS, not decode order or container duration. MKV ticks are 1 ms.
        stamps = sorted(
            float(p)
            for p in run(
                settings.ffprobe_path,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "packet=pts_time",
                "-of",
                "csv=p=0",
                path,
            ).splitlines()
            if p.strip()
        )
        require(
            stamps and abs(stamps[0]) < 0.0011 and all(abs(t - i / float(rate)) < 0.0011 for i, t in enumerate(stamps)),
            "POST_FRAME_CONTRACT_MISMATCH",
            "原版或输出不是可精确重放的恒定帧率，已保留原版。",
        )
        data["frames"] = len(stamps)
    return data


def contract(path, settings, video, count, width, height):
    actual = probe(path, settings)
    require(
        (actual["frames"], actual["width"], actual["height"], actual["fps"]) == (count, width, height, video["fps"])
    )
    run(
        settings.ffmpeg_path,
        "-nostdin",
        "-xerror",
        "-v",
        "error",
        "-i",
        path,
        "-map",
        "0:v:0",
        "-an",
        "-f",
        "null",
        "-",
    )
    return actual


def product_dir(settings, order):
    return safe_asset_path(settings.data_dir, f"post-enhancement/{order.project_id}/{order.id}")


def source_file(settings, root, plan, *, master=False):
    src = plan["source"]
    rel = src["master_path" if master else "locator"]
    if src["mode"] == "manual4":
        from shine.manual4.storage.db import manual4_data_root
        from shine.manual4.storage.files import safe_m4_path

        base = manual4_data_root(settings.data_dir)
        path = safe_m4_path(base, rel)
        require(path.is_relative_to(base / "projects" / src["project_id"]), "POST_SOURCE_CHANGED", "四阶原版路径越界。")
    else:
        path = safe_asset_path(settings.data_dir if src["mode"] == "mv" else root, rel)
        if src["mode"] == "mv":
            require(
                path.is_relative_to(settings.data_dir.resolve() / "mv" / src["project_id"]),
                "POST_SOURCE_CHANGED",
                "MV 原版路径越界。",
            )
    require(
        path.is_file() and source_digest(path) == src["master_sha" if master else "sha256"],
        "POST_SOURCE_CHANGED",
        "该版原片或母带已变更或缺失，请核对后重试。",
    )
    return path


def segment_input(settings, root, order, ordinal, work):
    plan = order.plan
    src = source_file(settings, root, plan)
    start, end = plan["segments"][ordinal]
    video = plan["video"]
    path = work / "input.mp4"
    run(
        settings.ffmpeg_path,
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-i",
        src,
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS",
        "-fps_mode",
        "passthrough",
        "-c:v",
        "libx264",
        "-crf",
        "0",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        path,
    )
    contract(path, settings, video, end - start, video["width"], video["height"])
    return path


def segment_path(settings, order, item):
    return safe_asset_path(product_dir(settings, order), f"part-{item.ordinal:05d}.mp4")


def audio_hash(path, settings, tracks):
    if not tracks:
        return None
    # streamhash alone cannot detect a gap or offset introduced during a remux.
    timing = run(
        settings.ffprobe_path,
        "-v",
        "error",
        "-select_streams",
        "a",
        "-show_entries",
        "packet=stream_index,pts_time,duration_time,size",
        "-of",
        "compact",
        path,
    )
    return hashlib.sha256(
        timing
        + run(
            settings.ffmpeg_path,
            "-nostdin",
            "-v",
            "error",
            "-i",
            path,
            "-map",
            "0:a?",
            "-map",
            "0:s?",
            "-map",
            "0:t?",
            "-c",
            "copy",
            "-f",
            "streamhash",
            "-hash",
            "sha256",
            "-",
        )
    ).hexdigest()


def finish(settings, root, order, items, work, heartbeat):
    plan = order.plan
    source = plan["source"]
    original = source_file(settings, root, plan)
    geo = plan["geometry"]
    video = plan["video"]
    segments = []
    for item in items:
        start, end = plan["segments"][item.ordinal]
        path = segment_path(settings, order, item)
        require(
            path.is_file() and source_digest(path) == item.output_sha256,
            "POST_SEGMENT_CHANGED",
            f"第 {item.ordinal + 1} 段缓存缺失或变更，可重试该段。",
        )
        segments.append(
            MVAssemblySegmentInput(str(item.ordinal), item.ordinal, item.id, path, end - start, item.output_sha256)
        )
    fmt = get_delivery_format_spec(source["format"])
    opts = dict(
        fps_num=video["fps"][0],
        fps_den=video["fps"][1],
        ffmpeg_path=settings.ffmpeg_path,
        ffprobe_path=settings.ffprobe_path,
    )
    width, height = geo["delivery_width"], geo["delivery_height"]
    heartbeat()
    joined = concat_mv_video_segments(
        segments, work / ("joined" + fmt.extension), width=width, height=height, delivery_format=fmt.format_id, **opts
    )
    heartbeat()
    extra = {}
    if source["mode"] == "mv":
        master = source_file(settings, root, plan, master=True)
        receipt = mux_mv_with_master(
            video_only_path=joined["path"],
            video_only_sha256=joined["sha256"],
            expected_video_frames=video["frames"],
            master_path=master,
            expected_master_sha256=source["master_sha"],
            output_dir=work,
            output_stem="hd",
            delivery_profile=fmt.format_id,
            **opts,
        )
        result = receipt.output_path
        extra = {
            "pcm_verified": receipt.pcm_verified,
            "audio_stream_copied": receipt.audio_stream_copied,
            "master_sha256": receipt.master_sha256_after,
        }
    else:
        result = work / ("hd" + fmt.extension)
        errors = mux_source_audio(joined["path"], original, result, ffmpeg=settings.ffmpeg_path)
        require(not errors, "POST_AUDIO_CONTRACT_MISMATCH", "无法原样封装声音或字幕；原片不受影响。")
    actual = contract(result, settings, video, video["frames"], width, height)
    digest = audio_hash(original, settings, video["tracks"])
    require(
        video["tracks"] == actual["tracks"]
        and video["chapters"] == actual["chapters"]
        and audio_hash(result, settings, actual["tracks"]) == digest,
        "POST_AUDIO_CONTRACT_MISMATCH",
        "原版音轨或字幕校验不一致，未发布衍生版。",
    )
    require(source_digest(original) == source["sha256"], "POST_SOURCE_CHANGED", "原版已变更。")
    heartbeat()
    sha = source_digest(result)
    # Publish only inside the final fenced transaction. Content naming makes a crash
    # between filesystem rename and SQL commit safe even if a re-mux changes MKV UIDs.
    return result, {
        "name": "hd-" + sha + fmt.extension,
        "bytes": result.stat().st_size,
        "sha256": sha,
        "audio_digest": digest,
        "source_sha256": source["sha256"],
        "media": actual,
        **extra,
    }

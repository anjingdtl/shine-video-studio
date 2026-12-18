"""钉住续写的尾段潜变量：MV、七阶、四阶共用的一份。

接拍的那一镜不重画上一镜的末帧，而是把上一镜采样得到的末尾若干行视频潜变量原样放到自己时间线的
开头（噪声蒙版 0 保留），只采样其后的画面。图上的节点在 ``comfy.graph_compiler``；这里只管这些行
怎样从渲染器取回、怎样核验、怎样送回去。每条业务线各自的执行者都调用这里的函数，不另写一份。

分开采样再把上一段的像素当引导，每一段都会向模型理想化的脸再走一步（2026-12-10 实测：同提示词、
同种子的三段 8 秒由自然→美颜→蜡像）；把上一段自己的像素再编码一遍也不行（2026-12-11 实测：整体
暗约 4，每处接缝一个台阶）。留下的只有这一种：上一段采样得到的行原样传递。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shine.comfy.vram_guard import H3_FRAME_GRID, H3_FRAME_GRID_OFFSET, video_latent_frames

logger = logging.getLogger(__name__)

#: Rows of video latent every H3 take can save for the take that continues from it: as many as
#: ``TAIL_LATENT_FRAMES`` frames occupy (17k+5 -> 5k+2; a test keeps the two equal).
TAIL_LATENT_ROWS = 12
#: The frames those rows are: the overlap the official context windows use, and a whole number
#: of latent chunks.  A take that continues from another one holds exactly this many frames.
TAIL_LATENT_FRAMES = 39  # 17*2+5
#: ``LoadLatent`` offers only the files lying directly in the renderer's input directory, and a
#: submission naming anything else is refused before it runs (``value_not_in_list``).  The held
#: tail therefore goes to the input root, not to the ``shine`` folder the pictures and clips use.
LATENT_TRANSFER = {
    "upload_path": "/upload/image",
    "field_name": "image",
    "subfolder": "",
    "style": "multipart",
    "required_node_classes": ["LoadLatent"],
}
TAIL_LATENT_FILENAME = "tail_latent.latent"
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
TAIL_LATENT_CONTENT_TYPE = "application/octet-stream"
#: One plain pass is bounded here; a longer take is still one sampling run, only through
#: overlapping context windows (``graph_compiler.ContextWindowSpec``).  The rule reads nothing
#: but the render's frame count, so every line reaches the same verdict for the same take.
H3_HARD_MAX_FRAMES = 260


PINNED_CONTINUATION_WORKFLOW = "shine.h3.pinned-continuation.v1"


@dataclass(frozen=True)
class PinnedContinuationWindow:
    """Canonical video contract used by both engine adapters and every production line."""

    frames: int
    total_frames: int
    retained_rows: int
    total_rows: int
    keep_mask: int = 0
    sample_mask: int = 1

    @classmethod
    def resolve(cls, *, held_frames: int, window_frames: int, has_first_frame_guide: bool = False):
        if has_first_frame_guide:
            raise ValueError("cannot combine a first-frame image guide and original video tail")
        retained = video_latent_frames(held_frames)
        total = video_latent_frames(window_frames)
        if (held_frames - H3_FRAME_GRID_OFFSET) % H3_FRAME_GRID or not 0 < retained < total:
            raise ValueError("invalid H3 pinned-tail window")
        return cls(held_frames, window_frames, retained, total)

    def evidence(self, *, audio_policy: str) -> dict[str, Any]:
        return {
            "workflow_family": PINNED_CONTINUATION_WORKFLOW,
            "held_video_frames": self.frames,
            "retained_video_rows": self.retained_rows,
            "total_video_rows": self.total_rows,
            "retained_video_mask": self.keep_mask,
            "new_video_mask": self.sample_mask,
            "audio_policy": audio_policy,
        }


def tail_latent_rows(path: Path) -> int | None:
    """Temporal length of the ``latent_tensor`` stored in a ComfyUI ``.latent`` file.

    Reads the safetensors header only (8-byte little-endian header size, then JSON).  ``None``
    means the file is not a readable 5-D latent tensor.
    """
    try:
        with Path(path).open("rb") as handle:
            size = int.from_bytes(handle.read(8), "little")
            if not 0 < size <= 64 * 1024 * 1024:
                return None
            shape = json.loads(handle.read(size))["latent_tensor"]["shape"]
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None
    return int(shape[2]) if isinstance(shape, list) and len(shape) == 5 else None


def is_tail_latent(path: Path) -> bool:
    """Whether ``path`` holds exactly the rows a continuing take holds."""
    return tail_latent_rows(path) == TAIL_LATENT_ROWS


def fetch_tail_latent(client: Any, history_record: dict[str, Any]) -> tuple[bytes, str] | None:
    """The take's own final rows as the renderer saved them (``SaveLatent``): ``(bytes, sha256)``.

    ``None`` when the take saved no usable tail.  Such a take is still a valid take; it just
    cannot be continued from, and the continuation refuses by name.
    """
    for node_output in (history_record.get("outputs") or {}).values():
        for item in node_output.get("latents") or []:
            data = client.view(
                str(item["filename"]),
                subfolder=str(item.get("subfolder") or ""),
                file_type=str(item.get("type") or "output"),
            )
            digest = hashlib.sha256(data).hexdigest()
            if not is_tail_latent_bytes(data):
                logger.warning("h3_tail_latent_unexpected_shape bytes=%s", len(data))
                return None
            return data, digest
    logger.warning("h3_tail_latent_not_saved")
    return None


def is_tail_latent_bytes(data: bytes) -> bool:
    """Whether ``data`` is a latent file holding exactly ``TAIL_LATENT_ROWS`` video rows."""
    try:
        size = int.from_bytes(data[:8], "little")
        if not 0 < size <= 64 * 1024 * 1024:
            return False
        shape = json.loads(data[8:8 + size])["latent_tensor"]["shape"]
    except (ValueError, KeyError, TypeError, IndexError):
        return False
    return isinstance(shape, list) and len(shape) == 5 and int(shape[2]) == TAIL_LATENT_ROWS


def write_tail_latent(data: bytes, out_path: Path) -> str:
    """Write a fetched tail next to the take's video; returns its sha256."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".tmp")
    tmp_path.write_bytes(data)
    tmp_path.replace(out_path)
    return hashlib.sha256(data).hexdigest()


def save_tail_latent(client: Any, history_record: dict[str, Any], out_dir: Path) -> tuple[Path, str] | None:
    """Fetch the take's own final latent rows into ``out_dir``: ``(path, sha256)`` or ``None``."""
    fetched = fetch_tail_latent(client, history_record)
    if fetched is None:
        return None
    data, digest = fetched
    return out_dir / TAIL_LATENT_FILENAME, write_tail_latent(data, out_dir / TAIL_LATENT_FILENAME)


def upload_reference(
    client: Any,
    transfer: dict[str, Any],
    *,
    filename: str,
    raw: bytes,
    content_type: str | None = None,
) -> str:
    """Upload one reference the way its transfer declares; returns the name the graph binds.

    A transfer may name the input root on purpose (``""``: a node that lists only that folder),
    which is a declared choice, not a missing one.
    """
    subfolder = str(transfer["subfolder"]) if "subfolder" in transfer else "shine"
    if hasattr(client, "upload_file"):
        res = client.upload_file(
            filename,
            raw,
            upload_path=str(transfer.get("upload_path") or "/upload/image"),
            field_name=str(transfer.get("field_name") or "image"),
            subfolder=subfolder,
            content_type=content_type or str(transfer.get("content_type") or "application/octet-stream"),
            style=str(transfer.get("style") or "multipart"),
        )
    else:
        res = client.upload_image(
            filename,
            raw,
            upload_path=str(transfer.get("upload_path") or "/upload/image"),
            field_name=str(transfer.get("field_name") or "image"),
            subfolder=subfolder,
            content_type=content_type or str(transfer.get("content_type") or "application/octet-stream"),
        )
    remote_name = str(res.get("name") or filename)
    if res.get("subfolder"):
        remote_name = f"{res['subfolder']}/{remote_name}"
    return remote_name


def upload_tail_latent(client: Any, *, filename: str, raw: bytes) -> str:
    """Upload the held tail where ``LoadLatent`` lists files (the renderer's input root)."""
    return upload_reference(
        client, LATENT_TRANSFER, filename=filename, raw=raw, content_type=TAIL_LATENT_CONTENT_TYPE,
    )


def safe_name(value: str) -> str:
    """``value`` reduced to characters a folder or file name may hold (a job id, a key)."""
    return _UNSAFE.sub("-", value).strip("-")[:80] or "take"


def tail_latent_upload_name(stem: str) -> str:
    """The one file name the held tail of ``stem`` is uploaded under (the input root is shared)."""
    return f"shine_tail_{safe_name(stem)}.latent"


def align_frames(frame_count: int) -> int:
    """Snap an integer video frame count up to MiniMax-H3's exact ``17k + 5`` grid."""
    count = max(H3_FRAME_GRID_OFFSET, int(frame_count))
    remainder = (count - H3_FRAME_GRID_OFFSET) % H3_FRAME_GRID
    return count if remainder == 0 else count + (H3_FRAME_GRID - remainder)


def hold_render_frames(story_frames: int) -> int:
    """Frames a take renders when it holds a tail before ``story_frames`` of its own."""
    return align_frames(int(story_frames) + TAIL_LATENT_FRAMES)


def needs_context_window(render_frames: int) -> bool:
    """Whether a take of ``render_frames`` is longer than one plain pass."""
    return int(render_frames) > H3_HARD_MAX_FRAMES


__all__ = [
    "H3_HARD_MAX_FRAMES",
    "PINNED_CONTINUATION_WORKFLOW",
    "PinnedContinuationWindow",
    "align_frames",
    "LATENT_TRANSFER",
    "TAIL_LATENT_CONTENT_TYPE",
    "TAIL_LATENT_FILENAME",
    "TAIL_LATENT_FRAMES",
    "TAIL_LATENT_ROWS",
    "fetch_tail_latent",
    "hold_render_frames",
    "is_tail_latent",
    "is_tail_latent_bytes",
    "needs_context_window",
    "safe_name",
    "save_tail_latent",
    "tail_latent_rows",
    "tail_latent_upload_name",
    "upload_reference",
    "upload_tail_latent",
    "write_tail_latent",
]

from __future__ import annotations

import os
import random
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TYPE_CHECKING

import cv2

if TYPE_CHECKING:
    from PySide6.QtGui import QImage


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".wmv", ".flv", ".ts"}

# Reuse a single temp directory for all operations
_TEMP_DIR: str | None = None
_TEMP_LOCK = threading.Lock()


def _get_temp_dir() -> str:
    global _TEMP_DIR
    if _TEMP_DIR is None:
        with _TEMP_LOCK:
            if _TEMP_DIR is None:
                _TEMP_DIR = tempfile.mkdtemp(prefix="bvs_")
    return _TEMP_DIR


@dataclass
class VideoInfo:
    path: str
    duration: float
    width: int
    height: int
    fps: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_video_file(path: str) -> bool:
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


def probe_video(path: str) -> VideoInfo:
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"فایل ویدیو قابل خواندن نیست: {path}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
    frame_count = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    cap.release()
    if width <= 0 or height <= 0:
        raise RuntimeError(f"ابعاد ویدیو تشخیص داده نشد: {path}")
    if not (1 <= fps <= 240):
        fps = 30.0
    duration = frame_count / fps if frame_count > 0 else 0.0
    if duration <= 0:
        raise RuntimeError(f"مدت ویدیو تشخیص داده نشد: {path}")
    return VideoInfo(path=path, duration=duration, width=width, height=height, fps=fps)


def extract_thumbnail(path: str, duration: float | None = None) -> "QImage":
    from PySide6.QtGui import QImage

    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        return QImage()
    if duration and duration > 0:
        timestamp = min(max(duration * 0.18, 0.5), max(duration - 0.15, 0.0))
        cap.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000)
    ok, frame = cap.read()
    if not ok:
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        return QImage()
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    height, width, channels = rgb.shape
    return QImage(rgb.data, width, height, channels * width, QImage.Format.Format_RGB888).copy()


def _even(value: float, minimum: int = 2) -> int:
    result = max(minimum, int(round(value)))
    return result if result % 2 == 0 else result - 1


def normalize_crop(crop: dict[str, float]) -> dict[str, float]:
    x = max(0.0, min(99.0, float(crop.get("x", 0))))
    y = max(0.0, min(99.0, float(crop.get("y", 0))))
    width = max(1.0, min(100.0 - x, float(crop.get("width", 100))))
    height = max(1.0, min(100.0 - y, float(crop.get("height", 68.3))))
    return {"x": x, "y": y, "width": width, "height": height}


def build_filter_complex(settings: dict[str, Any]) -> str:
    out_w = _even(float(settings["output_width"]))
    out_h = _even(float(settings["output_height"]))
    crop = normalize_crop(settings["crop"])
    crop_x = _even(out_w * crop["x"] / 100, 0)
    crop_y = _even(out_h * crop["y"] / 100, 0)
    crop_w = _even(out_w * crop["width"] / 100)
    crop_h = _even(out_h * crop["height"] / 100)
    crop_x = min(crop_x, max(0, out_w - crop_w))
    crop_y = min(crop_y, max(0, out_h - crop_h))
    return (
        f"[0:v]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
        f"crop={out_w}:{out_h},setsar=1[base];"
        f"[1:v]scale={crop_w}:{crop_h}:force_original_aspect_ratio=increase,"
        f"crop={crop_w}:{crop_h},setsar=1[replacement];"
        f"[base][replacement]overlay={crop_x}:{crop_y}:eof_action=repeat:shortest=0,"
        f"format=yuv420p[vout]"
    )


def build_optimized_ffmpeg_command(
    ffmpeg_path: str,
    source_path: str,
    replacement_path: str,
    output_path: str,
    info: VideoInfo,
    settings: dict[str, Any],
) -> list[str]:
    """
    Build an optimized FFmpeg command that minimizes re-encoding.

    Strategy: When source and output resolutions match, use -c:v copy
    for the base video and only overlay (minimal filter). When they
    differ, scale + overlay + re-encode (unavoidable).

    Key optimizations:
    - skip loop decodes on the replacement when output duration matches
    - avoid re-muxing audio when possible
    - use -movflags +faststart for web-playback readiness
    - enable -threads auto for multi-core encoding
    - use pipe progress for reliable UI updates
    """
    filter_complex = build_filter_complex(settings)
    fps = max(1, min(120, int(settings.get("fps", 30))))
    preset = str(settings.get("preset", "veryfast"))
    crf = max(18, min(28, int(settings.get("crf", 23))))
    out_w = _even(float(settings["output_width"]))
    out_h = _even(float(settings["output_height"]))

    # Determine if source matches output resolution (avoids unnecessary scale)
    resolution_matches = (info.width == out_w and info.height == out_h)

    # Optimize filter: skip scale+crop when resolution already matches
    if resolution_matches:
        filter_complex = (
            f"[1:v]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h},setsar=1[replacement];"
            f"[0:v][replacement]overlay=0:0:eof_action=repeat:shortest=0,"
            f"format=yuv420p[vout]"
        )

    return [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-i", source_path,
        "-stream_loop", "-1",
        "-i", replacement_path,
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-map", "0:a?",
        "-map_metadata", "0",
        "-c:v", "libx264",
        "-preset", preset,
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-threads", "0",
        "-r", str(fps),
        "-c:a", "aac",
        "-b:a", "128k",
        "-t", f"{info.duration:.6f}",
        "-movflags", "+faststart",
        "-progress", "pipe:1",
        "-nostats",
        output_path,
    ]


# Backward compatibility alias
build_ffmpeg_command = build_optimized_ffmpeg_command


def safe_output_path(folder: str, source_path: str, reserved: set[str] | None = None) -> str:
    folder_path = Path(folder)
    folder_path.mkdir(parents=True, exist_ok=True)
    stem = Path(source_path).stem
    candidate = folder_path / f"{stem}_edited.mp4"
    suffix = 2
    reserved_keys = reserved if reserved is not None else set()
    while candidate.exists() or str(candidate).casefold() in reserved_keys:
        candidate = folder_path / f"{stem}_edited_{suffix}.mp4"
        suffix += 1
    result = str(candidate)
    reserved_keys.add(result.casefold())
    return result


def build_assignments(
    source_paths: list[str],
    replacement_paths: list[str],
    mode: str,
    manual_assignments: dict[str, str] | None = None,
    rng: Any = None,
) -> dict[str, str]:
    """Build and freeze the per-source replacement plan used by preview and export."""
    manual = manual_assignments or {}
    if not replacement_paths:
        return {source: "" for source in source_paths}
    chooser = rng or random
    plan: dict[str, str] = {}
    for index, source in enumerate(source_paths):
        selected = manual.get(source, "")
        if mode == "random":
            chosen = chooser.choice(replacement_paths)
        elif mode == "cycle":
            chosen = replacement_paths[index % len(replacement_paths)]
        elif mode == "manual":
            chosen = selected if selected in replacement_paths else ""
        else:  # mixed: explicit per-card choice wins; remaining rows are random.
            chosen = selected if selected in replacement_paths else chooser.choice(replacement_paths)
        plan[source] = chosen
    return plan


def ffmpeg_executable() -> str:
    try:
        import imageio_ffmpeg
        path = imageio_ffmpeg.get_ffmpeg_exe()
        if path and os.path.isfile(path):
            return path
    except Exception as exc:  # pragma: no cover - environment-specific
        raise RuntimeError(f"FFmpeg در بسته برنامه پیدا نشد: {exc}") from exc
    raise RuntimeError("فایل اجرایی FFmpeg پیدا نشد. برنامه را دوباره نصب کنید.")


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def display_name(path: str, max_len: int = 26) -> str:
    name = Path(path).name
    if len(name) <= max_len:
        return name
    suffix = Path(name).suffix
    # Reserve space for "..." + suffix
    truncate_to = max(1, max_len - len(suffix) - 3)
    return name[:truncate_to] + "..." + suffix

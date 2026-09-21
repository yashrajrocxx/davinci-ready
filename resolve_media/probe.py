"""Phase 1: media probing via ffprobe JSON.

Only job: turn a media path into typed stream facts. No codec
decisions here — the planner must ask compat.py (Phase 2).
"""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .errors import FFProbeFailedError, FFProbeNotFoundError, MediaNotFoundError


def parse_ratio(value: str | None) -> float | None:
    """Parse ffprobe-style 'num/den' (or plain float) to float. None if invalid."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    if "/" in value:
        num, _, den = value.partition("/")
        try:
            n, d = float(num), float(den)
        except ValueError:
            return None
        if d == 0:
            return None
        return n / d
    try:
        return float(value)
    except ValueError:
        return None


def _safe_int(value: object) -> int | None:
    try:
        return int(str(value))
    except (ValueError, TypeError):
        return None


def _safe_float(value: object) -> float | None:
    try:
        return float(str(value))
    except (ValueError, TypeError):
        return None


@dataclass(frozen=True)
class VideoStream:
    index: int
    codec_name: str
    profile: str | None = None
    level: int | None = None
    width: int | None = None
    height: int | None = None
    pix_fmt: str | None = None
    bits_per_raw_sample: int | None = None
    r_frame_rate: str | None = None
    avg_frame_rate: str | None = None
    time_base: str | None = None
    duration: float | None = None
    bit_rate: int | None = None
    nb_frames: int | None = None
    color_space: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    color_range: str | None = None
    field_order: str | None = None
    language: str | None = None
    rotation: int = 0
    is_default: bool = False

    @property
    def fps(self) -> float | None:
        """Nominal fps (avg_frame_rate preferred). None if unparseable."""
        return parse_ratio(self.avg_frame_rate) or parse_ratio(self.r_frame_rate)

    @property
    def vfr_suspected(self) -> bool:
        """Heuristic only: r_frame_rate vs avg_frame_rate mismatch.

        Neither mismatch proves VFR nor equality proves CFR (see Phase 2
        packet-pts confirmation if ever needed). v1 only reports this.
        """
        r = parse_ratio(self.r_frame_rate)
        a = parse_ratio(self.avg_frame_rate)
        if r is None or a is None or a == 0:
            return False
        return abs(r - a) / a > 0.001


@dataclass(frozen=True)
class AudioStream:
    index: int
    codec_name: str
    profile: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    channel_layout: str | None = None
    sample_fmt: str | None = None
    bits_per_sample: int | None = None
    bit_rate: int | None = None
    duration: float | None = None
    language: str | None = None
    is_default: bool = False


@dataclass(frozen=True)
class OtherStream:
    """Subtitles, attachments, data, etc. Dropped from v1 output, reported only."""

    index: int
    codec_type: str
    codec_name: str


@dataclass(frozen=True)
class ProbeResult:
    path: Path
    format_name: str | None
    duration: float | None
    size: int | None
    bit_rate: int | None
    video: tuple[VideoStream, ...] = ()
    audio: tuple[AudioStream, ...] = ()
    other: tuple[OtherStream, ...] = ()

    @property
    def primary_video(self) -> VideoStream | None:
        return self.video[0] if self.video else None

    @property
    def has_video(self) -> bool:
        return bool(self.video)

    @property
    def has_audio(self) -> bool:
        return bool(self.audio)

    def summary(self) -> str:
        v = (
            f"{p.codec_name} {p.width}x{p.height} {p.fps:.2f}fps".rstrip("0").rstrip(".")
            if (p := self.primary_video) and p.fps
            else (f"{self.primary_video.codec_name}" if self.primary_video else "no video")
        )
        a = (
            f"{self.audio[0].codec_name} ({len(self.audio)} track(s))"
            if self.audio
            else "no audio"
        )
        vfr = " [VFR suspected]" if self.primary_video and self.primary_video.vfr_suspected else ""
        return f"{v}{vfr} + {a}"


def _parse_rotation(s: dict) -> int:
    """Display rotation in degrees, normalized to {0, 90, 180, 270}.

    Phones store portrait orientation either as a rotate tag (MKV/MP4)
    or as display-matrix side data (Android Camera2). Anything else
    (garbage values) is treated as 0 rather than failing the file.
    """
    tags = s.get("tags", {}) or {}
    for k, v in tags.items():
        if str(k).lower() == "rotate":
            try:
                return int(float(str(v))) % 360
            except (ValueError, TypeError):
                break
    for sd in s.get("side_data_list", []) or []:
        if not isinstance(sd, dict):
            continue
        if "rotation" in sd:
            try:
                return int(float(sd["rotation"])) % 360
            except (ValueError, TypeError):
                continue
    return 0


def _build_video(s: dict) -> VideoStream:
    disp = s.get("disposition", {}) or {}
    tags = s.get("tags", {}) or {}
    return VideoStream(
        index=int(s.get("index", -1)),
        codec_name=str(s.get("codec_name", "unknown")),
        profile=s.get("profile"),
        level=_safe_int(s.get("level")),
        width=_safe_int(s.get("width")),
        height=_safe_int(s.get("height")),
        pix_fmt=s.get("pix_fmt"),
        bits_per_raw_sample=_safe_int(s.get("bits_per_raw_sample") or s.get("bits_per_sample")),
        r_frame_rate=s.get("r_frame_rate"),
        avg_frame_rate=s.get("avg_frame_rate"),
        time_base=s.get("time_base"),
        duration=_safe_float(s.get("duration")),
        bit_rate=_safe_int(s.get("bit_rate")),
        nb_frames=_safe_int(s.get("nb_frames")),
        color_space=s.get("color_space"),
        color_transfer=s.get("color_transfer"),
        color_primaries=s.get("color_primaries"),
        color_range=s.get("color_range"),
        field_order=s.get("field_order"),
        language=tags.get("language"),
        rotation=_parse_rotation(s),
        is_default=bool(disp.get("default", 0)),
    )


def _build_audio(s: dict) -> AudioStream:
    disp = s.get("disposition", {}) or {}
    tags = s.get("tags", {}) or {}
    return AudioStream(
        index=int(s.get("index", -1)),
        codec_name=str(s.get("codec_name", "unknown")),
        profile=s.get("profile"),
        sample_rate=_safe_int(s.get("sample_rate")),
        channels=_safe_int(s.get("channels")),
        channel_layout=s.get("channel_layout") or s.get("ch_layout"),
        sample_fmt=s.get("sample_fmt"),
        bits_per_sample=_safe_int(s.get("bits_per_sample") or s.get("bits_per_raw_sample")),
        bit_rate=_safe_int(s.get("bit_rate")),
        duration=_safe_float(s.get("duration")),
        language=tags.get("language"),
        is_default=bool(disp.get("default", 0)),
    )


def probe(
    path: str | Path,
    *,
    ffprobe_path: str = "ffprobe",
    timeout: float = 30.0,
) -> ProbeResult:
    """Probe a media file. Never modifies the file. Raises structured errors."""
    p = Path(path)
    if not p.exists():
        raise MediaNotFoundError(f"File not found: '{p}'. Nothing was processed.")
    if shutil.which(ffprobe_path) is None:
        raise FFProbeNotFoundError(
            f"Required tool '{ffprobe_path}' was not found on PATH. Install ffmpeg."
        )
    # Arg array only — never shell=True (untrusted filenames).
    cmd = [
        ffprobe_path,
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(p),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise FFProbeFailedError(str(p), -1, f"timed out after {timeout}s: {e}")
    if proc.returncode != 0:
        raise FFProbeFailedError(str(p), proc.returncode, proc.stderr.strip()[-2000:])
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise FFProbeFailedError(str(p), proc.returncode, "ffprobe returned invalid JSON")

    fmt = data.get("format", {}) or {}
    videos: list[VideoStream] = []
    audios: list[AudioStream] = []
    others: list[OtherStream] = []
    for s in data.get("streams", []) or []:
        ctype = s.get("codec_type")
        if ctype == "video":
            videos.append(_build_video(s))
        elif ctype == "audio":
            audios.append(_build_audio(s))
        else:
            others.append(
                OtherStream(
                    index=int(s.get("index", -1)),
                    codec_type=str(ctype or "unknown"),
                    codec_name=str(s.get("codec_name", "unknown")),
                )
            )
    return ProbeResult(
        path=p,
        format_name=fmt.get("format_name"),
        duration=_safe_float(fmt.get("duration")),
        size=_safe_int(fmt.get("size")),
        bit_rate=_safe_int(fmt.get("bit_rate")),
        video=tuple(videos),
        audio=tuple(audios),
        other=tuple(others),
    )

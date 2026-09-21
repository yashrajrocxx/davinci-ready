"""Central compatibility engine for DaVinci Resolve Free on Linux.

THE ONLY place codec decisions are made. The planner (plan.py) and
executor (exec.py) must ask this module — never invent ad-hoc checks.

Basis: Blackmagic R19/R20 supported-codec matrices (no verified R21
matrix exists; R19/R20 used as best available):
- Free Linux decodes: NO H.264, NO H.265, NO AAC. YES DNxHR/DNxHD,
  YES ProRes, YES PCM/MP3/FLAC/ALAC, YES AV1 video (NVIDIA-gated).
- Container support is irrelevant if the streams are incompatible.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .probe import AudioStream, ProbeResult, VideoStream

COPY = "copy"
TRANSCODE = "transcode"
DROP = "drop"

READY = "ready"  # nothing to convert
CONVERT = "conversion_required"
UNSUPPORTED = "unsupported"  # no usable media streams at all

# ffprobe codec_name values, not marketing names.
COMPATIBLE_VIDEO = frozenset({"dnxhd", "prores", "cfhd"})
COMPATIBLE_AUDIO = frozenset(
    {
        "pcm_s16le", "pcm_s24le", "pcm_s32le",
        "pcm_s16be", "pcm_s24be", "pcm_s32be",
        "pcm_f32le", "pcm_f32be", "pcm_u8",
        "mp3", "flac", "alac",
    }
)
TEN_BIT_PIX_FMTS = frozenset(
    {
        "yuv422p10le", "yuv444p10le", "gbrp10le",
        "yuv420p10le", "yuv420p10be", "yuv422p10be",
    }
)

AUDIO_TARGET = "pcm_s16le"
VIDEO_TARGET = "dnxhd"
DNXHR_HQ = ("dnxhr_hq", "yuv422p")
DNXHR_HQX = ("dnxhr_hqx", "yuv422p10le")

# Hard ffmpeg dnxhd limits: smaller pictures cannot be encoded at all.
DNXHR_MIN_WIDTH = 256
DNXHR_MIN_HEIGHT = 120


@dataclass(frozen=True)
class StreamDecision:
    stream_index: int
    kind: str  # "video" | "audio" | "other"
    codec_name: str
    action: str  # copy | transcode | drop
    target: str | None = None
    reason: str = ""
    rotation: int = 0  # video only: bake into pixels on transcode


@dataclass(frozen=True)
class CompatResult:
    status: str  # ready | conversion_required | unsupported
    video: tuple[StreamDecision, ...] = ()
    audio: tuple[StreamDecision, ...] = ()
    dropped: tuple[StreamDecision, ...] = ()
    dnxhr_profile: str | None = None
    dnxhr_pix_fmt: str | None = None
    vfr_suspected: bool = False
    reasons: tuple[str, ...] = ()

    @property
    def needs_conversion(self) -> bool:
        return self.status == CONVERT

    def user_summary(self) -> str:
        if self.status == READY:
            return "Already Resolve-ready."
        if self.status == UNSUPPORTED:
            return "No usable media streams found."
        parts = []
        if any(d.action == TRANSCODE for d in self.video):
            parts.append(f"video -> {VIDEO_TARGET}/{self.dnxhr_profile}")
        if any(d.action == TRANSCODE for d in self.audio):
            parts.append(f"audio -> {AUDIO_TARGET}")
        if self.vfr_suspected:
            parts.append("VFR suspected (reported only, timing preserved)")
        return "Will convert: " + ", ".join(parts) + "."


def _is_10bit_source(videos: tuple[VideoStream, ...]) -> bool:
    for v in videos:
        if v.bits_per_raw_sample is not None and v.bits_per_raw_sample > 8:
            return True
        if v.pix_fmt in TEN_BIT_PIX_FMTS:
            return True
    return False


def encodability_error(result: ProbeResult) -> str | None:
    """Pre-flight refusal for pictures the DNxHR encoder cannot take.

    Returns a human message, or None when everything convertible fits.
    Rotation is accounted for: a 90/270° transpose swaps the dimensions
    before they reach the encoder.
    """
    for v in result.video:
        if v.codec_name in COMPATIBLE_VIDEO:
            continue
        w, h = v.width or 0, v.height or 0
        rot = v.rotation if v.rotation in (90, 180, 270) else 0
        if rot in (90, 270):
            w, h = h, w
        if w < DNXHR_MIN_WIDTH or h < DNXHR_MIN_HEIGHT:
            return (
                f"video is {v.width}x{v.height}"
                + (f" (rotated to {w}x{h})" if rot else "")
                + f", below the DNxHR minimum of "
                f"{DNXHR_MIN_WIDTH}x{DNXHR_MIN_HEIGHT}. "
                "Tiny clips like this cannot become editing intermediates; "
                "original left untouched."
            )
    return None


def analyze(result: ProbeResult) -> CompatResult:
    """Decide per-stream actions for one probed file."""
    reasons: list[str] = []
    video: list[StreamDecision] = []
    audio: list[StreamDecision] = []
    dropped: list[StreamDecision] = []

    for v in result.video:
        rot = v.rotation if v.rotation in (90, 180, 270) else 0
        if v.codec_name in COMPATIBLE_VIDEO:
            video.append(StreamDecision(v.index, "video", v.codec_name, COPY,
                                        reason="already Resolve-compatible",
                                        rotation=0))
        else:
            video.append(StreamDecision(v.index, "video", v.codec_name, TRANSCODE,
                                        target=VIDEO_TARGET,
                                        reason=f"{v.codec_name} is not decodable in Resolve Free on Linux",
                                        rotation=rot))
        if rot:
            reasons.append(
                f"video stream {v.index}: {rot}° display rotation will be "
                "baked into pixels so portrait stays portrait")
    for a in result.audio:
        if a.codec_name in COMPATIBLE_AUDIO:
            audio.append(StreamDecision(a.index, "audio", a.codec_name, COPY,
                                        reason="already Resolve-compatible"))
        else:
            audio.append(StreamDecision(a.index, "audio", a.codec_name, TRANSCODE,
                                        target=AUDIO_TARGET,
                                        reason=f"{a.codec_name} is not decodable in Resolve on Linux"))
    for o in result.other:
        dropped.append(StreamDecision(o.index, o.codec_type, o.codec_name, DROP,
                                       reason="subtitles/attachments are not carried in v1 outputs"))

    if not video and not audio:
        return CompatResult(UNSUPPORTED, reasons=("no video or audio streams",))

    vfr = any(v.vfr_suspected for v in result.video)
    if vfr:
        reasons.append("variable frame rate suspected; source timing will be preserved")

    transcodes_video = any(d.action == TRANSCODE for d in video)
    profile = pix_fmt = None
    if transcodes_video:
        profile, pix_fmt = DNXHR_HQX if _is_10bit_source(result.video) else DNXHR_HQ

    for d in (*video, *audio):
        if d.action == TRANSCODE:
            reasons.append(f"{d.kind} stream {d.stream_index} ({d.codec_name}): {d.reason}")
    for d in dropped:
        reasons.append(f"dropped {d.kind} stream {d.stream_index} ({d.codec_name})")

    status = CONVERT if any(d.action == TRANSCODE for d in (*video, *audio)) else READY
    return CompatResult(
        status=status,
        video=tuple(video),
        audio=tuple(audio),
        dropped=tuple(dropped),
        dnxhr_profile=profile,
        dnxhr_pix_fmt=pix_fmt,
        vfr_suspected=vfr,
        reasons=tuple(reasons),
    )

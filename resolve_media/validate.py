"""Output validation: re-probe the result, compare against the plan."""
from __future__ import annotations

from dataclasses import dataclass, field

from .compat import AUDIO_TARGET, COPY, TRANSCODE, VIDEO_TARGET
from .errors import ValidationFailedError
from .plan import ConversionPlan
from .probe import ProbeResult, probe


@dataclass
class ValidationResult:
    ok: bool
    checks: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def validate_output(
    plan: ConversionPlan,
    result: ProbeResult,
    *,
    source: ProbeResult,
    ffprobe_path: str = "ffprobe",
) -> ValidationResult:
    """Compare re-probed output against plan expectations. Raises on failure."""
    checks: list[str] = []
    problems: list[str] = []

    if not result.path.exists():
        problems.append("output file does not exist")
    elif (size := result.path.stat().st_size) <= 0:
        problems.append("output file is empty")
    else:
        checks.append(f"output exists ({size} bytes)")

    exp_v = [d for d in plan.compat.video if d.action in (COPY, TRANSCODE)]
    exp_a = [d for d in plan.compat.audio if d.action in (COPY, TRANSCODE)]
    if len(result.video) != len(exp_v):
        problems.append(f"expected {len(exp_v)} video stream(s), found {len(result.video)}")
    else:
        checks.append(f"video streams: {len(result.video)}")
    if len(result.audio) != len(exp_a):
        problems.append(f"expected {len(exp_a)} audio stream(s), found {len(result.audio)}")
    else:
        checks.append(f"audio streams: {len(result.audio)}")

    for got, want in zip(result.video, plan.compat.video):
        if want.action == TRANSCODE and got.codec_name != VIDEO_TARGET:
            problems.append(f"video stream {want.stream_index}: expected {VIDEO_TARGET}, got {got.codec_name}")
        elif want.action == COPY and got.codec_name != want.codec_name:
            problems.append(f"video stream {want.stream_index}: expected copy of {want.codec_name}, got {got.codec_name}")
    for got, want in zip(result.audio, plan.compat.audio):
        if want.action == TRANSCODE and got.codec_name != AUDIO_TARGET:
            problems.append(f"audio stream {want.stream_index}: expected {AUDIO_TARGET}, got {got.codec_name}")
        elif want.action == COPY and got.codec_name != want.codec_name:
            problems.append(f"audio stream {want.stream_index}: expected copy of {want.codec_name}, got {got.codec_name}")
    if not problems:
        checks.append("codecs match plan")

    for got, want, src_v in zip(result.video, plan.compat.video,
                                list(source.video) + [None] * len(result.video)):
        if want.rotation and got.rotation:
            problems.append(
                f"video stream {want.stream_index}: rotation tag survived "
                "transcode instead of being baked into pixels"
            )
        if src_v is None or got.width is None or src_v.width is None:
            continue
        exp = (src_v.height, src_v.width) if want.rotation in (90, 270) else (src_v.width, src_v.height)
        if (got.width, got.height) != exp:
            problems.append(
                f"video stream {want.stream_index}: resolution changed "
                f"({src_v.width}x{src_v.height} -> {got.width}x{got.height})"
            )
        else:
            checks.append("resolution preserved")

    if source.duration and result.duration:
        tol = max(1.0, source.duration * 0.05)
        if abs(source.duration - result.duration) > tol:
            problems.append(
                f"duration drifted ({source.duration:.1f}s -> {result.duration:.1f}s)"
            )
        else:
            checks.append("duration matches")

    vr = ValidationResult(ok=not problems, checks=checks, problems=problems)
    if not vr.ok:
        raise ValidationFailedError(str(result.path), problems)
    return vr


def reprobe(path: str, *, ffprobe_path: str = "ffprobe") -> ProbeResult:
    from pathlib import Path

    return probe(Path(path), ffprobe_path=ffprobe_path)

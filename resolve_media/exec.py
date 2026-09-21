"""FFmpeg execution. Builds arg arrays from ConversionPlan; never shell=True."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .compat import AUDIO_TARGET, COPY, TRANSCODE, VIDEO_TARGET
from .errors import ConversionFailedError, DiskSpaceError, FFmpegNotFoundError
from .plan import ConversionPlan

# Rough DNxHR size estimate: source bytes x factor. DNxHR HQ is ~10-15x a
# phone H.264; HQX larger. This is a pre-flight guard, not a quote.
SIZE_FACTOR = {"dnxhr_hq": 12.0, "dnxhr_hqx": 20.0}
MIN_FREE_MARGIN = 512 * 1024 * 1024


def check_disk_space(plan: ConversionPlan, dest_dir: Path) -> int:
    """Raise DiskSpaceError if output likely won't fit. Returns estimate bytes."""
    factor = SIZE_FACTOR.get(plan.compat.dnxhr_profile or "dnxhr_hq", 12.0)
    try:
        src_size = plan.source.stat().st_size
    except OSError:
        src_size = 0
    estimate = int(src_size * factor) + MIN_FREE_MARGIN
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(dest_dir).free
    except OSError:
        return estimate
    if free < estimate:
        raise DiskSpaceError(
            f"Not enough disk space for '{plan.source.name}': "
            f"~{estimate / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free. "
            "Nothing was started."
        )
    return estimate


def build_args(
    plan: ConversionPlan,
    *,
    ffmpeg_path: str = "ffmpeg",
    use_nvdec: bool = True,
) -> list[str]:
    """ffmpeg arg array for a conversion plan. Passthrough plans have no args."""
    if plan.is_passthrough:
        raise ValueError("passthrough plans need no ffmpeg invocation")
    args = [ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y"]
    if use_nvdec:
        args += ["-hwaccel", "nvdec"]
    args += ["-i", str(plan.source)]
    # Explicit per-stream mapping: video outputs first, then audio. Dropped
    # streams are simply never mapped.
    out_index = 0
    for d in plan.compat.video:
        args += ["-map", f"0:{d.stream_index}"]
        tag = f"v:{out_index}"
        if d.action == TRANSCODE:
            args += [
                f"-c:{tag}", VIDEO_TARGET,
                f"-profile:{tag}", plan.compat.dnxhr_profile,
                f"-pix_fmt:{tag}", plan.compat.dnxhr_pix_fmt,
            ]
        else:
            args += [f"-c:{tag}", "copy"]
        out_index += 1
    out_index = 0
    for d in plan.compat.audio:
        args += ["-map", f"0:{d.stream_index}"]
        tag = f"a:{out_index}"
        if d.action == TRANSCODE:
            args += [f"-c:{tag}", AUDIO_TARGET]
        else:
            args += [f"-c:{tag}", "copy"]
        out_index += 1
    args += ["-map_metadata", "0", str(plan.output)]
    return args


def _run(cmd: list[str], timeout: float) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return -1, "ffmpeg timed out"
    tail = (proc.stderr or "").strip()[-1500:]
    return proc.returncode, tail


def convert(
    plan: ConversionPlan,
    *,
    ffmpeg_path: str = "ffmpeg",
    use_nvdec: bool = True,
    timeout: float = 3600.0,
) -> Path:
    """Run the conversion. NVDEC first, software fallback. Cleans partials."""
    if shutil.which(ffmpeg_path) is None:
        raise FFmpegNotFoundError(
            f"Required tool '{ffmpeg_path}' was not found on PATH. Install ffmpeg."
        )
    plan.output.parent.mkdir(parents=True, exist_ok=True)
    if use_nvdec:
        rc, tail = _run(build_args(plan, ffmpeg_path=ffmpeg_path, use_nvdec=True), timeout)
        if rc == 0:
            return plan.output
        # Fall through to software decode; nvdec often fails on odd sources.
    else:
        tail = ""
    rc, tail2 = _run(build_args(plan, ffmpeg_path=ffmpeg_path, use_nvdec=False), timeout)
    if rc == 0:
        return plan.output
    try:
        if plan.output.exists():
            plan.output.unlink()
    except OSError:
        pass
    raise ConversionFailedError(str(plan.source), tail2 or tail)


def place_ready(plan: ConversionPlan) -> Path:
    """Already-compatible file: hardlink when safe, else copy. Never moves source."""
    plan.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        plan.output.hardlink_to(plan.source)
        return plan.output
    except OSError:
        pass
    shutil.copy2(plan.source, plan.output)
    return plan.output

"""End-to-end pipeline: probe -> compat -> plan -> place/convert -> validate.

Single-job orchestration. Concurrency (2 workers) is handled by the
watcher/CLI fanning out with threads; each file goes through here.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from . import store
from .compat import UNSUPPORTED, analyze, encodability_error
from .config import Settings
from .errors import ResolveMediaError
from .exec import check_disk_space, convert, place_ready
from .plan import ConversionPlan, plan_for_source
from .probe import ProbeResult, probe
from .validate import reprobe, validate_output

LINKED = "linked"
CONVERTED = "converted"
SKIPPED_DUP = "skipped_duplicate"
FAILED = "failed"

MEDIA_EXTS = frozenset(
    {
        # Video containers (consumer + camera). Codec fitness is decided
        # by compat.py from ffprobe data, never by extension.
        ".mp4", ".mov", ".mkv", ".m4v", ".avi", ".webm", ".mxf", ".mts",
        ".m2ts", ".3gp", ".3g2", ".ogv",
        # Audio: every common consumer codec. Resolve Linux takes
        # WAV/AIFF PCM, MP3 CBR, FLAC, ALAC; everything else (AAC,
        # Opus, Vorbis, WMA, AC3, DTS, AMR, ...) becomes PCM S16LE.
        ".mp3", ".wav", ".flac", ".m4a", ".aac", ".opus", ".ogg", ".wma",
        ".aif", ".aiff", ".amr", ".mka", ".ac3", ".eac3", ".dts",
    }
)


@dataclass
class JobOutcome:
    status: str
    source: Path
    output: Path | None
    message: str
    job_id: int | None = None


def fingerprint_of(path: Path) -> str:
    st = path.stat()
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{int(st.st_mtime)}"


def is_media_file(path: Path) -> bool:
    return path.suffix.lower() in MEDIA_EXTS


def iter_media(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    """Split inputs into (media files, skipped non-media files).

    Extension check only — nothing is opened, probed, or read here, so
    zips/images/whatever are skipped cheaply without touching them.
    Dirs recurse; directly-passed non-media files are skipped, not probed.
    """
    media: list[Path] = []
    skipped: list[Path] = []
    for p in paths:
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and not f.name.startswith("."):
                    (media if is_media_file(f) else skipped).append(f)
        elif p.is_file():
            (media if is_media_file(p) else skipped).append(p)
        else:
            skipped.append(p)
    return media, skipped


def stash_failure(source: Path, cfg: Settings, error: str) -> Path:
    """Copy failed source into FAILED/ + sidecar log. Original untouched."""
    cfg.failed.mkdir(parents=True, exist_ok=True)
    dest = cfg.failed / source.name
    from .plan import reserve_unique

    dest = reserve_unique(dest)
    try:
        shutil.copy2(source, dest)
    except OSError:
        pass
    try:
        dest.with_suffix(dest.suffix + ".log").write_text(error)
    except OSError:
        pass
    return dest


def process_file(
    source: Path,
    cfg: Settings,
    *,
    base_dir: Path | None = None,
    skip_dupe_check: bool = False,
) -> JobOutcome:
    """Process one file fully. Never raises; failures become JobOutcome."""
    conn = store.open_db(cfg.db_path)
    try:
        try:
            fp = fingerprint_of(source)
        except OSError as e:
            return JobOutcome(FAILED, source, None, f"Cannot read file: {e}")

        if not skip_dupe_check:
            prev = store.completed_for(conn, fp)
            if prev and prev.output and Path(prev.output).exists():
                return JobOutcome(SKIPPED_DUP, source, Path(prev.output),
                                  f"Already processed -> {prev.output}", prev.id)

        try:
            probed: ProbeResult = probe(source, ffprobe_path=cfg.ffprobe_path)
            compat = analyze(probed)
            if compat.status == UNSUPPORTED:
                raise ResolveMediaError("No video or audio streams found.")
            too_small = encodability_error(probed)
            if too_small is not None:
                raise ResolveMediaError(too_small)
            plan = plan_for_source(probed, compat, edit_root=cfg.edit,
                                   base_dir=base_dir, suffix=cfg.ready_suffix)
            if plan.is_passthrough:
                out = place_ready(plan)
                jid = store.record(conn, source=str(source), fingerprint=fp,
                                   status="done", output=str(out),
                                   detail={"mode": LINKED, "summary": compat.user_summary()})
                return JobOutcome(LINKED, source, out,
                                  f"Already Resolve-ready -> {out}", jid)
            check_disk_space(plan, cfg.edit)
            out = convert(plan, ffmpeg_path=cfg.ffmpeg_path, use_nvdec=cfg.use_nvdec)
            out_probed = reprobe(out, ffprobe_path=cfg.ffprobe_path)
            validate_output(plan, out_probed, source=probed, ffprobe_path=cfg.ffprobe_path)
            jid = store.record(conn, source=str(source), fingerprint=fp,
                               status="done", output=str(out),
                               detail={"mode": CONVERTED, "summary": compat.user_summary()})
            return JobOutcome(CONVERTED, source, out, f"Ready for Resolve -> {out}", jid)
        except ResolveMediaError as e:
            stash_failure(source, cfg, str(e))
            jid = store.record(conn, source=str(source), fingerprint=fp,
                               status="failed", detail={"error": str(e)})
            return JobOutcome(FAILED, source, None, str(e), jid)
    finally:
        conn.close()

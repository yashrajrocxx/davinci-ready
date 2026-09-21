"""Conversion planning. Asks compat.analyze(); never decides codecs itself."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .compat import CONVERT, CompatResult
from .probe import ProbeResult


@dataclass(frozen=True)
class ConversionPlan:
    source: Path
    output: Path
    compat: CompatResult
    is_passthrough: bool  # True: already compatible -> hardlink/copy, no ffmpeg

    @property
    def needs_conversion(self) -> bool:
        return self.compat.status == CONVERT


def reserve_unique(path: Path) -> Path:
    """Never overwrite: append _1, _2, ... before the suffix."""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    i = 1
    while True:
        cand = path.with_name(f"{stem}_{i}{suffix}")
        if not cand.exists():
            return cand
        i += 1


def _mirror_or_flat(source: Path, dest_root: Path, base_dir: Path | None) -> Path:
    if base_dir:
        try:
            rel = source.resolve().relative_to(base_dir.resolve())
            return dest_root / rel.parent
        except ValueError:
            pass
    return dest_root


def plan_for_source(
    result: ProbeResult,
    compat: CompatResult,
    *,
    edit_root: Path,
    base_dir: Path | None = None,
    suffix: str = "_resolve",
) -> ConversionPlan:
    """Map a probe+compat result to an output path. No ffmpeg here."""
    out_dir = _mirror_or_flat(result.path, edit_root, base_dir)
    if compat.status == CONVERT:
        candidate = out_dir / f"{result.path.stem}{suffix}.mov"
    else:
        # Already compatible: keep the original filename (hardlink/copy as-is).
        candidate = out_dir / result.path.name
    return ConversionPlan(
        source=result.path,
        output=reserve_unique(candidate),
        compat=compat,
        is_passthrough=compat.status != CONVERT,
    )

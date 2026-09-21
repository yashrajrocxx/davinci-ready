"""Shared structured errors. Codec decisions live only in compat.py."""
from __future__ import annotations


class ResolveMediaError(Exception):
    """Base for all expected, user-reportable failures."""


class MediaNotFoundError(ResolveMediaError):
    pass


class FFProbeNotFoundError(ResolveMediaError):
    pass


class FFProbeFailedError(ResolveMediaError):
    def __init__(self, path: str, returncode: int, stderr: str):
        self.path = path
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(
            f"Could not analyze '{path}' (ffprobe exit {returncode}). "
            "Original file was not modified."
        )


class FFmpegNotFoundError(ResolveMediaError):
    pass


class ConversionFailedError(ResolveMediaError):
    def __init__(self, path: str, stderr_tail: str):
        self.path = path
        self.stderr_tail = stderr_tail
        super().__init__(
            f"Conversion failed for '{path}'. Original file was not modified."
            + (f"\nffmpeg: {stderr_tail}" if stderr_tail else "")
        )


class ValidationFailedError(ResolveMediaError):
    def __init__(self, path: str, problems: list[str]):
        self.path = path
        self.problems = problems
        super().__init__(
            f"Converted file '{path}' failed validation: {'; '.join(problems)}. "
            "Original file was not modified."
        )


class DiskSpaceError(ResolveMediaError):
    pass

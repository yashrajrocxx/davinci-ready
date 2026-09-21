"""Recursive INCOMING watcher. Zero-dep polling of dir listings (cheap).

Only ffprobes a file after its size+mtime are stable for `settle`
seconds AND size > 0. Never processes growing downloads/copies.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .pipeline import is_media_file


#: Half-written downloads / temp files: never touch, even when stable.
PARTIAL_SUFFIXES = frozenset(
    {
        ".part", ".crdownload", ".tmp", ".download", ".partial",
        ".filepart", ".opdownload", ".!ut", ".bak",
    }
)


@dataclass
class _Seen:
    size: int
    mtime: float
    stable_since: float | None = None


@dataclass
class Watcher:
    root: Path
    settle: float = 3.0
    poll: float = 1.0
    _seen: dict[str, _Seen] = field(default_factory=dict)
    _done: set[str] = field(default_factory=set)

    def _snapshot(self) -> dict[str, tuple[int, float]]:
        snap: dict[str, tuple[int, float]] = {}
        if not self.root.exists():
            return snap
        for f in self.root.rglob("*"):
            if not f.is_file() or f.name.startswith("."):
                continue
            if not is_media_file(f) or f.suffix.lower() in PARTIAL_SUFFIXES:
                continue
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            snap[str(f)] = (st.st_size, st.st_mtime)
        return snap

    def collect_ready(self, now: float | None = None) -> list[Path]:
        """One scan step. Returns newly-stable files (also marks them done)."""
        now = time.time() if now is None else now
        snap = self._snapshot()
        for gone in list(self._seen):
            if gone not in snap:
                del self._seen[gone]
        ready: list[Path] = []
        for path, (size, mtime) in snap.items():
            prev = self._seen.get(path)
            if prev is None or (prev.size, prev.mtime) != (size, mtime):
                # New, changed, or re-added: (re)start the stability clock
                # and allow reprocessing even if handled before.
                self._seen[path] = _Seen(size, mtime, None)
                self._done.discard(path)
                continue
            if path in self._done:
                continue
            if prev.stable_since is None:
                prev.stable_since = now
                continue
            if now - prev.stable_since >= self.settle:
                self._done.add(path)
                ready.append(Path(path))
        return sorted(ready)

    def run_forever(self, handler: Callable[[Path], None],
                    stop_after: float | None = None) -> None:
        """Poll loop. Handler called once per stable file; dupe-safe via store."""
        start = time.time()
        while True:
            for p in self.collect_ready():
                handler(p)
            if stop_after is not None and time.time() - start >= stop_after:
                return
            time.sleep(self.poll)

"""v1 configuration: XDG paths + a small JSON settings file."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path


def _xdg(base_var: str, default_sub: str) -> Path:
    base = os.environ.get(base_var)
    if base:
        return Path(base)
    return Path.home() / default_sub


@dataclass
class Settings:
    incoming: Path = field(default_factory=lambda: Path.home() / "Media" / "INCOMING")
    edit: Path = field(default_factory=lambda: Path.home() / "Media" / "EDIT")
    failed: Path = field(default_factory=lambda: Path.home() / "Media" / "FAILED")
    workers: int = 2
    settle_seconds: float = 3.0
    use_nvdec: bool = True
    notifications: bool = True
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    ready_suffix: str = "_resolve"

    @property
    def db_path(self) -> Path:
        return _xdg("XDG_STATE_HOME", ".local/state") / "resolve-media" / "jobs.db"

    @property
    def log_dir(self) -> Path:
        return _xdg("XDG_STATE_HOME", ".local/state") / "resolve-media" / "logs"

    @staticmethod
    def config_path() -> Path:
        return _xdg("XDG_CONFIG_HOME", ".config") / "resolve-media" / "config.json"

    def ensure_dirs(self) -> None:
        for d in (self.incoming, self.edit, self.failed, self.db_path.parent, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)

    def to_json(self) -> str:
        d = asdict(self)
        for k in ("incoming", "edit", "failed", "db_path", "log_dir"):
            d.pop(k, None)
        d.update(
            {
                "incoming": str(self.incoming),
                "edit": str(self.edit),
                "failed": str(self.failed),
            }
        )
        return json.dumps(d, indent=2)

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        p = cls.config_path()
        if not p.exists():
            return s
        try:
            raw = json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            return s
        for k in ("incoming", "edit", "failed"):
            if raw.get(k):
                setattr(s, k, Path(raw[k]).expanduser())
        for k in ("workers", "settle_seconds", "use_nvdec", "notifications",
                  "ffmpeg_path", "ffprobe_path", "ready_suffix"):
            if k in raw:
                setattr(s, k, raw[k])
        return s

    def save(self) -> Path:
        p = self.config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.to_json())
        return p

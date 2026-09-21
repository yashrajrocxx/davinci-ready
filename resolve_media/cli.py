"""CLI: check / make-ready / watch / status / retry / install."""
from __future__ import annotations

import argparse
import concurrent.futures
import shutil
import sys
from pathlib import Path

from . import store
from .compat import analyze
from .config import Settings
from .errors import ResolveMediaError
from .notify import notify
from .pipeline import (
    CONVERTED,
    FAILED,
    LINKED,
    SKIPPED_DUP,
    JobOutcome,
    fingerprint_of,
    is_media_file,
    iter_media,
    process_file,
)
from .probe import probe

SERVICE_MENU_NAME = "resolve-media.desktop"
SERVICE_UNIT_NAME = "resolve-media-watch.service"
APP_MENU_NAME = "resolve-media-gui.desktop"

SERVICE_MENU_TEMPLATE = """[Desktop Entry]
Type=Service
Name=Resolve Media
NoDisplay=true
MimeType=video/*;audio/*;inode/directory;
Actions=makeReady;checkCompat;
X-KDE-Submenu=Resolve Media
X-KDE-Priority=TopLevel

[Desktop Action makeReady]
Name=Make Resolve-ready
Icon=video-mp4
Exec={bin} make-ready %F

[Desktop Action checkCompat]
Name=Check compatibility
Icon=dialog-information
Exec={bin} check %F
"""

SYSTEMD_UNIT_TEMPLATE = """[Unit]
Description=Resolve Media INCOMING watcher
After=graphical-session.target

[Service]
Type=simple
ExecStart={bin} watch
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""

APP_MENU_TEMPLATE = """[Desktop Entry]
Type=Application
Name=Resolve Media
Comment=Make media ready for DaVinci Resolve on Linux
Icon=video-mp4
Exec={bin} gui
Terminal=false
Categories=AudioVideo;Video;
MimeType=video/*;audio/*;
StartupWMClass=Resolve Media
"""


def _apply_overrides(cfg: Settings, a: argparse.Namespace) -> Settings:
    if getattr(a, "incoming", None):
        cfg.incoming = Path(a.incoming).expanduser()
    if getattr(a, "edit", None):
        cfg.edit = Path(a.edit).expanduser()
    if getattr(a, "failed", None):
        cfg.failed = Path(a.failed).expanduser()
    if getattr(a, "workers", None):
        cfg.workers = int(a.workers)
    if getattr(a, "no_nvdec", False):
        cfg.use_nvdec = False
    return cfg


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--incoming", default=None)
    p.add_argument("--edit", default=None)
    p.add_argument("--failed", default=None)
    p.add_argument("--workers", default=None, type=int)
    p.add_argument("--no-nvdec", action="store_true")


def cmd_check(a: argparse.Namespace, cfg: Settings) -> int:
    files, skipped = iter_media([Path(x) for x in a.paths])
    for s in skipped:
        print(f"[skip] {s}: not a media file, untouched.")
    if not files:
        print("No media files given.")
        return 2
    rc = 0
    for f in files:
        try:
            r = probe(f, ffprobe_path=cfg.ffprobe_path)
            c = analyze(r)
            icon = {"ready": "[ok]", "conversion_required": "[convert]"}.get(
                c.status, "[skip]")
            print(f"{icon} {f}: {r.summary()}")
            print(f"     {c.user_summary()}")
            if a.verbose:
                for reason in c.reasons:
                    print(f"       - {reason}")
        except ResolveMediaError as e:
            rc = 1
            print(f"[fail] {f}: {e}")
    return rc


def _process_many(files: list[Path], cfg: Settings, base: Path | None) -> list[JobOutcome]:
    outcomes: list[JobOutcome] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, cfg.workers)) as ex:
        futs = {ex.submit(process_file, f, cfg, base_dir=base): f for f in files}
        for fut in concurrent.futures.as_completed(futs):
            outcomes.append(fut.result())
    # Deterministic order for output.
    outcomes.sort(key=lambda o: str(o.source))
    return outcomes


def cmd_make_ready(a: argparse.Namespace, cfg: Settings) -> int:
    cfg.ensure_dirs()
    roots = [Path(x) for x in a.paths]
    files, skipped = iter_media(roots)
    for s in skipped:
        print(f"[skip] {s}: not a media file, untouched.")
    if not files:
        print("No media files found.")
        return 2
    base = roots[0] if len(roots) == 1 and roots[0].is_dir() else None
    if base is None and cfg.incoming in [r.resolve() for r in roots if r.exists()]:
        base = cfg.incoming
    outcomes = _process_many(files, cfg, base)
    done = sum(o.status == CONVERTED for o in outcomes)
    linked = sum(o.status == LINKED for o in outcomes)
    skipped = sum(o.status == SKIPPED_DUP for o in outcomes)
    failed = [o for o in outcomes if o.status == FAILED]
    for o in outcomes:
        print(f"[{o.status}] {o.source} -> {o.message}")
    summary = f"{done} converted, {linked} already ready, {skipped} skipped, {len(failed)} failed"
    print(summary)
    if len(files) == 1:
        # Single-file run (the Dolphin click case): per-file feedback,
        # since there is no terminal showing the lines above.
        o = outcomes[0]
        if cfg.notifications:
            notify("Resolve Media", f"[{o.status}] {o.source.name}: {o.message}",
                   urgency="critical" if o.status == FAILED else "normal")
    elif cfg.notifications:
        notify("Resolve Media", summary,
               urgency="critical" if failed else "normal")
    return 1 if failed else 0


def cmd_watch(a: argparse.Namespace, cfg: Settings) -> int:
    from .watcher import Watcher

    cfg.ensure_dirs()
    if a.settle is not None:
        cfg.settle_seconds = float(a.settle)
    print(f"Watching {cfg.incoming} -> {cfg.edit} "
          f"(settle {cfg.settle_seconds}s, workers {cfg.workers})")
    watcher = Watcher(cfg.incoming, settle=cfg.settle_seconds)

    def handle(p: Path) -> None:
        o = process_file(p, cfg, base_dir=cfg.incoming)
        print(f"[{o.status}] {p} -> {o.message}", flush=True)
        if cfg.notifications:
            notify("Resolve Media", f"[{o.status}] {Path(p).name}: {o.message}")

    try:
        watcher.run_forever(handle)
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


def cmd_status(a: argparse.Namespace, cfg: Settings) -> int:
    import json

    conn = store.open_db(cfg.db_path)
    try:
        for j in store.recent(conn, limit=a.limit):
            line = (f"#{j.id} [{j.status}] {j.source}"
                    + (f" -> {j.output}" if j.output else ""))
            if j.status == "failed" and j.detail:
                try:
                    err = json.loads(j.detail).get("error", "")
                except (ValueError, AttributeError):
                    err = ""
                if err:
                    line += f"\n      {err.splitlines()[0][:200]}"
            print(line)
    finally:
        conn.close()
    return 0


def cmd_retry(a: argparse.Namespace, cfg: Settings) -> int:
    cfg.ensure_dirs()
    conn = store.open_db(cfg.db_path)
    try:
        job = store.get(conn, int(a.job_id))
    finally:
        conn.close()
    if job is None:
        print(f"No job #{a.job_id}.")
        return 2
    src = Path(job.source)
    if not src.exists():
        print(f"Source no longer exists: {src}")
        return 1
    o = process_file(src, cfg, skip_dupe_check=True)
    print(f"[{o.status}] {o.source} -> {o.message}")
    return 0 if o.status != FAILED else 1


def cmd_install(a: argparse.Namespace, cfg: Settings) -> int:
    exe = shutil.which("resolve-media")
    if exe is None:
        exe = sys.argv[0]
    menu_dir = Path.home() / ".local" / "share" / "kio" / "servicemenus"
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    apps_dir = Path.home() / ".local" / "share" / "applications"
    menu_dir.mkdir(parents=True, exist_ok=True)
    unit_dir.mkdir(parents=True, exist_ok=True)
    apps_dir.mkdir(parents=True, exist_ok=True)
    (menu_dir / SERVICE_MENU_NAME).write_text(SERVICE_MENU_TEMPLATE.format(bin=exe))
    try:
        (menu_dir / SERVICE_MENU_NAME).chmod(0o755)
    except OSError:
        pass
    (unit_dir / SERVICE_UNIT_NAME).write_text(SYSTEMD_UNIT_TEMPLATE.format(bin=exe))
    (apps_dir / APP_MENU_NAME).write_text(APP_MENU_TEMPLATE.format(bin=exe))
    print(f"Wrote {menu_dir / SERVICE_MENU_NAME}")
    print(f"Wrote {unit_dir / SERVICE_UNIT_NAME}")
    print(f"Wrote {apps_dir / APP_MENU_NAME}")
    print("Dolphin picks up service menus immediately (no restart needed).")
    if a.enable:
        import subprocess

        for cmd in (["systemctl", "--user", "daemon-reload"],
                    ["systemctl", "--user", "enable", "--now",
                     SERVICE_UNIT_NAME]):
            try:
                subprocess.run(cmd, capture_output=True, timeout=30)
            except OSError as e:
                print(f"Could not run {' '.join(cmd)}: {e}")
                return 1
        print("Watcher service enabled and started.")
    else:
        print("Enable later with: systemctl --user enable --now "
              + SERVICE_UNIT_NAME)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="resolve-media",
                                description="Make media Resolve-ready on Linux.")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="Analyze compatibility without converting.")
    c.add_argument("paths", nargs="+")
    c.add_argument("-v", "--verbose", action="store_true")
    _common(c)

    m = sub.add_parser("make-ready", help="Convert only what is necessary into EDIT.")
    m.add_argument("paths", nargs="+")
    _common(m)

    w = sub.add_parser("watch", help="Watch INCOMING and process stable files.")
    w.add_argument("--settle", default=None, type=float)
    _common(w)

    s = sub.add_parser("status", help="Show recent jobs.")
    s.add_argument("--limit", default=20, type=int)

    r = sub.add_parser("retry", help="Reprocess a job's source file.")
    r.add_argument("job_id")

    i = sub.add_parser("install", help="Install Dolphin menu + systemd user unit.")
    i.add_argument("--enable", action="store_true",
                   help="Also enable+start the watcher service.")

    g = sub.add_parser("gui", help="Open the graphical interface.")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    cfg = Settings.load()
    _apply_overrides(cfg, a)
    if a.cmd == "check":
        return cmd_check(a, cfg)
    if a.cmd == "make-ready":
        return cmd_make_ready(a, cfg)
    if a.cmd == "watch":
        return cmd_watch(a, cfg)
    if a.cmd == "status":
        return cmd_status(a, cfg)
    if a.cmd == "retry":
        return cmd_retry(a, cfg)
    if a.cmd == "install":
        return cmd_install(a, cfg)
    if a.cmd == "gui":
        from .gui import main as gui_main

        return gui_main()
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

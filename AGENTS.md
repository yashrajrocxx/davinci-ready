# AGENTS.md

Python CLI-first v1 (`resolve_media/`), zero runtime deps for the core (stdlib only). Complete pipeline: probe → compat → plan → exec → validate → CLI → SQLite → Dolphin → watcher → systemd → notify → PKGBUILD. Optional Qt6 GUI in `gui.py` (PySide6, offscreen-tested, never imported by the core).

- Tests: `python3 -m unittest discover -s tests -v` (42 tests, also clean under `-W error::ResourceWarning`; no pytest in env)
- Toolchain: system `ffmpeg`/`ffprobe` v9 (`dnxhd`/`prores_ks`/`pcm_s16le`, `cuda` hwaccel). No GPU on dev box — NVDEC path tested as graceful fallback only
- Compat rules centralized in `compat.py` (`analyze()`); `plan.py`/`exec.py` must ask it, never add codec checks
- v1 behavior: DNxHR HQ / HQX-by-genuine-10-bit, PCM S16LE, all audio tracks, keep res/fps/timing, VFR report-only, rotation baked via explicit transpose+noautorotate (validate checks dims incl. swap), subs dropped+reported, hardlink-when-safe (copy fallback), `_resolve` + `_N` naming, atomic .part+os.replace outputs, explicit `-f mov`, 2 workers, NVDEC→software fallback (both tails kept), rough disk-space guard, tiny-clip pre-flight refusal (<256x120), SQLite dedupe by dev:ino:size:mtime
- Selection is extension-only and cheap: `iter_media()` returns (media, skipped) and never probes non-media (zips/images skipped with a message, never ffprobed, never FAILED-stashed). Watcher additionally ignores partial-download suffixes (.part/.crdownload/.tmp/…) and re-arms `_done` paths whose size/mtime changed
- 2026-09-21 incident: Dolphin right-click SIGABRTs were a wedged kdeconnectd (25s D-Bus timeouts inside kdeconnectfileitemaction.so), NOT our menu — our Exec only runs on click. If it recurs, restart kdeconnectd first. Our menu carries Name/NoDisplay so KService never sees an invalid entry
- Media untrusted: arg arrays only, never `shell=True`; originals never modified; partials deleted; failures stashed to FAILED/ + `.log`
- Known wrinkles: `desktop-file-validate` rejects KDE `Type=Service`+MimeType/Actions (test asserts only beyond-known warnings); `systemd-analyze verify` needs installed `/usr/bin/resolve-media` (test substitutes `/bin/true` for syntax)
- Default dirs: `~/Media/INCOMING|EDIT|FAILED`; state `~/.local/state/resolve-media/`, config `~/.config/resolve-media/`

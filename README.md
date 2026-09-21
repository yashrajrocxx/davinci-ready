# Resolve Media

KDE-native ingest for **DaVinci Resolve Free on Linux**.
Right-click a file, or drop it into a folder, and get an editing-ready
file in `EDIT/`. Originals are never modified.

**The whole idea:** `DROP MEDIA → MAKE RESOLVE-READY → EDIT.`
You never think about codecs. The app probes each file, converts only
the streams Resolve can't use, validates the result, and tells you.

---

## Contents

- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
  - [Method A: pip (recommended for now)](#method-a-pip-recommended-for-now)
  - [Method B: Arch package via makepkg](#method-b-arch-package-via-makepkg)
  - [Method C: manual (no install)](#method-c-manual-no-install)
  - [Step 2: KDE integration (all methods)](#step-2-kde-integration-all-methods)
  - [Verify the install](#verify-the-install)
  - [Uninstall](#uninstall)
- [Usage](#usage)
- [Behavior (v1)](#behavior-v1)
- [Configuration](#configuration)
- [Project structure](#project-structure)
- [Development](#development)
- [Troubleshooting](#troubleshooting)
- [License](#license)

---

## How it works

```
source file
    │
    ▼
probe (ffprobe) → compatibility check → conversion plan
    │                                          │
    │ compatible                               │ incompatible streams only
    ▼                                          ▼
hardlink/copy into EDIT/              ffmpeg → DNxHR video / PCM audio
                                               │
                                               ▼
                                      re-probe + validate → EDIT/
```

Failures never touch the original: the source is copied to `FAILED/`
with an error log, and the job is recorded for `retry`.

---

## Requirements

| Dependency | Version | Note |
|---|---|---|
| Python | ≥ 3.11 | stdlib only, no pip packages needed |
| `ffmpeg` / `ffprobe` | ≥ 6 recommended (v9 verified) | must include `dnxhd`, `pcm_s16le` encoders |
| KDE Plasma / Dolphin | any recent | only needed for the context menu |
| `notify-send` or `kdialog` | optional | desktop notifications; falls back to terminal output |
| NVIDIA driver + NVDEC ffmpeg build | optional | decode acceleration; CPU fallback is automatic |

On CachyOS/Arch:

```bash
sudo pacman -S python ffmpeg libnotify
```

Check your ffmpeg has what the app needs:

```bash
ffmpeg -hide_banner -encoders 2>/dev/null | grep -E 'dnxhd|pcm_s16le'
ffmpeg -hide_banner -hwaccels 2>/dev/null   # look for 'cuda' (optional)
```

---

## Installation

### Method A: pip (recommended for now)

Installs the `resolve-media` command for your user:

```bash
cd ~/Documents/Projects/davinci-ready
pip install --user .
```

Make sure `~/.local/bin` is on your `PATH` (it is by default on
CachyOS; otherwise add `export PATH="$HOME/.local/bin:$PATH"` to
`~/.bashrc` or `~/.zshrc`).

### Method B: Arch package via makepkg

Builds and installs a native package, including the Dolphin menu and
the systemd unit system-wide (still runs as your user, never root):

```bash
cd ~/Documents/Projects/davinci-ready
makepkg -si
```

(AUR upload is planned; until then, build locally with `makepkg`.)

### Method C: manual (no install)

Run straight from the source tree — nothing is compiled:

```bash
cd ~/Documents/Projects/davinci-ready
export PYTHONPATH="$PWD"
python3 -c "import sys; from resolve_media.cli import main; sys.exit(main(sys.argv[1:]))" check <file>
```

Tip: add an alias if you use this often:

```bash
alias resolve-media='PYTHONPATH=$HOME/Documents/Projects/davinci-ready python3 -c "import sys; from resolve_media.cli import main; sys.exit(main(sys.argv[1:]))"'
```

### Step 2: KDE integration (all methods)

This one command installs the Dolphin right-click menu and the
systemd watcher unit for your user:

```bash
resolve-media install --enable
```

What it does:

- writes `~/.local/share/kio/servicemenus/resolve-media.desktop`
  (Dolphin picks it up immediately, no restart)
- writes `~/.config/systemd/user/resolve-media-watch.service`
- with `--enable`: `daemon-reload` + `enable --now`, so the watcher
  starts at every login

Without `--enable`, do it later with:

```bash
systemctl --user enable --now resolve-media-watch.service
```

Or install the two files by hand (same result):

```bash
install -Dm755 packaging/kio/servicemenus/resolve-media.desktop \
  ~/.local/share/kio/servicemenus/resolve-media.desktop
install -Dm644 packaging/systemd/resolve-media-watch.service \
  ~/.config/systemd/user/resolve-media-watch.service
systemctl --user daemon-reload
systemctl --user enable --now resolve-media-watch.service
```

First run creates the working folders:

```bash
resolve-media make-ready --help   # any run ensures ~/Media/INCOMING ~/Media/EDIT ~/Media/FAILED
```

### Verify the install

```bash
resolve-media check <any-video.mp4>   # expect: [convert] or [ok] + a plan
systemctl --user is-active resolve-media-watch.service
```

Right-click a video in Dolphin → you should see
**Resolve Media → Make Resolve-ready** and **Check compatibility**.

### Uninstall

```bash
# pip install:
pip uninstall resolve-media
# makepkg install:
sudo pacman -R resolve-media
# integration files (both methods):
rm ~/.local/share/kio/servicemenus/resolve-media.desktop
systemctl --user disable --now resolve-media-watch.service
rm ~/.config/systemd/user/resolve-media-watch.service
```

Your media folders (`~/Media/…`) and job history
(`~/.local/state/resolve-media/`) are left alone — delete them
manually if wanted.

---

## Usage

```bash
resolve-media check <file...>        # analyze only, change nothing
resolve-media make-ready <file|dir>  # convert only what is necessary
resolve-media watch                  # watch ~/Media/INCOMING -> ~/Media/EDIT
resolve-media status [--limit 20]    # recent jobs from SQLite history
resolve-media retry <job-id>         # reprocess a failed job's source
```

Common overrides (all commands that process media):

```bash
resolve-media make-ready --incoming ~/Videos/ORI --edit ~/Videos/EDIT \
  --failed ~/Videos/FAILED --workers 1 --no-nvdec <path>
```

Dolphin: right-click file(s) or folder →
**Resolve Media → Make Resolve-ready** (converts) or
**Check compatibility** (reports only).

## Graphical interface (optional)

Same engine, Qt6 frontend — native on Plasma, works on GNOME and Hyprland:

```bash
sudo pacman -S pyside6        # CachyOS/Arch; pip users: pip install resolve-media[gui]
resolve-media gui             # or: resolve-media-gui, or the app launcher
```

The window offers file/folder picking plus drag-and-drop, a per-file
status list, click-for-analysis details, an optional output folder
(empty = Ready folder), and Settings for folders, workers, NVDEC,
notifications, and the background watcher (start/stop now + start at
login). Conversions run in the background; the window stays responsive.

---

## Behavior (v1)

- **Video:** H.264 / H.265 / AV1 / VP9 / … → DNxHR HQ
  (`dnxhr_hq`/`yuv422p`); genuine 10-bit sources → DNxHR HQX
  (`dnxhr_hqx`/`yuv422p10le`). Already-compatible (DNxHR, ProRes,
  CineForm) is stream-copied, never re-encoded.
- **Audio:** AAC and other Resolve-incompatible codecs → PCM S16LE.
  **All** audio tracks are kept. Compatible audio (PCM, MP3, FLAC,
  ALAC) is copied.
- **Untouched:** resolution, frame rate, timing. VFR is detected and
  reported, never normalized. Phone portrait clips (rotation metadata)
  are baked to real portrait pixels so they don't come out sideways.
- **Dropped (reported):** subtitles, attachments, chapters — v1
  outputs are video + audio only.
- **Already-ready files:** hardlinked into `EDIT/` (copy fallback
  across filesystems), original filename kept.
- **Naming:** `<name>_resolve.mov`, then `<name>_resolve_1.mov`… —
  never overwrites. Encodes go through temp `.part` files moved
  atomically into place, so interrupted jobs can't leave corrupt outputs.
- **Limits, stated plainly:** clips smaller than 256x120 can't become
  DNxHR (encoder minimum) and are refused with a clear message instead
  of an ffmpeg error dump.
- **Safety:** originals are never modified, moved, or deleted.
  Partial outputs are removed on failure; failed sources are copied
  to `FAILED/` with a `.log` sidecar.
- **Scale:** 2 concurrent jobs by default; NVDEC decode when
  available with automatic CPU fallback; rough disk-space pre-check.

---

## Configuration

Optional JSON file at `~/.config/resolve-media/config.json`
(everything has working defaults; CLI flags override per run):

```json
{
  "incoming": "/home/you/Media/INCOMING",
  "edit": "/home/you/Media/EDIT",
  "failed": "/home/you/Media/FAILED",
  "workers": 2,
  "settle_seconds": 3.0,
  "use_nvdec": true
}
```

State lives under XDG paths automatically:

- job history (SQLite): `~/.local/state/resolve-media/jobs.db`
- logs: `~/.local/state/resolve-media/logs/`

---

## Project structure

```
resolve_media/
  probe.py      ffprobe → typed stream facts (no codec decisions)
  compat.py     THE compatibility engine (all codec rules live here)
  plan.py       probe+compat → output path (naming, tree mirroring)
  exec.py       ffmpeg arg arrays, NVDEC→CPU fallback, hardlink/copy
  validate.py   re-probe output vs plan (streams, codecs, duration)
  pipeline.py   end-to-end per-file orchestration + failure stash
  store.py      SQLite history + duplicate fingerprints
  watcher.py    recursive INCOMING watcher (stability gate, zero-dep)
  notify.py     notify-send → kdialog → terminal fallback
  config.py     XDG paths + JSON settings
  cli.py        check / make-ready / watch / status / retry / install
packaging/
  kio/servicemenus/resolve-media.desktop   Dolphin context menu
  systemd/resolve-media-watch.service      user autostart unit
tests/          42 unittest tests (no pytest needed)
PKGBUILD        Arch/CachyOS package
```

---

## Development

```bash
python3 -m unittest discover -s tests -v          # full suite
python3 -W error::ResourceWarning -m unittest discover -s tests   # + leak check
```

Rules: stdlib only; subprocess arg arrays, never `shell=True`;
codec decisions only in `compat.py`; originals never modified.

---

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `resolve-media: command not found` | `~/.local/bin` not on `PATH`, or install step missed |
| `Required tool 'ffmpeg' was not found` | `sudo pacman -S ffmpeg` |
| Context menu missing | re-run `resolve-media install`; check `desktop-file-validate` shows only the known KDE `Type=Service` warnings |
| Watcher not running | `systemctl --user status resolve-media-watch.service`; `journalctl --user -u resolve-media-watch.service` |
| Job failed | see `~/Media/FAILED/<name>.log`, then `resolve-media retry <job-id>` |
| Same file processed twice | duplicate detection keys on device+inode+size+mtime — editing the file legitimately re-queues it |
| Gigantic outputs | normal: DNxHR is 10–50× larger than H.264; the disk-space guard aborts before starting if it won't fit |

---

## License

MIT — see [LICENSE](LICENSE).

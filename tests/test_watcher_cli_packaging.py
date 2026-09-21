"""Watcher stability + CLI + packaging file tests (no ffmpeg needed except CLI)."""
import configparser
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from io import StringIO
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from resolve_media.cli import (
    APP_MENU_TEMPLATE,
    SERVICE_MENU_TEMPLATE,
    SYSTEMD_UNIT_TEMPLATE,
    main,
)
from resolve_media.watcher import Watcher


class TestWatcher(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rm-watch-"))
        (self.tmp / "sub").mkdir()
        self.w = Watcher(self.tmp, settle=3.0)

    def _touch(self, name: str, size: int = 100):
        p = self.tmp / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
        return p

    def test_growing_file_not_ready(self):
        self._touch("vid.mp4", 100)
        t = 1000.0
        self.assertEqual(self.w.collect_ready(now=t), [])
        # Still growing -> timer resets, never ready.
        p = self.tmp / "vid.mp4"
        p.write_bytes(b"x" * 200)
        self.assertEqual(self.w.collect_ready(now=t + 1), [])
        self.assertEqual(self.w.collect_ready(now=t + 10), [])

    def test_stable_file_becomes_ready_once(self):
        self._touch("sub" / "clip.mp4" if False else "clip.mp4", 500)
        t = 2000.0
        self.assertEqual(self.w.collect_ready(now=t), [])
        self.assertEqual(self.w.collect_ready(now=t + 1), [])  # stability clock starts
        ready = self.w.collect_ready(now=t + 1 + 3.0)
        self.assertEqual(len(ready), 1)
        self.assertTrue(str(ready[0]).endswith("clip.mp4"))
        # Never reported twice.
        self.assertEqual(self.w.collect_ready(now=t + 100), [])

    def test_zero_byte_and_hidden_ignored(self):
        (self.tmp / "empty.mp4").write_bytes(b"")
        (self.tmp / ".hidden.mp4").write_bytes(b"x" * 50)
        (self.tmp / "note.txt").write_bytes(b"x" * 50)
        self.assertEqual(self.w.collect_ready(now=3000.0), [])
        self.assertEqual(self.w.collect_ready(now=3010.0), [])

    def test_partial_downloads_never_touched(self):
        for name in ("movie.mp4.part", "clip.crdownload", "dl.tmp", "v.download"):
            (self.tmp / name).write_bytes(b"x" * 500)
        t = 5000.0
        self.w.collect_ready(now=t)
        self.w.collect_ready(now=t + 1)
        self.assertEqual(self.w.collect_ready(now=t + 100), [])

    def test_edited_file_reprocessed(self):
        p = self._touch("vid.mp4", 100)
        t = 6000.0
        self.w.collect_ready(now=t)
        self.w.collect_ready(now=t + 1)
        self.assertEqual(len(self.w.collect_ready(now=t + 1 + 3.0)), 1)
        # Same path, new content -> stability clock restarts, reported again.
        p.write_bytes(b"y" * 200)
        self.assertEqual(self.w.collect_ready(now=t + 50), [])
        self.w.collect_ready(now=t + 51)
        self.assertEqual(len(self.w.collect_ready(now=t + 51 + 3.0)), 1)

    def test_recursive(self):
        self._touch("a/b/c/deep.mp4", 300)
        t = 4000.0
        self.w.collect_ready(now=t)
        self.w.collect_ready(now=t + 1)
        ready = self.w.collect_ready(now=t + 1 + 3.0)
        self.assertEqual(len(ready), 1)


FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")
class TestCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rm-cli-"))
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state")
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp / "config")
        self.src = self.tmp / "phone.mp4"
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", str(self.src)],
            check=True,
        )
        self.edit = self.tmp / "EDIT"

    def _run(self, *args: str) -> tuple[int, str]:
        buf = StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            rc = main(list(args))
        finally:
            sys.stdout = old
        return rc, buf.getvalue()

    def test_check_reports_conversion(self):
        rc, out = self._run("check", str(self.src), "--edit", str(self.edit))
        self.assertEqual(rc, 0)
        self.assertIn("[convert]", out)
        self.assertIn("h264", out)

    def test_check_skips_zip_without_probing(self):
        z = self.tmp / "archive.zip"
        z.write_bytes(b"PK" * 100)
        rc, out = self._run("check", str(z), "--edit", str(self.edit))
        self.assertEqual(rc, 2)
        self.assertIn("[skip]", out)
        self.assertNotIn("[fail]", out)
        # Nothing stashed, nothing recorded.
        self.assertFalse((self.tmp / "FAILED").exists())

    def test_make_ready_produces_mov(self):
        rc, out = self._run("make-ready", str(self.src), "--edit", str(self.edit),
                            "--no-nvdec", "--workers", "1")
        self.assertEqual(rc, 0, out)
        outs = list(self.edit.rglob("*.mov"))
        self.assertEqual(len(outs), 1, out)

    def test_status_lists_job(self):
        self._run("make-ready", str(self.src), "--edit", str(self.edit),
                  "--no-nvdec", "--workers", "1")
        rc, out = self._run("status", "--limit", "5")
        self.assertEqual(rc, 0)
        self.assertIn("phone.mp4", out)

    def test_status_shows_failure_reason(self):
        bad = self.tmp / "broken.mp4"
        bad.write_bytes(b"not media" * 50)
        self._run("make-ready", str(bad), "--edit", str(self.edit),
                  "--failed", str(self.tmp / "FAILED"),
                  "--no-nvdec", "--workers", "1")
        rc, out = self._run("status", "--limit", "5")
        self.assertEqual(rc, 0)
        self.assertIn("[failed]", out)
        self.assertIn("broken.mp4", out)
        # Reason inline: no trip to FAILED/ needed to learn why.
        self.assertGreater(len(out.strip().splitlines()), 1)

    def test_install_writes_files(self):
        home = self.tmp / "home"
        home.mkdir()
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            rc, out = self._run("install")
        finally:
            if old_home is None:
                del os.environ["HOME"]
            else:
                os.environ["HOME"] = old_home
        self.assertEqual(rc, 0, out)
        self.assertTrue((home / ".local/share/kio/servicemenus/resolve-media.desktop").exists())
        self.assertTrue((home / ".config/systemd/user/resolve-media-watch.service").exists())


class TestPackaging(unittest.TestCase):
    def test_desktop_file_valid(self):
        p = REPO / "packaging/kio/servicemenus/resolve-media.desktop"
        self.assertTrue(p.exists())
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        cp.read(p)
        entry = cp["Desktop Entry"]
        self.assertEqual(entry["Type"], "Service")
        # Required keys: a nameless entry crashes Dolphin's menu builder.
        self.assertTrue(entry.get("Name"), "Desktop Entry needs Name")
        self.assertEqual(entry.get("NoDisplay"), "true")
        self.assertIn("video/*", entry["MimeType"])
        self.assertIn("inode/directory", entry["MimeType"])
        self.assertEqual(entry.get("X-KDE-Submenu"), "Resolve Media")
        self.assertEqual(entry.get("X-KDE-Priority"), "TopLevel")
        for action in ("makeReady", "checkCompat"):
            sec = cp[f"Desktop Action {action}"]
            self.assertIn("%F", sec["Exec"], "multi-file selection support")
            self.assertNotIn("shell", sec["Exec"].lower())
        self.assertIn("Make Resolve-ready", cp["Desktop Action makeReady"]["Name"])
        self.assertIn("Check compatibility", cp["Desktop Action checkCompat"]["Name"])
        # CLI template must match the packaged file (modulo binary path).
        packaged = p.read_text()
        rendered = SERVICE_MENU_TEMPLATE.format(bin="resolve-media")
        self.assertEqual(rendered.strip(), packaged.strip())

    def test_app_menu_matches_packaging(self):
        p = REPO / "packaging" / "resolve-media-gui.desktop"
        self.assertTrue(p.exists())
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        cp.read(p)
        entry = cp["Desktop Entry"]
        self.assertEqual(entry["Type"], "Application")
        self.assertTrue(entry.get("Name"))
        self.assertIn("gui", entry["Exec"])
        self.assertEqual(entry.get("Terminal"), "false")
        rendered = APP_MENU_TEMPLATE.format(bin="resolve-media")
        self.assertEqual(rendered.strip(), p.read_text().strip())

    def test_desktop_file_validate_tool(self):
        if not shutil.which("desktop-file-validate"):
            self.skipTest("desktop-file-validate not installed")
        p = REPO / "packaging/kio/servicemenus/resolve-media.desktop"
        r = subprocess.run(["desktop-file-validate", str(p)],
                           capture_output=True, text=True)
        # desktop-file-validate follows the freedesktop spec and does not
        # know KDE service-menu extensions (Type=Service + MimeType/Actions
        # is exactly what https://develop.kde.org/docs/apps/dolphin/service-menus/
        # prescribes). Only fail on anything beyond those known warnings.
        known = ('key "MimeType"', 'key "Actions"')
        other = [l for l in (r.stdout + r.stderr).splitlines()
                 if l.strip() and not any(k in l for k in known)]
        self.assertEqual(other, [])

    def test_systemd_unit_syntax(self):
        p = REPO / "packaging/systemd/resolve-media-watch.service"
        text = p.read_text()
        self.assertIn("[Unit]", text)
        self.assertIn("[Service]", text)
        self.assertIn("[Install]", text)
        self.assertIn("WantedBy=default.target", text)
        for line in text.splitlines():
            if line.startswith("ExecStart="):
                self.assertTrue(line.split("=", 1)[1].startswith("/"),
                                "ExecStart must be absolute")
                self.assertIn("watch", line)
        if shutil.which("systemd-analyze"):
            r = subprocess.run(["systemd-analyze", "verify", str(p)],
                               capture_output=True, text=True)
            # verify may warn about missing binary in test env; only fail on syntax errors
            self.assertNotIn("Failed to", r.stderr.splitlines()[0] if r.stderr else "")


if __name__ == "__main__":
    unittest.main()

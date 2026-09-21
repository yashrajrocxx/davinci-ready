"""GUI tests under offscreen Qt (no display needed)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import PySide6  # noqa: F401
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def _app():
    app = QApplication.instance()
    return app or QApplication([])


@unittest.skipUnless(HAVE_QT, "PySide6 required")
class TestGUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = _app()

    def setUp(self):
        from resolve_media.config import Settings

        self.tmp = Path(tempfile.mkdtemp(prefix="rm-gui-"))
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state")
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp / "config")
        self.cfg = Settings(
            incoming=self.tmp / "IN", edit=self.tmp / "EDIT",
            failed=self.tmp / "FAILED", workers=1, use_nvdec=False,
            ffmpeg_path=FFMPEG or "ffmpeg", ffprobe_path=FFPROBE or "ffprobe",
        )
        self.cfg.ensure_dirs()

    def _mp4(self, name: str) -> Path:
        dst = self.tmp / name
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", str(dst)],
            check=True,
        )
        return dst

    def test_window_lists_media_skips_rest(self):
        from resolve_media.gui import MainWindow

        src = self._mp4("clip.mp4") if FFMPEG else self.tmp / "clip.mp4"
        if not FFMPEG:
            src.touch()
        z = self.tmp / "archive.zip"
        z.write_bytes(b"PK" * 10)
        win = MainWindow(self.cfg)
        try:
            win._add_paths([src, z])
            self.assertEqual(win.tree.topLevelItemCount(), 1)
            self.assertIn("skipped", win.status.text())
        finally:
            win.close()

    def test_settings_roundtrip(self):
        from resolve_media.gui import MainWindow, SettingsDialog

        win = MainWindow(self.cfg)
        try:
            dlg = SettingsDialog(self.cfg, win)
            try:
                dlg.workers.setValue(3)
                dlg.nvdec.setChecked(False)
                dlg._save()
            finally:
                dlg.close()
            self.assertEqual(self.cfg.workers, 3)
            self.assertFalse(self.cfg.use_nvdec)
            from resolve_media.config import Settings as S

            self.assertEqual(S.load().workers, 3)
        finally:
            win.close()

    @unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")
    def test_worker_converts_end_to_end(self):
        from PySide6.QtCore import QEventLoop

        from resolve_media.gui import JobWorker

        src = self._mp4("job.mp4")
        done: list = []
        loop = QEventLoop()
        worker = JobWorker([src], self.cfg, None)
        worker.file_done.connect(done.append)
        worker.all_done.connect(loop.quit)
        QTimer.singleShot(180000, loop.quit)
        worker.start()
        loop.exec()
        worker.wait(5000)
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0].status, "converted", done[0].message)
        self.assertTrue(done[0].output.exists())


if __name__ == "__main__":
    unittest.main()

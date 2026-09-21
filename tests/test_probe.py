"""Phase 1 tests: probe only. Fixtures generated with local ffmpeg (1s, tiny)."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from resolve_media.errors import FFProbeFailedError, MediaNotFoundError
from resolve_media.probe import parse_ratio, probe

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def make_fixture(dst: Path, *, audio: str = "aac", extra_v: list[str] | None = None) -> Path:
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        *(extra_v or []),
        "-c:a", audio, "-shortest", str(dst),
    ]
    subprocess.run(cmd, check=True)
    return dst


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")
class TestProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="resolve-media-probe-"))
        cls.h264_aac = make_fixture(cls.tmp / "phone_like.mp4")
        cls.h264_pcm = make_fixture(cls.tmp / "pcm_audio.mov", audio="pcm_s16le")
        cls.unicode = make_fixture(cls.tmp / "meme (été) 中文.mp4")
        (cls.tmp / "not_media.txt").write_text("just text\n")
        cls.not_media = cls.tmp / "not_media.txt"

    def test_phone_like_streams(self):
        r = probe(self.h264_aac)
        self.assertEqual(r.primary_video.codec_name, "h264")
        self.assertEqual((r.primary_video.width, r.primary_video.height), (320, 240))
        self.assertAlmostEqual(r.primary_video.fps, 30.0, places=1)
        self.assertEqual(r.audio[0].codec_name, "aac")
        self.assertTrue(r.has_video and r.has_audio)
        self.assertIn("h264", r.summary())

    def test_pcm_audio_detected(self):
        r = probe(self.h264_pcm)
        self.assertEqual(r.audio[0].codec_name, "pcm_s16le")

    def test_unicode_filename(self):
        r = probe(self.unicode)
        self.assertTrue(r.has_video)

    def test_missing_file(self):
        with self.assertRaises(MediaNotFoundError):
            probe(self.tmp / "nope.mp4")

    def test_non_media_fails_cleanly(self):
        with self.assertRaises(FFProbeFailedError) as ctx:
            probe(self.not_media)
        self.assertIn("not modified", str(ctx.exception).lower())

    def test_parse_ratio(self):
        self.assertAlmostEqual(parse_ratio("30000/1001"), 29.97, places=2)
        self.assertEqual(parse_ratio("30/1"), 30.0)
        self.assertIsNone(parse_ratio("0/0"))
        self.assertIsNone(parse_ratio(None))
        self.assertIsNone(parse_ratio("garbage"))

    def test_cfr_not_flagged_vfr(self):
        r = probe(self.h264_aac)
        self.assertFalse(r.primary_video.vfr_suspected)


if __name__ == "__main__":
    unittest.main()

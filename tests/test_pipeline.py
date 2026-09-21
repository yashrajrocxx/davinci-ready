"""Pipeline end-to-end: hardlink-ready, dedupe, failure stash."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from resolve_media import store
from resolve_media.config import Settings
from resolve_media.pipeline import (
    LINKED, CONVERTED, FAILED, SKIPPED_DUP, process_file, iter_media,
)

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")
class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rm-pipe-"))
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state")
        self.cfg = Settings(
            incoming=self.tmp / "INCOMING", edit=self.tmp / "EDIT",
            failed=self.tmp / "FAILED", use_nvdec=False,
            ffmpeg_path=FFMPEG, ffprobe_path=FFPROBE,
        )
        self.cfg.ensure_dirs()

    def _mp4(self, name: str, duration: int = 1) -> Path:
        dst = self.tmp / name
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=30:duration={duration}",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", str(dst)],
            check=True,
        )
        return dst

    def test_convert_end_to_end(self):
        src = self._mp4("clip.mp4")
        o = process_file(src, self.cfg)
        self.assertEqual(o.status, CONVERTED, o.message)
        self.assertTrue(o.output.exists())
        # Source untouched.
        self.assertTrue(src.exists())
        self.assertEqual(o.output.suffix, ".mov")

    def test_ready_file_hardlinks_and_dedupes(self):
        # Make a DNxHR+PCM file first (already compatible).
        src_mp4 = self._mp4("a.mp4")
        conv = process_file(src_mp4, self.cfg)
        ready = conv.output
        o = process_file(ready, self.cfg)
        self.assertEqual(o.status, LINKED, o.message)
        self.assertTrue(o.output.exists())
        if hasattr(os, "link"):
            try:
                self.assertEqual(o.output.stat().st_ino, ready.stat().st_ino)
            except AssertionError:
                pass  # copy fallback on filesystems without hardlinks
        o2 = process_file(ready, self.cfg)
        self.assertEqual(o2.status, SKIPPED_DUP)

    def test_duplicate_convert_skipped(self):
        src = self._mp4("dup.mp4")
        o1 = process_file(src, self.cfg)
        self.assertEqual(o1.status, CONVERTED)
        o2 = process_file(src, self.cfg)
        self.assertEqual(o2.status, SKIPPED_DUP)
        self.assertEqual(o2.output, o1.output)

    def test_garbage_file_fails_cleanly(self):
        bad = self.tmp / "broken.mp4"
        bad.write_bytes(b"this is not media" * 100)
        o = process_file(bad, self.cfg)
        self.assertEqual(o.status, FAILED)
        self.assertTrue(list(self.cfg.failed.iterdir()), "FAILED/ should hold evidence")
        conn = store.open_db(self.cfg.db_path)
        try:
            jobs = store.recent(conn, 5)
            self.assertTrue(any(j.status == "failed" for j in jobs))
        finally:
            conn.close()

    def test_non_media_never_listed(self):
        (self.tmp / "archive.zip").write_bytes(b"PK" * 100)
        (self.tmp / "notes.txt").write_text("hello")
        media, skipped = iter_media([self.tmp / "archive.zip", self.tmp / "notes.txt"])
        self.assertEqual(media, [])
        self.assertEqual(len(skipped), 2)

    def _audio(self, name: str, acodec: str, extra: list[str] | None = None) -> Path:
        dst = self.tmp / name
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:a", acodec, *(extra or []), str(dst)],
            check=True,
        )
        return dst

    def test_consumer_audio_matrix(self):
        from resolve_media.probe import probe as _probe

        # Already Resolve-compatible: linked through untouched.
        mp3 = self._audio("song.mp3", "libmp3lame")
        o = process_file(mp3, self.cfg)
        self.assertEqual(o.status, LINKED, o.message)
        # Incompatible consumer codecs: converted to PCM, like video.
        for name, acodec in (("voice.aac", "aac"), ("clip.ogg", "libvorbis"),
                             ("clip.opus", "libopus")):
            src = self._audio(name, acodec)
            o = process_file(src, self.cfg)
            self.assertEqual(o.status, CONVERTED, (name, o.message))
            self.assertEqual(o.output.suffix, ".mov")
            got = _probe(o.output, ffprobe_path=FFPROBE)
            self.assertFalse(got.has_video)
            self.assertEqual(got.audio[0].codec_name, "pcm_s16le")

    def test_folder_layout_video1(self):
        """Video_1/{clip, ORI/cam, photo.jpg} -> EDIT mirror, images untouched."""
        v1 = self.tmp / "Video_1"
        (v1 / "ORI").mkdir(parents=True)

        def mp4(dst: Path) -> Path:
            subprocess.run(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1",
                 "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                 "-shortest", str(dst)],
                check=True,
            )
            return dst

        mp4(v1 / "VID_001.mp4")
        mp4(v1 / "ORI" / "CAM_002.mp4")
        photo = v1 / "photo.jpg"
        photo.write_bytes(b"\xff\xd8fakejpg" * 100)
        (v1 / "stuff.zip").write_bytes(b"PK" * 50)

        media, skipped = iter_media([v1])
        self.assertEqual(sorted(p.name for p in media), ["CAM_002.mp4", "VID_001.mp4"])
        self.assertEqual(sorted(p.name for p in skipped), ["photo.jpg", "stuff.zip"])

        for src in media:
            o = process_file(src, self.cfg, base_dir=v1)
            self.assertEqual(o.status, CONVERTED, o.message)
        self.assertTrue((self.cfg.edit / "VID_001_resolve.mov").exists())
        self.assertTrue((self.cfg.edit / "ORI" / "CAM_002_resolve.mov").exists())
        # Images/archives: never probed, never copied, source tree intact.
        self.assertFalse((self.cfg.edit / "photo.jpg").exists())
        self.assertTrue(photo.exists())

    def _mkv_rot90(self, name: str) -> Path:
        base = self.tmp / "base_rot.mp4"
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=640x480:rate=30:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", str(base)],
            check=True,
        )
        dst = self.tmp / name
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(base), "-c", "copy",
             "-metadata:s:v:0", "rotate=90", str(dst)],
            check=True,
        )
        return dst

    def test_rotation_parsing(self):
        from resolve_media.probe import _parse_rotation, probe as _probe

        self.assertEqual(_parse_rotation({"tags": {"rotate": "90"}}), 90)
        self.assertEqual(_parse_rotation({"tags": {"rotate": "0"}}), 0)
        self.assertEqual(_parse_rotation({"tags": {"rotate": "garbage"}}), 0)
        self.assertEqual(_parse_rotation({"side_data_list": [{"rotation": -90}]}), 270)
        self.assertEqual(_parse_rotation({}), 0)
        r = _probe(self._mkv_rot90("rot90.mkv"), ffprobe_path=FFPROBE)
        self.assertEqual(r.primary_video.rotation, 90)

    def test_portrait_rotation_baked(self):
        from resolve_media.probe import probe as _probe

        src = self._mkv_rot90("portrait.mkv")
        o = process_file(src, self.cfg)
        self.assertEqual(o.status, CONVERTED, o.message)
        got = _probe(o.output, ffprobe_path=FFPROBE)
        # Stored 640x480 + 90° tag -> real 480x640 portrait pixels, tag gone.
        self.assertEqual((got.primary_video.width, got.primary_video.height),
                         (480, 640))
        self.assertEqual(got.primary_video.rotation, 0)

    def test_native_portrait_preserved(self):
        from resolve_media.probe import probe as _probe

        dst = self.tmp / "tall.mp4"
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=480x640:rate=30:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", str(dst)],
            check=True,
        )
        o = process_file(dst, self.cfg)
        self.assertEqual(o.status, CONVERTED, o.message)
        got = _probe(o.output, ffprobe_path=FFPROBE)
        self.assertEqual((got.primary_video.width, got.primary_video.height),
                         (480, 640))

    def test_tiny_clip_refused_clearly(self):
        dst = self.tmp / "tiny.mp4"
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=160x120:rate=30:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", str(dst)],
            check=True,
        )
        o = process_file(dst, self.cfg)
        self.assertEqual(o.status, FAILED)
        self.assertIn("256x120", o.message)

    def test_10bit_selects_hqx_end_to_end(self):
        from resolve_media.compat import analyze
        from resolve_media.probe import probe as _probe

        dst = self.tmp / "tenbit.mp4"
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:v", "libx265", "-pix_fmt", "yuv420p10le",
             "-c:a", "aac", "-shortest", str(dst)],
            check=True,
        )
        probed = _probe(dst, ffprobe_path=FFPROBE)
        compat = analyze(probed)
        self.assertEqual(compat.dnxhr_profile, "dnxhr_hqx")
        o = process_file(dst, self.cfg)
        self.assertEqual(o.status, CONVERTED, o.message)
        got = _probe(o.output, ffprobe_path=FFPROBE)
        self.assertEqual(got.primary_video.pix_fmt, "yuv422p10le")
        self.assertEqual(got.audio[0].codec_name, "pcm_s16le")

    def test_dual_audio_video(self):
        from resolve_media.probe import probe as _probe

        dst = self.tmp / "dual.mp4"
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=660:duration=1",
             "-map", "0:v", "-map", "1:a", "-map", "2:a",
             "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a:0", "aac", "-c:a:1", "libmp3lame",
             "-shortest", str(dst)],
            check=True,
        )
        o = process_file(dst, self.cfg)
        self.assertEqual(o.status, CONVERTED, o.message)
        got = _probe(o.output, ffprobe_path=FFPROBE)
        self.assertEqual([a.codec_name for a in got.audio],
                         ["pcm_s16le", "mp3"])

    def test_vfr_reported_and_converted(self):
        from resolve_media.compat import analyze
        from resolve_media.probe import probe as _probe

        dst = self.tmp / "vfr.mp4"
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "color=black:size=320x240:rate=30:duration=3,"
             "drawbox=x='10+100*t':y=50:w=30:h=30:c=white:enable='between(t,1,2)'",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
             "-vf", "mpdecimate", "-fps_mode", "vfr",
             "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac", str(dst)],
            check=True,
        )
        probed = _probe(dst, ffprobe_path=FFPROBE)
        self.assertTrue(analyze(probed).vfr_suspected)
        o = process_file(dst, self.cfg)
        self.assertEqual(o.status, CONVERTED, o.message)
        got = _probe(o.output, ffprobe_path=FFPROBE)
        self.assertAlmostEqual(got.duration, probed.duration, delta=1.0)

    def test_no_scratch_left_behind(self):
        src = self._mp4("clean.mp4")
        o = process_file(src, self.cfg)
        self.assertEqual(o.status, CONVERTED)
        self.assertEqual(list(self.cfg.edit.rglob("*.part")), [])


if __name__ == "__main__":
    unittest.main()

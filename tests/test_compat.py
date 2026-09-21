"""Compat engine unit tests: synthetic ProbeResults, no ffmpeg needed."""
import unittest
from pathlib import Path

from resolve_media.compat import (
    AUDIO_TARGET,
    CONVERT,
    READY,
    UNSUPPORTED,
    analyze,
)
from resolve_media.probe import AudioStream, OtherStream, ProbeResult, VideoStream


def _result(video=(), audio=(), other=()):
    return ProbeResult(
        path=Path("x.mp4"), format_name="mp4", duration=10.0,
        size=1000, bit_rate=800,
        video=tuple(video), audio=tuple(audio), other=tuple(other),
    )


def _v(codec, **kw):
    d = dict(index=0, codec_name=codec, width=1920, height=1080,
             pix_fmt="yuv420p", avg_frame_rate="30/1", r_frame_rate="30/1")
    d.update(kw)
    return VideoStream(**d)


def _a(codec, **kw):
    d = dict(index=1, codec_name=codec, sample_rate=48000, channels=2)
    d.update(kw)
    return AudioStream(**d)


class TestCompat(unittest.TestCase):
    def test_phone_footage_converts_both(self):
        c = analyze(_result([_v("h264")], [_a("aac")]))
        self.assertEqual(c.status, CONVERT)
        self.assertEqual(c.video[0].action, "transcode")
        self.assertEqual(c.audio[0].action, "transcode")
        self.assertEqual((c.dnxhr_profile, c.dnxhr_pix_fmt), ("dnxhr_hq", "yuv422p"))

    def test_hevc_aac_converts_both(self):
        c = analyze(_result([_v("hevc")], [_a("aac")]))
        self.assertEqual(c.status, CONVERT)

    def test_audio_only_fix_copies_video(self):
        c = analyze(_result([_v("h264")], [_a("pcm_s16le")]))
        self.assertEqual(c.status, CONVERT)
        self.assertEqual(c.video[0].action, "transcode")
        self.assertEqual(c.audio[0].action, "copy")

    def test_video_only_fix_copies_audio(self):
        c = analyze(_result([_v("dnxhd")], [_a("aac")]))
        self.assertEqual(c.status, CONVERT)
        self.assertEqual(c.video[0].action, "copy")
        self.assertEqual(c.audio[0].action, "transcode")
        self.assertEqual(c.audio[0].target, AUDIO_TARGET)
        self.assertIsNone(c.dnxhr_profile)  # no video transcode -> no profile

    def test_ready_files_pass_through(self):
        for v, a in (("dnxhd", "pcm_s16le"), ("prores", "flac"),
                     ("dnxhd", "mp3"), ("prores", "alac")):
            c = analyze(_result([_v(v)], [_a(a)]))
            self.assertEqual(c.status, READY, (v, a))

    def test_10bit_selects_hqx(self):
        c = analyze(_result(
            [_v("hevc", pix_fmt="yuv420p10le", bits_per_raw_sample=10)],
            [_a("aac")]))
        self.assertEqual((c.dnxhr_profile, c.dnxhr_pix_fmt),
                         ("dnxhr_hqx", "yuv422p10le"))

    def test_all_audio_tracks_preserved(self):
        c = analyze(_result([_v("dnxhd")],
                            [_a("aac"), _a("ac3", index=2), _a("mp3", index=3)]))
        self.assertEqual([d.action for d in c.audio],
                         ["transcode", "transcode", "copy"])

    def test_subtitles_dropped(self):
        c = analyze(_result([_v("h264")], [_a("aac")],
                            [OtherStream(2, "subtitle", "subrip")]))
        self.assertEqual(c.dropped[0].action, "drop")
        self.assertEqual(c.status, CONVERT)

    def test_no_streams_unsupported(self):
        self.assertEqual(analyze(_result()).status, UNSUPPORTED)

    def test_audio_only_file(self):
        c = analyze(_result([], [_a("aac")]))
        self.assertEqual(c.status, CONVERT)
        c2 = analyze(_result([], [_a("flac")]))
        self.assertEqual(c2.status, READY)

    def test_vfr_reported(self):
        c = analyze(_result([_v("h264", avg_frame_rate="29/1", r_frame_rate="30/1")],
                            [_a("aac")]))
        self.assertTrue(c.vfr_suspected)
        self.assertIn("VFR", c.user_summary())


if __name__ == "__main__":
    unittest.main()

"""Plan tests: naming, collisions, folder mirroring."""
import tempfile
import unittest
from pathlib import Path

from resolve_media.compat import analyze
from resolve_media.plan import plan_for_source, reserve_unique
from resolve_media.probe import AudioStream, ProbeResult, VideoStream


def _result(path: Path, vcodec="h264", acodec="aac"):
    return ProbeResult(
        path=path, format_name="mp4", duration=5.0, size=100, bit_rate=160,
        video=(VideoStream(0, vcodec, width=640, height=480, pix_fmt="yuv420p",
                           avg_frame_rate="30/1", r_frame_rate="30/1"),),
        audio=(AudioStream(1, acodec, sample_rate=44100, channels=2),),
    )


class TestPlan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rm-plan-"))
        self.edit = self.tmp / "EDIT"
        self.edit.mkdir()

    def test_convert_gets_resolve_suffix_mov(self):
        src = self.tmp / "clip.mp4"
        src.touch()
        r = _result(src)
        plan = plan_for_source(r, analyze(r), edit_root=self.edit)
        self.assertEqual(plan.output, self.edit / "clip_resolve.mov")
        self.assertFalse(plan.is_passthrough)

    def test_ready_keeps_filename(self):
        src = self.tmp / "good.mov"
        src.touch()
        r = _result(src, "dnxhd", "pcm_s16le")
        plan = plan_for_source(r, analyze(r), edit_root=self.edit)
        self.assertEqual(plan.output, self.edit / "good.mov")
        self.assertTrue(plan.is_passthrough)

    def test_collision_increments(self):
        (self.edit / "clip_resolve.mov").touch()
        (self.edit / "clip_resolve_1.mov").touch()
        self.assertEqual(reserve_unique(self.edit / "clip_resolve.mov"),
                         self.edit / "clip_resolve_2.mov")

    def test_mirror_preserves_tree(self):
        incoming = self.tmp / "INCOMING"
        src = incoming / "phone" / "trip" / "VID_001.mp4"
        src.parent.mkdir(parents=True)
        src.touch()
        r = _result(src)
        plan = plan_for_source(r, analyze(r), edit_root=self.edit, base_dir=incoming)
        self.assertEqual(plan.output, self.edit / "phone" / "trip" / "VID_001_resolve.mov")


if __name__ == "__main__":
    unittest.main()

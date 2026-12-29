"""Exercise preview decoding and cleanup without opening an audio device."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import letssing as core
import preview
from test_letssing import parse_duet, parse_sample


@unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
class PreviewTests(unittest.TestCase):
    def test_clip_timing_lyrics_and_bonus(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            audio = pack / "Songs/audio/Test.ogg"
            chart = pack / "Songs/vxla/Test.vxla"
            audio.parent.mkdir(parents=True)
            chart.parent.mkdir()
            core.run([core.require_ffmpeg(), "-f", "lavfi", "-i", "anullsrc=d=34",
                      "-c:a", "libvorbis", str(audio)])
            song = parse_sample()
            song["notes"].append(dict(song["notes"][-1], start=238, length=8, text=" End"))
            chart.write_text(core.build_vxla(song, core.make_clock(song["tags"]), 34, "en", True),
                             encoding="utf-8")
            result = preview.describe(pack, "Test")
            self.assertEqual(result["offset"], 1000)
            notes = result["notes"]
            self.assertEqual([n["text"] for n in notes[:5]], ["Hel", "lo ", "world", "", "Bye "])
            self.assertEqual(notes[2], {"start": 1000, "end": 2000, "pitch": 64, "text": "world",
                                        "player": 1, "line": 0, "bonus": True})
            self.assertEqual(notes[-1]["line"], 1)
            self.assertEqual(notes[-1]["end"], 30000)
            custom = preview.describe(pack, "Test", 1.75)["notes"]
            self.assertEqual((custom[0]["text"], custom[0]["start"], custom[0]["end"]), ("lo ", 0, 250))
            with patch.object(core, "probe_duration", return_value=6):
                short = preview.describe(pack, "Test")
                self.assertEqual(short["offset"], 0)
                self.assertEqual(len(short["notes"]), 5)

    def test_duet_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            chart = pack / "Songs/vxla_feat/Test_feat.vxla"
            chart.parent.mkdir(parents=True)
            song = parse_duet()
            song["notes"][2]["start"] = 2
            chart.write_text(core.build_vxla(song, core.make_clock(song["tags"]), 8, "en", True,
                                            feat=True), encoding="utf-8")
            notes = preview.describe(pack, "Test", 0)["notes"]
            self.assertEqual([(n["player"], n["text"]) for n in notes],
                             [(1, "One "), (2, "Two "), (1, "sings"), (2, "answers")])

    def test_video_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "sequence.png"
            # PNG sequences work even with the bundled decode-only MP4 toolchain.
            core.run([core.require_ffmpeg(), "-f", "lavfi", "-i", "color=c=blue:s=160x90",
                      "-frames:v", "1", "-pix_fmt", "rgb24", str(source)])
            source.write_bytes(source.read_bytes() * 10)
            self.assertEqual(preview.frames(source, folder, 0), 5)
            for i in range(1, 6):
                self.assertEqual((folder / f"f{i}.rgba").stat().st_size, 384 * 216 * 4)

    def test_replay_and_stop(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(preview, "winsound") as sound:
            source = Path(tmp) / "silence.ogg"
            core.run([core.require_ffmpeg(), "-f", "lavfi", "-i", "anullsrc=d=0.25",
                      "-c:a", "libvorbis", str(source)])
            self.addCleanup(preview.stop)
            self.assertAlmostEqual(preview.play(source), .25, delta=.01)
            first = Path(sound.PlaySound.call_args.args[0])
            self.assertTrue(first.is_file())
            preview.play(source)
            self.assertFalse(first.exists())
            second = Path(sound.PlaySound.call_args.args[0])
            preview.stop()
            preview.stop()
            self.assertFalse(second.exists())
            sound.PlaySound.assert_called_with(None, 0)


if __name__ == "__main__":
    unittest.main()

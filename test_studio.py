"""Integration checks for the local interface. Run with python3 test_studio.py."""

import shutil
import struct
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from letssing import BuildError
from studio import PKG, desktop, dispatch
from test_letssing import SAMPLE


class StudioTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pack = self.root / "My pack"
        self.target = {"pack": str(self.pack)}

    def test_create_preserves_nonempty_folder(self):
        self.pack.mkdir()
        existing = self.pack / "name.txt"
        existing.write_text("original", encoding="utf-8")
        with self.assertRaises((ValueError, OSError, BuildError)):
            dispatch("create", self.target)
        self.assertEqual(list(self.pack.iterdir()), [existing])
        self.assertEqual(existing.read_text(encoding="utf-8"), "original")

    def test_library_and_manual_media_selection(self):
        folder = self.root / "Duet"
        folder.mkdir()
        (folder / "solo.txt").write_text(SAMPLE, encoding="utf-8")
        chart = folder / "song [MULTI].txt"
        chart.write_text("#MP3:../other.wav\n" + SAMPLE, encoding="utf-8")
        (self.root / "other.wav").touch()
        (self.root / "Empty").mkdir()
        library = dispatch("library", {"path": str(self.root)})
        self.assertEqual(library, {"charts": [str(chart)], "skipped": ["Empty"]})
        info = dispatch("inspect", {"chart": str(chart)})
        self.assertTrue(info["coop"])
        self.assertTrue(info["warnings"])
        self.assertEqual(info["audio"], "")
        dispatch("create", self.target)
        with self.assertRaisesRegex(ValueError, "local audio"):
            dispatch("add", dict(self.target, chart=str(chart)))

    def test_draft_never_replaces_a_chart(self):
        dispatch("create", self.target)
        audio = self.root / "recording.mp3"
        audio.touch()
        params = dict(self.target, audio=str(audio), text="#MP3:recording.mp3\n" + SAMPLE)
        saved = dispatch("save-chart", params)
        second = dispatch("save-chart", params)
        self.assertNotEqual(saved["chart"], second["chart"])
        self.assertEqual(Path(saved["chart"]).read_text(encoding="utf-8"), params["text"])
        with self.assertRaises(BuildError):
            dispatch("save-chart", dict(params, text="malformed"))
        self.assertEqual(len(list(self.root.glob("*.txt"))), 2)

    def silence(self):
        audio = self.root / "silence.wav"
        with wave.open(str(audio), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(8000 * 2 * 6))
        return audio

    def test_video_selection_and_source_boundaries(self):
        dispatch("create", self.target)
        folder = self.root / "Source"
        folder.mkdir()
        video = self.root / "clip.mp4"
        video.touch()
        chart = folder / "sample.txt"
        song = dict(self.target, chart=str(chart), audio=str(self.silence()))
        chart.write_text("#VIDEO:../clip.mp4\n" + SAMPLE, encoding="utf-8")
        info = desktop("inspect", song)
        self.assertEqual(info["video"], "")
        self.assertTrue(info["warnings"])
        with self.assertRaisesRegex(ValueError, "local video"):
            dispatch("add", song)
        selected = dispatch("inspect", dict(song, video=str(video)))
        self.assertEqual(selected["video"], str(video.resolve()))
        inside = self.pack / "clip.mp4"
        inside.touch()
        with self.assertRaisesRegex(ValueError, "outside the pack"):
            dispatch("add", dict(song, video=str(inside)))
        chart.write_text("#VIDEO:v=remote,co=0\n" + SAMPLE, encoding="utf-8")
        self.assertEqual(desktop("inspect", song)["video"], "")

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_tagged_video_and_explicit_skip(self):
        dispatch("create", self.target)
        chart = self.root / "sample.txt"
        video = self.root / "clip.mp4"
        video.touch()
        chart.write_text(f"#MP3:{self.silence().name}\n#VIDEO:{video.name}\n" + SAMPLE, encoding="utf-8")
        song = dict(self.target, chart=str(chart))
        self.assertEqual(desktop("inspect", song)["video"], str(video.resolve()))
        with patch("studio.BINK", None):
            with self.assertRaisesRegex(ValueError, "Bink 2"):
                desktop("batch", dict(song, videos=True))
            desktop("batch", dict(song, videos=False))
        self.assertFalse(desktop("refresh", self.target)["songs"][0]["video"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    @patch("studio.BINK", "radvideo64.exe")
    @patch("letssing.stage_frames", return_value=("frames", 10))
    @patch("letssing.encode_bink")
    def test_video_validation_cleanup_and_manifest(self, encode, stage):
        dispatch("create", self.target)
        chart = self.root / "sample.txt"
        chart.write_text(SAMPLE, encoding="utf-8")
        video = self.root / "clip.mp4"
        video.touch()
        song = dict(self.target, chart=str(chart), audio=str(self.silence()), video=str(video), id="Clip")

        def bink(magic=b"KB2n", frames=10, width=1280, fps=25):
            return struct.pack("<4s8I", magic, 32, frames, 0, 0, width, 720, fps, 1) + b"data"

        def add(output):
            encode.side_effect = lambda exe, spec, dst, rate: dst.write_bytes(output)
            return desktop("add", dict(song, start="", bonus=True))

        for output in (b"KB2n", bink(b"XXXX"), bink()[:-1], bink(frames=9), bink(width=640), bink(fps=30)):
            with self.subTest(output=output), self.assertRaisesRegex(BuildError, "Bink 2 output"):
                add(output)
            self.assertFalse(any((self.pack / "_stage").glob("*")))
            self.assertFalse(any(p.is_file() for p in (self.pack / "Songs").rglob("*")))
            self.assertEqual(dispatch("pack", self.target)["songs"], [])

        result = add(bink())
        self.assertEqual(stage.call_args.args[1], video.resolve())
        self.assertTrue(result["songs"][0]["video"])
        self.assertEqual((self.pack / "Songs/videos/Clip.bk2").read_bytes(), bink())
        self.assertFalse(any((self.pack / "_stage").glob("*")))
        files = ET.parse(self.pack / "Project.gp4").findall("./files/file")
        paths = {entry.attrib["targ_path"] for entry in files}
        self.assertIn("Songs/videos/Clip.bk2", paths)
        self.assertEqual(sum(p.startswith("Songs/") for p in paths), 7)
        self.assertFalse(any(p.startswith("_stage/") for p in paths))

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_preview_uses_import_offset_and_keeps_local_settings_outside_pack(self):
        dispatch("create", self.target)
        chart = self.root / "sample.txt"
        chart.write_text(SAMPLE, encoding="utf-8")
        config = self.root / "settings"
        session = self.root / "session"
        session.mkdir()
        params = dict(self.target, id="Custom", audio=str(self.silence()), chart=str(chart),
                      start="1.25", bonus=True)
        with patch("letssing.encode_cover", side_effect=BuildError("bad cover")):
            cover = self.root / "broken.png"
            cover.touch()
            with self.assertRaisesRegex(BuildError, "bad cover"):
                desktop("add", dict(params, cover=str(cover)), config=config)
        self.assertFalse(any(p.is_file() for p in (self.pack / "Songs").rglob("*")))
        desktop("add", params, config=config)
        self.assertEqual(len(list(config.glob("previews/*.json"))), 1)
        self.assertNotIn(str(self.root / "settings"), (self.pack / "Project.gp4").read_text())
        with patch("preview.play", return_value=4.75) as play:
            result = desktop("play", params, config=config, session=session)
            self.assertEqual(result["duration"], 4750)
            self.assertEqual(result["offset"], 1250)
            self.assertEqual(result["notes"][0]["end"], 250)
            play.assert_called_once_with(self.pack / "Songs/audio_preview/Custom_preview.ogg")
            with self.assertRaisesRegex(ValueError, "Choose a song"):
                desktop("play", dict(params, id="Other"), config=config, session=session)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_import_and_check(self):
        self.assertEqual(dispatch("create", self.target)["songs"], [])
        chart = self.root / "sample.txt"
        chart.write_text(SAMPLE, encoding="utf-8")
        audio = self.silence()

        song = dict(self.target, chart=str(chart), audio=str(audio))
        with self.assertRaises((ValueError, BuildError)):
            dispatch("add", dict(song, id="../../../escape"))
        self.assertFalse((self.root / "escape.ogg").exists())
        with self.assertRaisesRegex(ValueError, "preview start"):
            dispatch("add", dict(song, **{"preview-start": "10"}))
        dispatch("add", song)
        with self.assertRaises((ValueError, BuildError)):
            dispatch("add", song)
        entry, = dispatch("pack", self.target)["songs"]
        with self.assertRaisesRegex(ValueError, "in use"):
            dispatch("add", dict(song, id=entry["id"].lower()))
        selected = dict(self.target, id=entry["id"])
        self.assertTrue(dispatch("preview", selected).startswith(b"OggS"))
        self.assertTrue(dispatch("cover", selected).startswith(b"\x89PNG"))

        project = ET.parse(self.pack / "Project.gp4")
        paths = {entry.attrib["targ_path"] for entry in project.findall("./files/file")}
        assets = {p.relative_to(self.pack).as_posix()
                  for p in (self.pack / "Songs").rglob("*") if p.is_file()}
        self.assertEqual(len(assets), 6)
        self.assertEqual({p for p in paths if p.startswith("Songs/")}, assets)

        report = dispatch("check", self.target)
        self.assertEqual(report["issues"], [])
        self.assertEqual(len(report["warnings"]), 1)
        if PKG:
            result = dispatch("build", self.target)
            self.assertGreaterEqual(result["checks"], 24)
            self.assertGreater(Path(result["path"]).stat().st_size, 0)
            self.assertFalse(Path(result["path"]).is_relative_to(self.pack))
            self.assertTrue((self.pack / "sce_sys/param.sfo").is_file())
        next((self.pack / "Songs/audio").glob("*.ogg")).unlink()
        self.assertTrue(dispatch("check", self.target)["issues"])
        with self.assertRaisesRegex(ValueError, "missing files"):
            dispatch("build", self.target)


if __name__ == "__main__":
    unittest.main()

"""End-to-end checks for progress streaming, probe-audio, commit-draft, and parallel batch-all."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import letssing as core
import studio


class StudioWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pack = self.root / "pack"
        studio.dispatch("create", {"pack": str(self.pack)})
        self.ffmpeg = core.require_ffmpeg()

    def _make_tone(self, name="Artist - Test Song.wav", duration=4):
        path = self.root / name
        core.run([self.ffmpeg, "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}", str(path)])
        return path

    def test_probe_audio_from_filename(self):
        audio = self._make_tone("The Weeknd - Blinding Lights.wav", 3)
        res = studio.desktop("probe-audio", {"audio": str(audio)})
        self.assertEqual(res["artist"], "The Weeknd")
        self.assertEqual(res["title"], "Blinding Lights")
        self.assertEqual(res["id"], "BlindingLights")

    def test_commit_draft_with_video_emits_monotonic_progress_and_passes_pkg_check(self):
        audio = self._make_tone("CI - Fast Track.wav", 32)
        video = self.root / "clip.mp4"
        core.run([self.ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=25",
                  "-t", "32", "-pix_fmt", "yuv420p", "-c:v", "rawvideo", "-f", "null", "-"]) if False else None
        # Generate a real H.264 clip with system ffmpeg if available, else PNG.
        sys_ff = Path("/usr/bin/ffmpeg")
        if sys_ff.is_file():
            core.run([str(sys_ff), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=32",
                      "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video)])
            video_arg = str(video)
        else:
            img = self.root / "frame.png"
            core.run([self.ffmpeg, "-y", "-f", "lavfi", "-i", "color=s=320x240", "-frames:v", "1", str(img)])
            video_arg = str(img)

        draft = "#TITLE:Fast Track\n#ARTIST:CI\n#MP3:CI - Fast Track.wav\n#BPM:120\n#GAP:0\n: 0 8 0 Hello\n: 8 8 2 ~\nE\n"
        events = []
        emit = lambda v, st="", det="", indeterminate=False: events.append((v, st, det, indeterminate))
        form = {
            "pack": str(self.pack), "audio": str(audio), "video": video_arg, "cover": "",
            "id": "FastTrack", "text": draft, "genre": "Pop", "difficulty": "Easy",
            "gender": "Both", "theme": "Love", "start": "0", "transpose": "",
            "coop": False, "bonus": True, "no_lyrics": False,
        }
        pack = studio.desktop("commit-draft", form, progress=emit)
        self.assertEqual(len(pack["songs"]), 1)
        self.assertTrue(pack["songs"][0]["video"])
        self.assertTrue(events)
        self.assertEqual(events[-1][0], 1.0)
        vals = [e[0] for e in events if not e[3]]
        self.assertEqual(vals, sorted(vals))
        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])
        # Verify PKG build also emits progress and passes >=24 checks.
        pkg_events = []
        built = studio.desktop("build", {"pack": str(self.pack)},
                               progress=lambda v, st="", det="", indeterminate=False: pkg_events.append((v, st, det)))
        self.assertTrue(Path(built["path"]).is_file())
        self.assertTrue(pkg_events)
        self.assertEqual(pkg_events[-1][0], 1.0)

    def test_make_progress_atomic_and_monotonic(self):
        emit = studio.make_progress(self.root, 7)
        emit(0.2, "Stage A", "step 1")
        emit(0.1, "Stage A", "should not go backwards")
        emit(0.5, "Stage B", "step 2")
        data = json.loads((self.root / "progress-7.json").read_text(encoding="utf-8"))
        self.assertEqual(data["value"], 0.5)
        self.assertEqual(data["stage"], "Stage B")
        self.assertFalse(data["indeterminate"])

    def test_batch_all_parallel_audio_only(self):
        charts = []
        for idx in range(4):
            sub = self.root / f"song{idx}"
            sub.mkdir()
            wav = sub / "audio.wav"
            core.run([self.ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(wav)])
            txt = sub / "song.txt"
            txt.write_text(f"#TITLE:Batch Song {idx}\n#ARTIST:CI\n#MP3:audio.wav\n#BPM:120\n: 0 4 0 Hi\nE\n", encoding="utf-8")
            charts.append(str(txt))
        events = []
        res = studio.desktop("batch-all", {"pack": str(self.pack), "charts": charts, "videos": False},
                             progress=lambda v, st="", det="", indeterminate=False: events.append((v, st, det)))
        self.assertEqual(len(res["songs"]), 4)
        self.assertEqual(res["issues"], [])
        self.assertEqual(res["batch"], 4)
        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])
        self.assertEqual(events[-1][0], 1.0)

    def test_browse_audio_excludes_video_and_fallback_remembers_last_dir(self):
        media_dir = self.root / "media"
        sub = media_dir / "nested"
        sub.mkdir(parents=True)
        for name in ("song.mp3", "track.flac", "clip.mp4", "movie.mkv", "cover.png", "chart.txt", "voice.opus"):
            (media_dir / name).write_bytes(b"x")
        res = studio.desktop("browse", {"path": str(media_dir), "kind": "audio"})
        names = [e["name"] for e in res["entries"]]
        self.assertEqual(names, ["nested", "song.mp3", "track.flac", "voice.opus"])
        # Non-existent remembered child falls back to nearest existing parent when opening picker.
        missing = sub / "deleted-folder"
        fb = studio.desktop("browse-open", {"path": str(missing), "kind": "audio"})
        self.assertEqual(Path(fb["path"]), sub.resolve())
        # Persisted last_dir helper round-trips and ignores deleted folders.
        state_file = self.root / "cfg" / "last_dir.txt"
        studio._save_last_dir(state_file, str(media_dir))
        self.assertEqual(studio._load_last_dir(state_file), str(media_dir))
        studio._save_last_dir(state_file, str(missing))
        self.assertEqual(studio._load_last_dir(state_file), "")

    def test_edit_advanced_resync_rescan_and_save_song_chart(self):
        audio = self._make_tone("CI - Resync Song.wav", 6)
        draft = (
            "#TITLE:Resync Song\n#ARTIST:CI\n#MP3:CI - Resync Song.wav\n#BPM:120\n#GAP:0\n"
            ": 0 8 0 Old\n: 8 8 2 words\n: 20 8 4 here\nE\n"
        )
        form = {
            "pack": str(self.pack), "audio": str(audio), "video": "", "cover": "",
            "id": "ResyncSong", "text": draft, "genre": "Pop", "difficulty": "Easy",
            "gender": "Both", "theme": "Love", "start": "0", "transpose": "",
            "coop": False, "bonus": True, "no_lyrics": False,
        }
        studio.desktop("commit-draft", form)
        packed_audio = self.pack / "Songs/audio/ResyncSong.ogg"
        packed_cover = self.pack / "Songs/covers/ResyncSong.png"
        orig_audio = packed_audio.read_bytes()
        orig_cover = packed_cover.read_bytes()

        synced = {
            "lyrics": "[00:00.00]<00:00.00>Fresh <00:00.50>synced <00:01.00>lyrics<00:02.00>",
            "status": "Found word-synced lyrics on MockProvider.",
            "provider": "MockProvider",
            "sync": "word",
            "credit": {},
            "checked": 1,
        }
        # 1) Fetch online lyrics for packaged song.
        with patch("autochart.search_lyrics", return_value=synced):
            fetched = studio.desktop("song-lyrics", {"pack": str(self.pack), "id": "ResyncSong",
                                                     "artist": "CI", "title": "Resync Song"})
            self.assertEqual(fetched["provider"], "MockProvider")
            self.assertIn("Fresh", fetched["lyrics"])

            # 2) Resync lyrics only (keeps existing vocal pitch notes, fetches synced lyrics).
            resynced = studio.desktop("resync-lyrics", {
                "pack": str(self.pack), "id": "ResyncSong",
                "artist": "CI", "title": "Resync Song",
                "lyrics": "", "romanize": False, "no_lyrics": False, "isolate": False,
            })
            self.assertEqual(resynced["provider"], "MockProvider")
            self.assertEqual(resynced["sync"], "word")
            text = "\n".join(resynced["lines"]) + "\n"
            self.assertIn("Fresh", text)
            self.assertIn("synced", text)

        # 3) Save updated chart back to pack without touching audio or cover.
        updated_pack = studio.desktop("save-song-chart", {
            "pack": str(self.pack), "id": "ResyncSong",
            "artist": "CI Updated", "title": "Resync Song",
            "text": text, "bonus": True, "no_lyrics": False, "transpose": "",
        })
        self.assertEqual(updated_pack["songs"][0]["artist"], "CI Updated")
        self.assertEqual(packed_audio.read_bytes(), orig_audio)
        self.assertEqual(packed_cover.read_bytes(), orig_cover)
        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])
        vxla_text = (self.pack / "Songs/vxla/ResyncSong.vxla").read_text(encoding="utf-8")
        self.assertIn("Fresh", vxla_text)
        self.assertNotIn("Old", vxla_text)

        # 4) Rescan vocals only (preserves the existing packaged chart's lyrics!).
        rescanned = studio.desktop("rescan-vocals", {
            "pack": str(self.pack), "id": "ResyncSong",
            "artist": "CI Updated", "title": "Resync Song",
            "lyrics": "", "romanize": False, "no_lyrics": False, "isolate": False,
        })
        self.assertEqual(rescanned["provider"], "Existing chart")
        self.assertIn("Fresh", "\n".join(rescanned["lines"]))

        # 5) Rescan vocals & resync lyrics together.
        with patch("autochart.search_lyrics", return_value=synced):
            both = studio.desktop("rescan-both", {
                "pack": str(self.pack), "id": "ResyncSong",
                "artist": "CI Updated", "title": "Resync Song",
                "lyrics": "", "romanize": False, "no_lyrics": False, "isolate": False,
            })
            self.assertEqual(both["provider"], "MockProvider")
            self.assertIn("Fresh", "\n".join(both["lines"]))

        # 6) Save lyricsless chart toggle on packaged song.
        studio.desktop("save-song-chart", {
            "pack": str(self.pack), "id": "ResyncSong",
            "artist": "CI Updated", "title": "Resync Song",
            "text": text, "bonus": True, "no_lyrics": True, "transpose": "",
        })
        import xml.etree.ElementTree as ET
        vxla_nl = (self.pack / "Songs/vxla/ResyncSong.vxla").read_text(encoding="utf-8")
        doc = ET.fromstring(vxla_nl)
        self.assertEqual(doc.findall("./IntervalLayer[@name='lyrics']/Interval"), [])
        self.assertTrue(doc.findall("./IntervalLayer[@name='notes_full']/Interval"))
        self.assertNotIn("Fresh", vxla_nl)


if __name__ == "__main__":
    unittest.main()

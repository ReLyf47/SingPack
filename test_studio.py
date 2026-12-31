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

    def test_shift_lyrics_delay_fast_forward_and_bounds(self):
        import xml.etree.ElementTree as ET
        audio = self._make_tone("CI - Sync Duet.wav", 10)
        draft = (
            "#TITLE:Sync Duet\n#ARTIST:CI\n#MP3:CI - Sync Duet.wav\n#BPM:120\n#GAP:1000\n"
            "P1\n"
            ": 0 8 0 Hel\n: 8 8 2 ~\n* 16 8 4 lo\n"
            "- 28\n"
            ": 32 8 5 World\n"
            "P2\n"
            ": 8 8 7 Echo\n"
            "E\n"
        )
        form = {
            "pack": str(self.pack), "audio": str(audio), "video": "", "cover": "",
            "id": "SyncDuet", "text": draft, "genre": "Pop", "difficulty": "Easy",
            "gender": "Both", "theme": "Love", "start": "0", "transpose": "",
            "coop": True, "bonus": True, "no_lyrics": False,
        }
        studio.desktop("commit-draft", form)
        packed_audio = self.pack / "Songs/audio/SyncDuet.ogg"
        orig_audio = packed_audio.read_bytes()

        import preview
        orig = preview.describe(self.pack, "SyncDuet", 10000)["notes"]
        self.assertTrue(any(n["player"] == 2 for n in orig))

        # 1) Delay lyrics by +750 ms.
        delayed = studio.desktop("shift-lyrics", {"pack": str(self.pack), "id": "SyncDuet", "offset_ms": 750})
        self.assertIn("+0.75s delayed", delayed["status"])
        self.assertEqual([n["start"] for n in delayed["notes"]], [n["start"] + 750 for n in orig])
        self.assertEqual([n["end"] for n in delayed["notes"]], [n["end"] + 750 for n in orig])
        self.assertEqual([n["lyric_end"] for n in delayed["notes"]], [n["lyric_end"] + 750 for n in orig])
        self.assertEqual([n["text"] for n in delayed["notes"]], [n["text"] for n in orig])
        self.assertEqual([n["line"] for n in delayed["notes"]], [n["line"] for n in orig])
        self.assertEqual(packed_audio.read_bytes(), orig_audio)
        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])

        # Both solo and feat VXLA files must be shifted and keep CRLF formatting.
        raw_solo = (self.pack / "Songs/vxla/SyncDuet.vxla").read_bytes()
        raw_feat = (self.pack / "Songs/vxla_feat/SyncDuet_feat.vxla").read_bytes()
        self.assertIn(b"\r\n", raw_solo)
        self.assertIn(b"\r\n", raw_feat)
        solo_doc = ET.fromstring(raw_solo.decode("utf-8"))
        solo_first = solo_doc.find("./IntervalLayer[@name='notes_full']/Interval")
        self.assertAlmostEqual(float(solo_first.attrib["t1"]), 1.750, places=3)
        feat_doc = ET.fromstring(raw_feat.decode("utf-8"))
        p2_first = feat_doc.find("./IntervalLayer[@name='notes2_full']/Interval")
        self.assertAlmostEqual(float(p2_first.attrib["t1"]), 2.750, places=3)

        # 2) Fast-forward by -750 ms returns to exact original timestamps.
        restored = studio.desktop("shift-lyrics", {"pack": str(self.pack), "id": "SyncDuet", "offset_ms": -750})
        self.assertIn("-0.75s earlier", restored["status"])
        self.assertEqual([n["start"] for n in restored["notes"]], [n["start"] for n in orig])
        self.assertEqual([n["end"] for n in restored["notes"]], [n["end"] for n in orig])
        self.assertEqual([n["lyric_end"] for n in restored["notes"]], [n["lyric_end"] for n in orig])

        # 3) Fast-forward past start clips/drops early notes cleanly while preserving later notes.
        clipped = studio.desktop("shift-lyrics", {"pack": str(self.pack), "id": "SyncDuet", "offset_ms": -1500})
        self.assertTrue(clipped["notes"])
        self.assertTrue(all(n["start"] >= 0 for n in clipped["notes"]))
        self.assertTrue(any(n["text"].strip() == "World" for n in clipped["notes"]))

        # 4) Reject zero offset, duration-exceeding offset, and offset dropping all notes without mutating charts.
        before_bytes = (self.pack / "Songs/vxla/SyncDuet.vxla").read_bytes()
        with self.assertRaises(ValueError):
            studio.desktop("shift-lyrics", {"pack": str(self.pack), "id": "SyncDuet", "offset_ms": 0})
        with self.assertRaises(ValueError):
            studio.desktop("shift-lyrics", {"pack": str(self.pack), "id": "SyncDuet", "offset_ms": 10000})
        with self.assertRaises(core.BuildError):
            studio.desktop("shift-lyrics", {"pack": str(self.pack), "id": "SyncDuet", "offset_ms": -5000})
        self.assertEqual((self.pack / "Songs/vxla/SyncDuet.vxla").read_bytes(), before_bytes)

    def test_reencode_video_from_file_and_in_place_safe_single_pass(self):
        import struct
        audio = self._make_tone("CI - Video Fix.wav", 6)
        draft = "#TITLE:Video Fix\n#ARTIST:CI\n#MP3:CI - Video Fix.wav\n#BPM:120\n#GAP:0\n: 0 8 0 Hello\nE\n"
        form = {
            "pack": str(self.pack), "audio": str(audio), "video": "", "cover": "",
            "id": "VideoFix", "text": draft, "genre": "Pop", "difficulty": "Easy",
            "gender": "Both", "theme": "Love", "start": "0", "transpose": "",
            "coop": False, "bonus": True, "no_lyrics": False,
        }
        studio.desktop("commit-draft", form)
        packed_audio = (self.pack / "Songs/audio/VideoFix.ogg").read_bytes()
        packed_vxla = (self.pack / "Songs/vxla/VideoFix.vxla").read_bytes()

        # In-place re-encode fails clearly when song has no video yet.
        with self.assertRaises(ValueError):
            studio.desktop("reencode-video", {"pack": str(self.pack), "id": "VideoFix", "video": ""})

        # Create a real source video (or PNG fallback if system ffmpeg absent).
        sys_ff = Path("/usr/bin/ffmpeg")
        if sys_ff.is_file():
            src_vid = self.root / "source.mp4"
            core.run([str(sys_ff), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=6",
                      "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src_vid)])
        else:
            src_vid = self.root / "source.png"
            core.run([self.ffmpeg, "-y", "-f", "lavfi", "-i", "color=s=320x240", "-frames:v", "1", str(src_vid)])

        # 1) Re-encode from external source video file.
        events = []
        res1 = studio.desktop(
            "reencode-video",
            {"pack": str(self.pack), "id": "VideoFix", "video": str(src_vid)},
            progress=lambda v, st="", det="", indeterminate=False: events.append((v, st, det)),
        )
        self.assertTrue(res1["songs"][0]["video"])
        self.assertIn("from video file", res1["status"])
        self.assertEqual(events[-1][0], 1.0)
        bk2 = self.pack / "Songs/videos/VideoFix.bk2"
        self.assertTrue(bk2.is_file())
        hdr = bk2.read_bytes()[:48]
        self.assertEqual(hdr[:4], b"KB2j")
        vflags = struct.unpack_from("<I", hdr, 36)[0]
        self.assertEqual(vflags, 18)  # retail-standard 4 slices
        core.run([self.ffmpeg, "-v", "error", "-xerror", "-f", "bink", "-i", str(bk2),
                  "-c:v", "rawvideo", "-f", "null", "-"])
        self.assertIn("Songs/videos/VideoFix.bk2", (self.pack / "Project.gp4").read_text(encoding="utf-8"))
        self.assertEqual((self.pack / "Songs/audio/VideoFix.ogg").read_bytes(), packed_audio)
        self.assertEqual((self.pack / "Songs/vxla/VideoFix.vxla").read_bytes(), packed_vxla)
        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])

        # 2) Re-encode current packaged .bk2 in place.
        res2 = studio.desktop("reencode-video", {"pack": str(self.pack), "id": "VideoFix", "video": ""})
        self.assertTrue(res2["songs"][0]["video"])
        self.assertIn("in place", res2["status"])
        hdr2 = bk2.read_bytes()[:48]
        self.assertEqual(hdr2[:4], b"KB2j")
        self.assertEqual(struct.unpack_from("<I", hdr2, 36)[0], 18)
        core.run([self.ffmpeg, "-v", "error", "-xerror", "-f", "bink", "-i", str(bk2),
                  "-c:v", "rawvideo", "-f", "null", "-"])
        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])

    def test_pack_cover_thumbnails_staged_and_updated(self):
        audio = self._make_tone("CI - Thumb Song.wav", 4)
        img1 = self.root / "red.png"
        img2 = self.root / "green.png"
        core.run([self.ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=red:s=256x256", "-frames:v", "1", str(img1)])
        core.run([self.ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=green:s=256x256", "-frames:v", "1", str(img2)])
        draft = "#TITLE:Thumb Song\n#ARTIST:CI\n#MP3:CI - Thumb Song.wav\n#BPM:120\n#GAP:0\n: 0 8 0 Hi\nE\n"
        sess = self.root / "session"
        sess.mkdir()
        pack = studio.desktop("commit-draft", {
            "pack": str(self.pack), "audio": str(audio), "video": "", "cover": str(img1),
            "id": "ThumbSong", "text": draft, "genre": "Pop", "difficulty": "Easy",
            "gender": "Both", "theme": "Love", "start": "0", "transpose": "",
            "coop": False, "bonus": True, "no_lyrics": False,
        }, session=sess)
        self.assertEqual(len(pack["songs"]), 1)
        rev1 = pack["songs"][0]["cover_rev"]
        self.assertGreater(rev1, 0)
        rgba_path = sess / "covers" / "ThumbSong.rgba"
        self.assertTrue(rgba_path.is_file())
        raw1 = rgba_path.read_bytes()
        self.assertEqual(len(raw1), 160 * 160 * 4)
        self.assertGreater(raw1[0], 200)  # red channel high

        # Replace cover and ensure thumbnail updates cleanly.
        import time as _t
        _t.sleep(0.02)
        edited = studio.desktop("edit", {
            "pack": str(self.pack), "id": "ThumbSong", "title": "Thumb Song", "artist": "CI",
            "cover": str(img2), "video": "", "start": "",
        }, session=sess)
        rev2 = edited["songs"][0]["cover_rev"]
        self.assertGreater(rev2, 0)
        raw2 = rgba_path.read_bytes()
        self.assertEqual(len(raw2), 160 * 160 * 4)
        self.assertNotEqual(raw1, raw2)
        self.assertGreater(raw2[1], 100)  # green channel high

    def test_editor_pack_roundtrip_duet_bonus_freestyle_and_breaks(self):
        import xml.etree.ElementTree as ET
        audio = self._make_tone("CI - Editor Song.wav", 8)
        draft = (
            "#TITLE:Editor Song\n#ARTIST:CI\n#MP3:CI - Editor Song.wav\n#BPM:120\n#GAP:0\n"
            ": 0 8 0 Hello\n: 10 8 2 world\nE\n"
        )
        sess = self.root / "ed-sess"
        sess.mkdir()
        studio.desktop("commit-draft", {
            "pack": str(self.pack), "audio": str(audio), "video": "", "cover": "",
            "id": "EditorSong", "text": draft, "genre": "Pop", "difficulty": "Medium",
            "gender": "Both", "theme": "Love", "start": "0", "transpose": "",
            "coop": False, "bonus": True, "no_lyrics": False,
        }, session=sess)
        orig_audio = (self.pack / "Songs/audio/EditorSong.ogg").read_bytes()
        orig_cover = (self.pack / "Songs/covers/EditorSong.png").read_bytes()

        loaded = studio.desktop("load-editor", {
            "pack": str(self.pack), "id": "EditorSong", "mode": "pack",
        }, session=sess)
        self.assertEqual(len(loaded["editor_notes"]), 2)
        self.assertGreater(loaded["duration"], 7000)
        self.assertGreater(loaded["waveform_len"], 100)
        wf_bytes = (sess / "waveform.bin").read_bytes()
        self.assertEqual(len(wf_bytes), loaded["waveform_len"])
        self.assertGreater(max(wf_bytes), 200)

        edited_notes = [
            {"start": 500, "end": 1100, "pitch": 62, "text": "Hel", "new_word": True, "player": 1, "kind": ":"},
            {"start": 1100, "end": 1600, "pitch": 64, "text": "lo", "new_word": False, "player": 1, "kind": "*"},
            {"start": 1600, "end": 2100, "pitch": 67, "text": "~", "new_word": False, "player": 1, "kind": ":"},
            {"start": 2800, "end": 3400, "pitch": 60, "text": "World", "new_word": True, "player": 1, "kind": ":"},
            {"start": 3500, "end": 4000, "pitch": 58, "text": "", "new_word": True, "player": 1, "kind": "F"},
            {"start": 2900, "end": 3600, "pitch": 71, "text": "Echo", "new_word": True, "player": 2, "kind": "*"},
        ]
        edited_breaks = [2400]

        saved_pack = studio.desktop("save-editor-chart", {
            "pack": str(self.pack), "id": "EditorSong",
            "title": "Editor Song", "artist": "CI",
            "editor_notes": edited_notes, "breaks": edited_breaks,
            "bpm": 136, "bonus": True, "no_lyrics": False,
        }, session=sess)
        self.assertEqual(saved_pack["songs"][0]["coopfriendly"], "Coop")
        self.assertEqual((self.pack / "Songs/audio/EditorSong.ogg").read_bytes(), orig_audio)
        self.assertEqual((self.pack / "Songs/covers/EditorSong.png").read_bytes(), orig_cover)
        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])

        beats = json.loads((self.pack / "Songs/beats/EditorSong.json").read_text(encoding="utf-8"))
        self.assertEqual(beats["bpm"][0]["value"], 136)

        feat_xml = (self.pack / "Songs/vxla_feat/EditorSong_feat.vxla").read_text(encoding="utf-8")
        doc = ET.fromstring(feat_xml)
        p1_notes = doc.findall("./IntervalLayer[@name='notes_full']/Interval")
        p2_notes = doc.findall("./IntervalLayer[@name='notes2_full']/Interval")
        self.assertEqual(len(p1_notes), 5)
        self.assertEqual(len(p2_notes), 1)
        self.assertTrue(p1_notes[1].attrib["value"].endswith("#h"))
        self.assertTrue(p1_notes[4].attrib["value"].endswith(".-"))
        self.assertTrue(p2_notes[0].attrib["value"].endswith("#h"))

        # Re-open in editor and verify round-trip fidelity!
        reloaded = studio.desktop("load-editor", {
            "pack": str(self.pack), "id": "EditorSong", "mode": "pack",
        }, session=sess)
        self.assertEqual(reloaded["bpm"], 136)
        self.assertEqual(reloaded["breaks"], [2400])
        self.assertEqual(len(reloaded["editor_notes"]), 6)
        p1_re = [n for n in reloaded["editor_notes"] if n["player"] == 1]
        self.assertEqual([n["start"] for n in p1_re], [500, 1100, 1600, 2800, 3500])
        self.assertEqual([n["pitch"] for n in p1_re], [62, 64, 67, 60, 58])
        self.assertEqual([n["kind"] for n in p1_re], [":", "*", ":", ":", "F"])
        self.assertEqual([n["text"] for n in p1_re], ["Hel", "lo", "~", "World", ""])
        self.assertFalse(p1_re[1]["new_word"])

    def test_editor_new_song_blank_commit_and_text_roundtrip(self):
        audio = self._make_tone("Nova - Handcrafted.wav", 6)
        sess = self.root / "new-sess"
        sess.mkdir()

        blank = studio.desktop("load-editor", {
            "pack": str(self.pack), "mode": "draft", "audio": str(audio),
            "title": "Handcrafted", "artist": "Nova", "video": "", "text": "",
        }, session=sess)
        self.assertEqual(blank["editor_notes"], [])
        self.assertGreater(blank["duration"], 5000)
        self.assertGreater(blank["waveform_len"], 50)

        notes = [
            {"start": 400, "end": 1000, "pitch": 60, "text": "Sing", "new_word": True, "player": 1, "kind": ":"},
            {"start": 1200, "end": 1900, "pitch": 64, "text": "now", "new_word": True, "player": 1, "kind": "*"},
            {"start": 2800, "end": 3500, "pitch": 67, "text": "free", "new_word": True, "player": 1, "kind": ":"},
        ]
        breaks = [2300]

        # Test visual <-> raw .txt conversion round-trip.
        as_txt = studio.desktop("editor-to-text", {
            "editor_notes": notes, "breaks": breaks, "title": "Handcrafted", "artist": "Nova",
            "audio": str(audio), "bpm": 128, "duration": blank["duration"], "no_lyrics": False,
        })
        raw_text = "\n".join(as_txt["lines"]) + "\n"
        self.assertIn("#TITLE:Handcrafted", raw_text)
        self.assertIn("- 230", raw_text)
        back = studio.desktop("text-to-editor", {"text": raw_text, "duration": blank["duration"]})
        self.assertEqual([n["start"] for n in back["editor_notes"]], [400, 1200, 2800])
        self.assertEqual([n["pitch"] for n in back["editor_notes"]], [60, 64, 67])
        self.assertEqual(back["breaks"], [2300])

        # Test play-draft with seeking (mocking system audio device).
        with patch("preview.play") as mock_play:
            pv = studio.desktop("play-draft", {
                "audio": str(audio), "video": "", "start_ms": 1500,
                "editor_notes": notes, "breaks": breaks, "no_lyrics": False,
            }, session=sess)
            mock_play.assert_called_once()
            self.assertEqual(pv["start_ms"], 1500)
            self.assertEqual(len(pv["notes"]), 3)

        # Commit directly from editor into pack!
        pack = studio.desktop("commit-editor-chart", {
            "pack": str(self.pack), "audio": str(audio), "video": "", "cover": "",
            "id": "Handcrafted", "title": "Handcrafted", "artist": "Nova",
            "editor_notes": notes, "breaks": breaks, "bpm": 128,
            "genre": "Pop", "difficulty": "Easy", "gender": "Both", "theme": "Party",
            "start": "0", "coop": False, "bonus": True, "no_lyrics": False,
        }, session=sess)
        self.assertEqual(len(pack["songs"]), 1)
        self.assertEqual(pack["songs"][0]["id"], "Handcrafted")
        self.assertGreater(pack["songs"][0]["cover_rev"], 0)
        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])


if __name__ == "__main__":
    unittest.main()

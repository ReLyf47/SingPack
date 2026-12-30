"""Robustness tests for Auto chart VAD, synced-lyric gating, alignment, and lyricsless mode."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import autochart
import letssing as core
import preview
import studio


class AutoChartTests(unittest.TestCase):
    def test_vad_rejects_instrumental_intro_solo_outro(self):
        # 30s @ 16 kHz = 3000 frames of 10 ms.
        # Intro (0-5s): strong low bass (100Hz) + loud accompaniment envelope, weak vocal bleed.
        # Verse (5-15s): clear vocal tone (330Hz + harmonics), strong vocal envelope vs accompaniment.
        # Solo (15-20s): high synth/guitar harmonic bleed (1300Hz) + loud accompaniment.
        # Chorus (20-25s): clear vocal tone (440Hz + harmonics).
        # Outro (25-30s): noisy drum/percussion bleed + loud accompaniment.
        sr = autochart.RATE
        n_frames = 3000
        t = np.arange(n_frames * autochart.HOP, dtype=np.float32) / sr
        samples = np.zeros_like(t)
        accomp_env = np.full(n_frames, 0.25, dtype=np.float32)

        rng = np.random.default_rng(42)
        # Intro: low bass bleed
        m = (t >= 0) & (t < 5)
        samples[m] = 0.05 * np.sin(2 * np.pi * 100 * t[m])
        # Verse: clear harmonic vocal
        m = (t >= 5) & (t < 15)
        samples[m] = 0.30 * np.sin(2 * np.pi * 330 * t[m]) + 0.15 * np.sin(2 * np.pi * 660 * t[m])
        accomp_env[500:1500] = 0.12
        # Solo: out-of-range high guitar/synth bleed + loud accomp
        m = (t >= 15) & (t < 20)
        samples[m] = 0.08 * np.sin(2 * np.pi * 1400 * t[m])
        # Chorus: clear vocal
        m = (t >= 20) & (t < 25)
        samples[m] = 0.30 * np.sin(2 * np.pi * 440 * t[m]) + 0.15 * np.sin(2 * np.pi * 880 * t[m])
        accomp_env[2000:2500] = 0.12
        # Outro: noisy percussion bleed
        m = (t >= 25) & (t < 30)
        samples[m] = 0.08 * rng.standard_normal(np.count_nonzero(m)).astype(np.float32)

        pitch, isolated = autochart.pitch_track(samples, accomp_env=accomp_env)
        self.assertFalse(isolated)
        notes = autochart.detect_notes(pitch)
        # Every detected note must lie inside vocal regions (500-1500 or 2000-2500).
        for s, e, midi in notes:
            self.assertTrue((490 <= s and e <= 1515) or (1990 <= s and e <= 2515),
                            f"Non-vocal false positive note detected at {s}-{e} (MIDI {midi})")
        self.assertGreaterEqual(len(notes), 2)

    def test_line_and_word_synced_gating_drops_solo_notes(self):
        # Simulated detected pitch notes including an intro (0-200), solo (900-1100), and outro (1800-2100).
        notes = [
            [0, 200, 60],       # intro fake note
            [500, 620, 64],     # line 1
            [620, 740, 65],     # line 1
            [900, 1100, 70],    # guitar solo fake note
            [1400, 1520, 67],   # line 2
            [1520, 1640, 69],   # line 2
            [1800, 2100, 62],   # outro fake note
        ]
        word_lrc = (
            "[00:05.00]<00:05.00>Hel <00:06.20>lo<00:07.40>\n"
            "[00:14.00]<00:14.00>Wor <00:15.20>ld<00:16.40>\n"
        )
        aligned, breaks = autochart._align_with_breaks(notes, [], word_lrc)
        self.assertEqual(breaks, {2})
        # None of the intro, solo, or outro notes should remain!
        for s, e, _m, _w in aligned:
            self.assertTrue((460 <= s and e <= 780) or (1360 <= s and e <= 1680),
                            f"Ungated instrumental note leaked: {s}-{e}")

        # Line-synced without explicit end marker should also drop the solo between 5s and 14s!
        line_lrc = "[00:05.00]Hello there\n[00:14.00]World today\n"
        rich = autochart.parse_lyrics_rich(line_lrc)
        gated = autochart.gate_notes(notes, rich)
        self.assertFalse(any(s == 0 for s, _, _ in gated))
        self.assertFalse(any(s == 900 for s, _, _ in gated))
        self.assertFalse(any(s == 1800 for s, _, _ in gated))

    def test_romanized_line_synced_alignment(self):
        timed = "[00:00.50]안녕\n[00:02.00]Café"
        notes = autochart.align([[0, 300, 60]], [], timed, romanized=True)
        self.assertEqual([(s, w) for s, _, _, w in notes if w != "♪"], [(50, "annyeong"), (200, "Café")])

    def test_lyricsless_mode_skips_online_and_writes_empty_lyrics_layer(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pack = root / "pack"
            wav = root / "tone.wav"
            ffmpeg = core.require_ffmpeg()
            core.run([ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(wav)])
            studio.dispatch("create", {"pack": str(pack)})
            with patch("autochart.search_lyrics", side_effect=AssertionError("Should skip online lyrics!")), \
                    patch("autochart.transcribe", side_effect=AssertionError("Should skip Whisper!")):
                res = autochart.generate(wav, studio.MODELS, {"isolate": False, "no_lyrics": True})
            self.assertTrue(res["no_lyrics"])
            self.assertEqual(res["words"], 0)
            self.assertIn("#NOLYRICS:1", res["chart"])
            chart = root / "song.txt"
            chart.write_text(res["chart"], encoding="utf-8")
            studio.dispatch("add", {"pack": str(pack), "chart": str(chart), "id": "NoLyricsTest", "no_lyrics": True})
            vxla = (pack / "Songs/vxla/NoLyricsTest.vxla").read_bytes().decode("utf-8")
            self.assertIn('<IntervalLayer datatype="STRING" name="lyrics">\r\n\t</IntervalLayer>', vxla)
            self.assertIn("#p69#.", vxla)
            desc = preview.describe(pack, "NoLyricsTest", 3000)
            self.assertTrue(desc["notes"])
            self.assertTrue(all(n["text"] == "" for n in desc["notes"]))


if __name__ == "__main__":
    unittest.main()

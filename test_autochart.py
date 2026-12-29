"""Offline chart checks. The synthetic fixture tests pitched tones, not singing."""

import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import letssing as core

HOST_FFMPEG = shutil.which("ffmpeg")

try:
    import autochart as ac
    import numpy as np
except ImportError:
    ac = None


def calibration():
    rng = np.random.default_rng(429)
    n = 0
    samples, truth = [], []
    for midi in rng.permutation(np.arange(41, 89)):
        gap, length = rng.integers(10, 28), rng.integers(22, 65)
        samples.append(np.zeros(gap * ac.HOP))
        n += gap
        t = np.arange(length * ac.HOP) / ac.RATE
        phase = 2*np.pi*440*2**((midi-69)/12)*t + .3*np.sin(2*np.pi*5*t)
        samples.append(.4*np.sin(phase) + .13*np.sin(phase*2) + .04*np.sin(phase*3))
        truth.append((n/100, (n+length)/100, int(midi)))
        n += length
    return np.concatenate(samples).astype("<f4"), truth


def modulated_tones(seed):
    """Vary level, vibrato, duration, attack and silence independently."""
    rng = np.random.default_rng(seed)
    samples, truth, start = [], [], 0
    for _ in range(50):
        length, gap, midi = int(rng.integers(15, 101)), int(rng.integers(8, 52)), int(rng.integers(45, 83))
        samples.append(np.zeros(gap * ac.HOP))
        start += gap
        t = np.arange(length * ac.HOP) / ac.RATE
        hz = 440 * 2**((midi-69)/12)
        vibrato = rng.uniform(.03, .3) * np.sin(2*np.pi*rng.uniform(3, 6)*t)
        phase = np.cumsum(2*np.pi*hz*2**(vibrato/12) / ac.RATE)
        tone = np.sin(phase) + .29*np.sin(2*phase) + .13*np.sin(3*phase)
        envelope = np.clip(np.minimum(t, length/100-t)*50, 0, 1)
        samples.append(rng.uniform(.12, .6) * tone * envelope)
        truth.append((start/100, (start+length)/100, midi))
        start += length
    return np.concatenate(samples).astype("<f4"), truth


@unittest.skipIf(ac is None, "requires NumPy")
class LyricsTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.audio = folder / "Sample Band - First Take.flac"
        self.audio.touch()
        self.http = stack.enter_context(patch.object(ac, "urlopen"))
        stack.enter_context(patch.object(core, "probe_duration", return_value=60.5))
        stack.enter_context(patch.object(shutil, "which", return_value=None))
        stack.enter_context(patch.object(ac, "_retry_at", 0))
        self.record = dict(trackName="First Take", artistName="Sample Band", duration=60, plainLyrics="alpha beta")

    def reply(self, *records):
        self.http.return_value = io.BytesIO(json.dumps(records).encode())

    def generate(self, transcript, **data):
        with patch.object(ac, "decode"), patch.object(ac, "pitch_track", return_value=([], True)), \
                patch.object(ac, "tempo", return_value=120), \
                patch.object(ac, "detect_notes", return_value=[[0, 30, 60], [30, 60, 65]]), \
                patch.object(ac, "transcribe", return_value=transcript,
                             side_effect=transcript if isinstance(transcript, Exception) else None):
            return ac.generate(self.audio, None, data)

    def test_lookup_overrides_and_private_query(self):
        self.reply(dict(self.record, artistName="CALM  & LOUD", trackName="Cafe\u0301", duration=62.5))
        result = ac.lookup(self.audio, {"title": " Café ", "artist": "Calm & Loud", "lyrics": "private"})
        self.assertEqual(result["lyrics"], "alpha beta")
        request = self.http.call_args.args[0]
        url = urlsplit(request.full_url)
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "lrclib.net", "/api/search"))
        self.assertEqual(parse_qs(url.query), {"artist_name": ["Calm & Loud"], "track_name": ["Café"]})
        self.assertIsNone(request.data)
        self.assertIn("SingPack", request.get_header("User-agent"))

    def test_lookup_rejects_near_matches_and_synced_only_records(self):
        self.reply(None, dict(self.record, trackName="First Take (live)"), dict(self.record, artistName="Other"),
                   dict(self.record, duration=58.49), dict(self.record, instrumental=True),
                   dict(self.record, plainLyrics=None, syncedLyrics="ignored"))
        self.assertEqual(ac.lookup(self.audio, {})["lyrics"], "")

    def test_no_request_for_invalid_input(self):
        with self.assertRaises(ValueError):
            ac.lookup(self.audio.with_suffix(".txt"), {})
        self.assertEqual(ac.lookup(self.audio, {"title": str(self.audio)})["lyrics"], "")
        self.http.assert_not_called()

    def test_missing_whisper_models(self):
        with self.assertRaisesRegex(ValueError, "models are missing"):
            ac.transcribe(None, [], self.audio.parent)
        draft = self.generate(ValueError("missing models"))
        self.assertEqual(draft["notes"], 2)
        self.assertIn("transcription failed", draft["status"])
        self.http.assert_not_called()

    def test_rate_limit_prevents_immediate_retry(self):
        self.http.side_effect = ac.HTTPError("", 429, "Limited", {"Retry-After": "5"}, None)
        self.assertEqual(ac.lookup(self.audio, {})["lyrics"], "")
        self.assertEqual(ac.lookup(self.audio, {})["lyrics"], "")
        self.http.assert_called_once()

    def test_offline_and_supplied_lyrics_have_priority(self):
        self.assertIn("♪", self.generate([])["chart"])
        self.assertIn("spoken", self.generate([("spoken", 0)], online=True)["chart"])
        draft = self.generate(RuntimeError(), lyrics="pasted text", online=True)
        self.assertIn("pasted", draft["chart"])
        self.assertEqual(draft["words"], 2)
        self.http.assert_not_called()

    def test_unusable_recognition_uses_opted_in_lookup(self):
        for transcript in ([], [("♪", 0)], RuntimeError()):
            with self.subTest(transcript=transcript):
                self.reply(self.record)
                draft = self.generate(transcript, online=True)
                self.assertIn("LRCLIB", draft["status"])
                self.assertIn("beta", draft["chart"])
                self.assertEqual(draft["notes"], 2)

    def test_lookup_errors_preserve_detected_notes(self):
        for response in (TimeoutError(), io.BytesIO(b"invalid"), io.BytesIO(b"[]")):
            self.http.side_effect = [response]
            draft = self.generate([], online=True)
            self.assertEqual((draft["notes"], draft["words"]), (2, 0))
            self.assertEqual(draft["chart"].count("♪"), 2)
        self.http.side_effect = None
        self.reply(dict(self.record, plainLyrics="word " * 21))
        self.assertEqual(self.generate([], online=True)["words"], 0)


@unittest.skipIf(ac is None, "requires NumPy")
class ChartTests(unittest.TestCase):
    def test_silence(self):
        with self.assertRaisesRegex(ValueError, "stable pitches"):
            ac.detect_notes(ac.pitch_track(np.zeros(ac.RATE))[0])

    def test_mixture_needs_separation(self):
        pure, _ = calibration()
        noisy = pure + np.random.default_rng(1234).normal(0, .16, size=pure.shape)
        self.assertFalse(ac.pitch_track(noisy)[1])

    def test_word_alignment(self):
        notes = [[10, 80, 60], [90, 130, 65], [200, 250, 67]]
        output = ac.align(notes, [("hello", 10), ("there", 200)], "hello there")
        self.assertEqual([n[-1] for n in output], ["hello", "~", "there"])

    @unittest.skipUnless(HOST_FFMPEG, "requires FFmpeg with an MP3 encoder")
    def test_mp3_calibration(self):
        self.check_tones(ac.RATE, *calibration())
        for seed, rate in ((127, 44100), (237, 48000), (27, 22050)):
            with self.subTest(rate=rate):
                self.check_tones(rate, *modulated_tones(seed))

    def check_tones(self, rate, samples, truth):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tones.mp3"
            subprocess.run([HOST_FFMPEG, "-loglevel", "error", "-f", "f32le", "-ar", str(ac.RATE),
                            "-i", "pipe:0", "-ar", str(rate), "-c:a", "libmp3lame", str(path)],
                           input=samples.tobytes(), check=True)
            voice = ac.decode(path, None, False)
            pitches, isolated = ac.pitch_track(voice)
            self.assertTrue(isolated)
            notes = ac.detect_notes(pitches)
            draft = path.with_suffix(".txt")
            draft.write_text(ac.render(ac.align(notes, [], ""), path, "Tones", "Test",
                                       ac.tempo(voice)), encoding="utf-8")
            actual = ac.events(core.parse_ultrastar(draft))
            score = ac.compare(actual, truth)
            print(f"{rate} Hz MP3 control, {score['matched']}/{len(truth)} notes, F1 {score['f1']}%")
            self.assertGreaterEqual(score["f1"], 98)

    def test_no_double_counting(self):
        note = (1, 2, 60)
        report = ac.compare([note, note, (4, 5, 60)], [note, (4, 5, 61)])
        self.assertEqual(report["matched"], 1)
        self.assertEqual(report["f1"], 40)


if __name__ == "__main__":
    unittest.main()

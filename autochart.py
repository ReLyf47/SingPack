"""Turn local audio into a robust, editable single-voice UltraStar draft."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import letssing as core
import lyrics_providers
import media_formats

RATE = 16000
SEP_RATE = 44100
HOP = 160  # Analysis times are in hundredths of a second (10 ms).
SEP_HOP = 441  # 10 ms at 44.1 kHz.
MIN_WORD_FRAMES = 3
LINE_FRAMES = 550
PAUSE_FRAMES = 50
MODELS = ("vocals.fp16.onnx", "accompaniment.fp16.onnx", "tiny-encoder.int8.onnx",
          "tiny-decoder.int8.onnx", "tiny-tokens.txt")

LRC_TIME = re.compile(r"[\[<](\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?[\]>]")
LRC_LINE_TAG = re.compile(r"\[(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?\]")
LRC_WORD_TAG = re.compile(r"<(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?>")
_HALLUCINATION_RE = re.compile(
    r"(?:thank(?:s| you) for watching|subscribe|subtitles? by|caption(?:s|ed) by|"
    r"transcribed by|amara\.org|copyright|all rights reserved|www\.\S+|https?://\S+)",
    re.I,
)
_VOWEL_GROUP_RE = re.compile(r"[aeiouyà-öø-ÿ]+", re.I)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


@dataclass
class LyricWord:
    start: int | None
    end: int | None
    text: str


@dataclass
class LyricLine:
    start: int | None
    end: int | None
    words: list[LyricWord]


class LyricsTooLong(ValueError):
    def __init__(self):
        super().__init__("Too many words for the detected vocal. Check the lyrics or try a cleaner track.")


def _tag_to_cs(match, shift_ms: float = 0.0) -> int:
    ms = (60 * int(match[1]) + int(match[2])) * 1000 + int((match[3] or "").ljust(3, "0"))
    return max(0, round((ms - shift_ms) / 10.0))


def _frame_rms(stereo: np.ndarray, hop: int = SEP_HOP) -> np.ndarray:
    """Per-10 ms RMS energy for a (2, N) float32 array."""
    mono = stereo.mean(axis=0)
    n = len(mono) // hop
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    blocks = mono[:n * hop].reshape(n, hop)
    return np.sqrt((blocks * blocks).mean(axis=1)).astype(np.float32)


def _resample_f32(mono_f32: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    ffmpeg = core.require_ffmpeg()
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder) / "voice.f32"
        tmp.write_bytes(np.asarray(mono_f32, dtype="<f4").tobytes())
        raw = subprocess.check_output(
            [ffmpeg, "-v", "error", "-f", "f32le", "-ac", "1", "-ar", str(src_rate),
             "-i", str(tmp), "-ar", str(dst_rate), "-f", "f32le", "pipe:1"],
            stdin=subprocess.DEVNULL,
        )
    return np.frombuffer(raw, dtype="<f4").copy()


def decode_stems(audio, models, isolate, *, progress=None):
    """Single FFmpeg decode + parallel overlapped Spleeter returning (vocal_16k, accomp_env, raw_env)."""
    ffmpeg = core.require_ffmpeg()
    with media_formats.staged_audio(Path(audio), ffmpeg) as ready:
        if not isolate:
            if progress:
                progress(0.15, "Decoding audio", "Skipping vocal separation")
            raw = subprocess.check_output(
                [ffmpeg, "-v", "error", "-i", str(ready), "-map", "0:a:0", "-vn",
                 "-ac", "1", "-ar", str(RATE), "-f", "f32le", "pipe:1"],
                stdin=subprocess.DEVNULL,
            )
            return np.frombuffer(raw, dtype="<f4").copy(), None, None

        import sherpa_onnx as so
        if progress:
            progress(0.08, "Decoding audio", "Preparing stereo waveform for separation")
        raw = subprocess.check_output(
            [ffmpeg, "-v", "error", "-i", str(ready), "-map", "0:a:0", "-vn",
             "-ac", "2", "-ar", str(SEP_RATE), "-f", "f32le", "pipe:1"],
            stdin=subprocess.DEVNULL,
        )
    stereo = np.frombuffer(raw, dtype="<f4").reshape(-1, 2).T.copy()
    total_samples = stereo.shape[1]
    if total_samples < SEP_RATE // 10:
        raise ValueError("No usable audio samples.")

    raw_env = _frame_rms(stereo, SEP_HOP)
    chunk_len = SEP_RATE * 20
    overlap = SEP_RATE // 2
    stride = chunk_len - 2 * overlap

    windows = []
    pos = 0
    while pos < total_samples:
        end = min(total_samples, pos + chunk_len)
        windows.append((pos, end))
        if end >= total_samples:
            break
        pos += stride

    cpus = os.cpu_count() or 2
    workers = min(4, max(1, cpus // 2), len(windows))
    threads_per = min(4, max(2, cpus // workers))
    local = threading.local()
    lock = threading.Lock()
    done = [0]

    def get_separator():
        sep = getattr(local, "sep", None)
        if sep is None:
            config = so.OfflineSourceSeparationConfig(
                model=so.OfflineSourceSeparationModelConfig(
                    spleeter=so.OfflineSourceSeparationSpleeterModelConfig(
                        vocals=str(models / MODELS[0]),
                        accompaniment=str(models / MODELS[1]),
                    ),
                    num_threads=threads_per,
                )
            )
            if not config.validate():
                raise ValueError("The vocal separation models are missing or damaged.")
            sep = so.OfflineSourceSeparation(config)
            local.sep = sep
        return sep

    def process_window(item):
        idx, (s0, s1) = item
        block = stereo[:, s0:s1]
        orig_len = block.shape[1]
        if orig_len < SEP_RATE:
            block = np.pad(block, ((0, 0), (0, SEP_RATE - orig_len)))
        streams = get_separator().process(sample_rate=SEP_RATE, samples=np.ascontiguousarray(block))
        voc = np.asarray(streams.stems[0].data, dtype=np.float32)[:, :orig_len].copy()
        acc = np.asarray(streams.stems[1].data, dtype=np.float32)[:, :orig_len].copy()
        with lock:
            done[0] += 1
            if progress:
                frac = 0.12 + 0.44 * (done[0] / len(windows))
                progress(frac, "Separating vocals",
                         f"Chunk {done[0]} / {len(windows)} ({workers} workers)")
        return idx, s0, s1, voc, acc

    vocals_mix = np.zeros((2, total_samples), dtype=np.float32)
    accomp_mix = np.zeros((2, total_samples), dtype=np.float32)
    weights = np.zeros(total_samples, dtype=np.float32)

    if progress:
        progress(0.12, "Separating vocals", f"0 / {len(windows)} chunks ({workers} workers)")

    if workers == 1:
        outputs = [process_window(item) for item in enumerate(windows)]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outputs = list(pool.map(process_window, enumerate(windows)))

    for idx, s0, s1, voc, acc in outputs:
        length = min(s1 - s0, voc.shape[1], acc.shape[1])
        if length <= 0:
            continue
        w = np.ones(length, dtype=np.float32)
        if idx > 0:
            fi = min(overlap, length // 2)
            w[:fi] = np.linspace(0.0, 1.0, fi, dtype=np.float32)
        if idx + 1 < len(windows):
            fo = min(overlap, length // 2)
            w[length - fo:] = np.minimum(w[length - fo:], np.linspace(1.0, 0.0, fo, dtype=np.float32))
        vocals_mix[:, s0:s0 + length] += voc[:, :length] * w
        accomp_mix[:, s0:s0 + length] += acc[:, :length] * w
        weights[s0:s0 + length] += w

    safe_w = np.maximum(weights, 1e-6)
    vocals_mix /= safe_w
    accomp_mix /= safe_w

    vocal_env = _frame_rms(vocals_mix, SEP_HOP)
    accomp_env = _frame_rms(accomp_mix, SEP_HOP)

    raw_p95 = float(np.percentile(raw_env, 95)) if len(raw_env) else 0.0
    acc_p95 = float(np.percentile(accomp_env, 95)) if len(accomp_env) else 0.0
    voc_p95 = float(np.percentile(vocal_env, 95)) if len(vocal_env) else 0.0

    # Bypass Spleeter only when the track is already an isolated vocal/tone
    # (or when Spleeter erased a pure synthetic test tone into accompaniment).
    if raw_p95 > 0 and (acc_p95 < 0.05 * raw_p95 or (voc_p95 < 0.04 * raw_p95 and acc_p95 > 0.5 * raw_p95)):
        mono_raw = stereo.mean(axis=0)
        return _resample_f32(mono_raw, SEP_RATE, RATE), None, raw_env

    vocal_16k = _resample_f32(vocals_mix.mean(axis=0), SEP_RATE, RATE)
    return vocal_16k, accomp_env, raw_env


def decode(audio, models, isolate):
    """Backward-compatible helper returning only the 16 kHz mono vocal waveform."""
    samples, _, _ = decode_stems(audio, models, isolate)
    return samples


def _moving_avg(arr: np.ndarray, width: int = 11) -> np.ndarray:
    if len(arr) < width:
        return arr.copy()
    kernel = np.ones(width, dtype=np.float32) / float(width)
    return np.convolve(arr, kernel, mode="same")


def pitch_track(samples, *, accomp_env=None, raw_env=None):
    """McLeod normalized autocorrelation with vocal-range bounds, spectral/VAD gating & octave fix."""
    if len(samples) < RATE // 10 or not np.isfinite(samples).all():
        raise ValueError("No usable audio samples.")
    frames = sliding_window_view(np.pad(samples, 512), 1024)[::HOP]
    n_frames = len(frames)
    energy = np.zeros(n_frames, dtype=np.float32)
    pitch = np.zeros(n_frames, dtype=np.float32)
    clarity = np.zeros(n_frames, dtype=np.float32)
    lag_sel = np.zeros(n_frames, dtype=np.int32)
    band_ratio = np.zeros(n_frames, dtype=np.float32)
    low_ratio = np.zeros(n_frames, dtype=np.float32)
    flatness = np.zeros(n_frames, dtype=np.float32)
    score_cache = []

    freqs = np.fft.rfftfreq(2048, 1.0 / RATE)
    vocal_band = (freqs >= 180.0) & (freqs <= 4200.0)
    low_band = freqs <= 150.0
    flat_band = (freqs >= 200.0) & (freqs <= 3500.0)
    min_lag, max_lag = 15, 205  # ~78 Hz – 1066 Hz (MIDI 39–84).

    for i in range(0, n_frames, 512):
        x = frames[i:i + 512].astype(np.float32, copy=False)
        x = x - x.mean(axis=1, keepdims=True)
        energy[i:i + len(x)] = (x[:, 432:592] ** 2).mean(axis=1)
        spectrum = np.fft.rfft(x, n=2048)
        power = spectrum.real ** 2 + spectrum.imag ** 2
        total_p = np.maximum(power.sum(axis=1), 1e-12)
        band_ratio[i:i + len(x)] = power[:, vocal_band].sum(axis=1) / total_p
        low_ratio[i:i + len(x)] = power[:, low_band].sum(axis=1) / total_p
        fp = np.maximum(power[:, flat_band], 1e-12)
        geo = np.exp(np.log(fp).mean(axis=1))
        arith = np.maximum(fp.mean(axis=1), 1e-12)
        flatness[i:i + len(x)] = geo / arith

        correlation = np.fft.irfft(power, n=2048)[:, :max_lag + 4]
        sums = np.pad(np.cumsum(x * x, axis=1), ((0, 0), (1, 0)))
        norm = sums[:, -1:] - sums[:, :max_lag + 4] + sums[:, :-(max_lag + 5):-1]
        score = 2.0 * correlation / np.maximum(norm, 1e-9)
        middle = score[:, 1:-1]
        peaks = (middle > score[:, :-2]) & (middle >= score[:, 2:])
        peaks[:, :min_lag - 1] = False
        peaks[:, max_lag - 1:] = False
        best = np.max(np.where(peaks, middle, 0.0), axis=1)
        clarity[i:i + len(x)] = best
        lag = 1 + np.argmax(peaks & (middle >= best[:, None] * 0.91), axis=1)
        lag_sel[i:i + len(x)] = lag
        rows = np.arange(len(x))
        a, b, c = (score[rows, lag + k] for k in (-1, 0, 1))
        offset = np.clip((c - a) / np.maximum(2.0 * (2.0 * b - a - c), 1e-9), -0.5, 0.5)
        midi = 69.0 + 12.0 * np.log2(RATE / (440.0 * (lag + offset)))
        pitch[i:i + len(x)] = np.where(best >= 0.64, midi, 0.0)
        score_cache.append(score.astype(np.float32, copy=False))

    local_peak = sliding_window_view(np.pad(energy, 20), 41).max(axis=1)
    is_mixed = False
    if accomp_env is not None and len(accomp_env) > 0:
        acc = np.resize(np.asarray(accomp_env, dtype=np.float32), n_frames) if len(accomp_env) < n_frames else np.asarray(accomp_env[:n_frames], dtype=np.float32)
        acc_e = _moving_avg(acc * acc, 11)
        voc_e = _moving_avg(energy, 11)
        mix_e = voc_e + acc_e
        if np.percentile(acc_e, 95) > 0.05 * max(1e-12, float(np.percentile(mix_e, 95))):
            is_mixed = True
            va = voc_e / np.maximum(mix_e, 1e-12)
            strong_voc = energy[va >= 0.14]
            vocal_p90 = float(np.percentile(strong_voc, 90)) if len(strong_voc) >= 20 else float(np.percentile(energy, 95))
            energy_ok = energy >= np.maximum(max(1e-8, vocal_p90 * 0.015), local_peak * 0.04)
            va_ok = (va >= 0.09) | ((va >= 0.05) & (energy >= vocal_p90 * 0.22))
            spec_ok = (low_ratio <= 0.60) & (band_ratio >= 0.35) & (flatness <= 0.48)
            clarity_ok = (clarity >= 0.66) & ((va >= 0.18) | (clarity >= 0.76))
            active = energy_ok & va_ok & spec_ok & clarity_ok
        else:
            active = energy >= np.maximum(max(1e-9, float(np.percentile(energy, 95)) * 0.0015), local_peak * 0.025)
    else:
        active = energy >= np.maximum(max(1e-9, float(np.percentile(energy, 95)) * 0.0015), local_peak * 0.025)

    pitch[~active] = 0.0

    # Dynamic octave consistency check against high-confidence vocal median.
    confident = active & (clarity > 0.78) & (pitch > 0)
    if np.count_nonzero(confident) >= 15:
        median_midi = float(np.median(pitch[confident]))
        all_scores = np.vstack(score_cache) if score_cache else None
        if all_scores is not None:
            for t in np.flatnonzero(active & (pitch > 0)):
                diff = pitch[t] - median_midi
                if abs(diff) <= 14.0:
                    continue
                lag = int(lag_sel[t])
                candidates = []
                if diff > 14.0 and lag * 2 < all_scores.shape[1] - 1 and lag * 2 <= max_lag:
                    candidates.append(lag * 2)
                if diff < -14.0 and lag // 2 >= min_lag:
                    candidates.append(lag // 2)
                for cand in candidates:
                    val = float(all_scores[t, cand])
                    if val >= 0.75 * float(clarity[t]):
                        a, b, c = float(all_scores[t, cand - 1]), val, float(all_scores[t, cand + 1])
                        off = float(np.clip((c - a) / max(2.0 * (2.0 * b - a - c), 1e-9), -0.5, 0.5))
                        cand_midi = 69.0 + 12.0 * np.log2(RATE / (440.0 * (cand + off)))
                        if abs(cand_midi - median_midi) < abs(diff):
                            pitch[t] = cand_midi
                            break

    isolated = (not is_mixed) and bool(np.any(active)) and float(np.mean(clarity[active] > 0.94)) > 0.8
    return np.median(sliding_window_view(np.pad(pitch, 3), 7), axis=1), isolated


def detect_notes(pitch):
    """Keep stable notes, merging vibrato excursions and dropping isolated instrumental blips."""
    notes = []
    start = 0
    while start < len(pitch):
        if not pitch[start]:
            start += 1
            continue
        end = start + 1
        while end < len(pitch) and pitch[end]:
            if abs(pitch[end] - pitch[start]) > 0.85:
                if abs(np.median(pitch[end:end + 6]) - pitch[start]) > 0.85:
                    break
            end += 1
        if end - start >= 6:
            midi = round(float(np.median(pitch[start:end])))
            if notes and start - notes[-1][1] <= 4 and notes[-1][2] == midi:
                notes[-1][1] = end
            else:
                notes.append([start, end, midi])
        start = end

    # Drop isolated short blips far from any surrounding phrase (common guitar/snare leaks).
    if len(notes) > 5:
        filtered = []
        for idx, (s, e, m) in enumerate(notes):
            prev_gap = s - notes[idx - 1][1] if idx > 0 else 10_000
            next_gap = notes[idx + 1][0] - e if idx + 1 < len(notes) else 10_000
            if (e - s) < 14 and prev_gap > 150 and next_gap > 150:
                continue
            filtered.append([s, e, m])
        if filtered:
            notes = filtered

    if not notes:
        raise ValueError("No stable pitches detected. Try a clear solo vocal or disable vocal separation.")
    return notes


def tempo(samples):
    """Estimate the pulse from spectral changes in the recording."""
    frames = sliding_window_view(samples, 512)[::HOP]
    flux = []
    for i in range(0, len(frames), 1024):
        x = frames[i:i + 1025] * np.hanning(512)
        mag = np.log1p(np.abs(np.fft.rfft(x)))
        flux.extend(np.maximum(0, np.diff(mag, axis=0)).sum(axis=1))
    if len(flux) < 300:
        return 120
    onset = np.asarray(flux) - np.mean(flux)
    corr = np.fft.irfft(abs(np.fft.rfft(onset, n=len(onset) * 2)) ** 2)
    lags = np.arange(32, 91)
    scores = corr[lags] + 0.35 * corr[2 * lags]
    if scores.max() < 0.1 * corr[0] or not corr[0]:
        return 120
    return round(6000 / lags[scores.argmax()])


def _clean_whisper_words(text: str) -> list[str]:
    stripped = re.sub(r"\[.*?\]|\(.*?\)|[♪♫]", " ", text).strip()
    if not stripped or _HALLUCINATION_RE.search(stripped):
        return []
    words = [w for w in stripped.split() if any(c.isalnum() for c in w)]
    # Drop runaway 4+ word repetition loops.
    out: list[str] = []
    for w in words:
        if len(out) >= 3 and all(p.casefold() == w.casefold() for p in out[-3:]):
            continue
        out.append(w)
    return out


def transcribe(samples, notes, models, *, progress=None):
    """Run Whisper ONLY across active vocal segments to skip instrumental breaks cleanly."""
    if not all((models / name).is_file() for name in MODELS[2:]):
        raise ValueError("The local transcription models are missing.")
    import sherpa_onnx as so
    threads = min(max(2, os.cpu_count() or 4), 8)
    recognizer = so.OfflineRecognizer.from_whisper(
        encoder=str(models / MODELS[2]), decoder=str(models / MODELS[3]),
        tokens=str(models / MODELS[4]), num_threads=threads, language="",
        enable_segment_timestamps=True,
    )
    # Coalesce nearby notes (<= 3 s apart) into vocal regions, skipping intros/solos/outros.
    regions = []
    for s, e, _ in notes:
        if regions and s - regions[-1][1] <= 300:
            regions[-1][1] = e
        else:
            regions.append([s, e])
    windows = []
    for rs, re_end in regions:
        cur = max(0, rs - 35)
        limit = re_end + 40
        while cur < limit:
            stop = min(cur + 2500, limit)
            if stop < limit:
                gaps = [(b[0] - a[1], (a[1] + b[0]) // 2) for a, b in zip(notes, notes[1:])
                        if cur + 1400 < (a[1] + b[0]) // 2 <= stop]
                if gaps:
                    stop = max(gaps)[1]
            windows.append((cur, stop))
            cur = stop

    words = []
    for i, (start, stop) in enumerate(windows):
        if progress:
            progress(0.66 + 0.22 * (i / max(1, len(windows))), "Transcribing vocals locally",
                     f"Segment {i + 1} / {len(windows)}")
        clip = samples[start * HOP:stop * HOP]
        if not len(clip):
            continue
        stream = recognizer.create_stream()
        stream.accept_waveform(RATE, clip / max(0.01, float(abs(clip).max())))
        recognizer.decode_stream(stream)
        r = stream.result
        segments = list(zip(r.segment_texts, r.segment_timestamps, r.segment_durations))
        for text, offset, duration in segments or [(r.text, 0, (stop - start) / 100)]:
            line = _clean_whisper_words(text)
            if not line:
                continue
            left = start + round(offset * 100)
            right = min(stop, left + round(duration * 100))
            if right <= left:
                continue
            words.extend((w, left + (right - left) * j // len(line)) for j, w in enumerate(line))
    return words


def _parse_offset_ms(text: str) -> float:
    m = re.search(r"\[offset:\s*([+-]?\d+(?:\.\d+)?)\s*\]", text, re.I)
    if not m:
        return 0.0
    val = float(m[1])
    if "." in m[1] and abs(val) < 120:
        return val * 1000.0
    return val


def parse_lyrics_rich(text: str) -> list[LyricLine]:
    """Parse plain, line-synced, or word-synced LRC/Enhanced LRC into structured lines."""
    shift_ms = _parse_offset_ms(text)
    result: list[LyricLine] = []
    for raw in text.lstrip("\ufeff").replace("\x00", "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.fullmatch(r"\[[a-z]{1,10}:.*\]", line, re.I):
            continue
        line_tags = list(LRC_LINE_TAG.finditer(line))
        if not line_tags:
            plain = LRC_WORD_TAG.sub(" ", line).strip()
            if plain and any(c.isalnum() for c in plain):
                result.append(LyricLine(None, None, [LyricWord(None, None, w) for w in plain.split()]))
            continue
        # Repeated [mm:ss] tags share the line body; an empty line marks end of previous line.
        last_tag_end = line_tags[-1].end()
        body = line[last_tag_end:].strip()
        stamps = [_tag_to_cs(m, shift_ms) for m in line_tags]
        if not body:
            if result and result[-1].start is not None and result[-1].end is None:
                result[-1].end = stamps[0]
            continue

        # Parse inline <mm:ss.cc> word tags, preserving trailing end markers.
        w_tags = list(LRC_WORD_TAG.finditer(body))
        if not w_tags:
            words = [LyricWord(None, None, w) for w in body.split()]
            for st in stamps:
                result.append(LyricLine(st, None, [LyricWord(None, None, w.text) for w in words]))
            continue

        parsed_words: list[LyricWord] = []
        line_end: int | None = None
        cursor = 0
        pending_start: int | None = stamps[0]
        for wt in w_tags:
            chunk = body[cursor:wt.start()].strip()
            t_cs = _tag_to_cs(wt, shift_ms)
            if chunk:
                for idx, tok in enumerate(chunk.split()):
                    ws = pending_start if idx == 0 else None
                    parsed_words.append(LyricWord(ws, t_cs if idx == len(chunk.split()) - 1 else None, tok))
            elif parsed_words and parsed_words[-1].end is None:
                parsed_words[-1].end = t_cs
            pending_start = t_cs
            cursor = wt.end()
        tail = body[cursor:].strip()
        if tail:
            for idx, tok in enumerate(tail.split()):
                parsed_words.append(LyricWord(pending_start if idx == 0 else None, None, tok))
        else:
            line_end = pending_start

        if parsed_words:
            for st in stamps:
                offset = st - stamps[0]
                shifted = [
                    LyricWord(w.start + offset if w.start is not None else None,
                              w.end + offset if w.end is not None else None,
                              w.text)
                    for w in parsed_words
                ]
                end_val = line_end + offset if line_end is not None else None
                result.append(LyricLine(st, end_val, shifted))

    if result and all(ln.start is not None for ln in result):
        result.sort(key=lambda ln: ln.start or 0)
    return result


def parse_lyrics(text):
    """Return (10 ms frame or None, text) pairs for plain, line or word timed lyrics."""
    shift_ms = _parse_offset_ms(text)
    lines = []
    for line in text.lstrip("\ufeff").replace("\x00", "").splitlines():
        stamps = []
        end = 0
        for tag in LRC_TIME.finditer(line):
            part = line[end:tag.start()].strip()
            if part and not re.fullmatch(r"\[.*\]", part):
                lines.extend((stamp, part) for stamp in stamps or [None])
            if part or tag[0].startswith("<"):
                stamps.clear()
            stamps.append(_tag_to_cs(tag, shift_ms))
            end = tag.end()
        part = line[end:].strip()
        if part and not re.fullmatch(r"\[.*\]", part):
            lines.extend((stamp, part) for stamp in stamps or [None])
    if all(stamp is not None for stamp, _ in lines):
        lines.sort(key=lambda item: item[0])
    return lines


def _est_syllables(word: str) -> int:
    cjk = len(_CJK_RE.findall(word))
    if cjk:
        return max(1, cjk)
    return max(1, len(_VOWEL_GROUP_RE.findall(word)))


def _line_windows(rich_lines: list[LyricLine], notes: list[list[int]]) -> list[tuple[int, int]]:
    """Compute non-vocal-safe [start, end] windows (in 10 ms frames) for every timed line."""
    windows: list[tuple[int, int]] = []
    for i, ln in enumerate(rich_lines):
        start = ln.start or 0
        next_start = rich_lines[i + 1].start if i + 1 < len(rich_lines) else None
        syls = sum(_est_syllables(w.text) for w in ln.words)
        if ln.end is not None and ln.end > start:
            end = min(ln.end, next_start) if next_start is not None else ln.end
        elif next_start is not None:
            max_dur = max(350, 75 * syls + 180)
            if next_start - start <= max_dur:
                end = next_start
            else:
                search_from = start + min(150, 35 * syls)
                search_to = start + max_dur
                end = search_to
                for a, b in zip(notes, notes[1:]):
                    if a[1] >= search_from and a[1] <= search_to and b[0] - a[1] >= 100:
                        end = a[1]
                        break
        else:
            max_dur = max(450, 85 * syls + 250)
            search_from = start + min(150, 35 * syls)
            search_to = start + max_dur
            end = search_to
            for a, b in zip(notes, notes[1:]):
                if search_from <= a[1] <= search_to and b[0] - a[1] >= 100:
                    end = a[1]
                    break
        windows.append((start, max(start + MIN_WORD_FRAMES, end)))
    return windows


def gate_notes(notes, rich_lines: list[LyricLine]):
    """Drop detected pitch notes falling inside intros, outros, and instrumental breaks."""
    if not notes or not rich_lines or not all(ln.start is not None for ln in rich_lines):
        return notes
    windows = _line_windows(rich_lines, notes)
    intervals = []
    for ws, we in windows:
        a, b = max(0, ws - 35), we + 35
        if intervals and a <= intervals[-1][1]:
            intervals[-1][1] = max(intervals[-1][1], b)
        else:
            intervals.append([a, b])
    kept = []
    for s, e, m in notes:
        for a, b in intervals:
            if e > a and s < b:
                kept.append([s, e, m])
                break
    return kept or notes


def _slice_notes(notes, start: int, end: int):
    sliced = []
    for s, e, m in notes:
        ns, ne = max(s, start), min(e, end)
        if ne > ns:
            sliced.append((ns, ne, m))
    return sliced


def _nearest_midi(notes, target: int, fallback: int) -> int:
    if not notes:
        return fallback
    best = min(notes, key=lambda n: min(abs(n[0] - target), abs(n[1] - target)))
    return best[2]


def _align_word_synced(notes, rich_lines: list[LyricLine], *, romanized: bool):
    gated = gate_notes(notes, rich_lines)
    fallback_midi = round(float(np.median([m for _, _, m in gated])))
    lang = None
    if romanized:
        from romanize import detect_language, romanize as do_rom
        lang = detect_language([w.text for ln in rich_lines for w in ln.words])
    windows = _line_windows(rich_lines, gated)
    output = []
    line_breaks = set()

    for li, (ln, (win_s, win_e)) in enumerate(zip(rich_lines, windows)):
        if output:
            line_breaks.add(len(output))
        n_words = len(ln.words)
        for wi, w in enumerate(ln.words):
            ws = w.start if w.start is not None else win_s
            if w.end is not None and w.end > ws:
                we = w.end
            elif wi + 1 < n_words and ln.words[wi + 1].start is not None:
                we = max(ws + MIN_WORD_FRAMES, ln.words[wi + 1].start)
            else:
                we = max(ws + MIN_WORD_FRAMES, win_e)
            tokens = do_rom(w.text, lang).split() or [w.text] if romanized else [w.text]
            ov = _slice_notes(gated, ws, we)
            if not ov:
                midi = _nearest_midi(gated, ws, fallback_midi)
                span = max(MIN_WORD_FRAMES, min(we - ws, 25 * len(tokens)))
                for ti, tok in enumerate(tokens):
                    a = ws + span * ti // len(tokens)
                    b = max(a + 1, ws + span * (ti + 1) // len(tokens))
                    if output and a < output[-1][1]:
                        a = output[-1][1]
                    if b <= a:
                        b = a + 1
                    output.append((a, b, midi, tok))
            else:
                total_len = sum(e - s for s, e, _ in ov)
                edges = np.r_[0, np.cumsum([e - s for s, e, _ in ov])]
                if len(tokens) == 1:
                    for oi, (ns, ne, midi) in enumerate(ov):
                        if output and ns < output[-1][1]:
                            ns = output[-1][1]
                        if ne <= ns:
                            continue
                        output.append((ns, ne, midi, tokens[0] if oi == 0 else "~"))
                else:
                    labels = {}
                    prev = -MIN_WORD_FRAMES
                    for ti, tok in enumerate(tokens):
                        t = int(total_len * ti // len(tokens))
                        t = min(max(t, prev + MIN_WORD_FRAMES), total_len - MIN_WORD_FRAMES * (len(tokens) - ti))
                        labels[max(0, t)] = tok
                        prev = t
                    cuts = sorted(set(edges).union(labels))
                    for a, b in zip(cuts, cuts[1:]):
                        idx = int(edges.searchsorted(a, side="right")) - 1
                        ns, _, midi = ov[idx]
                        st = ns + a - int(edges[idx])
                        en = ns + b - int(edges[idx])
                        if output and st < output[-1][1]:
                            st = output[-1][1]
                        if en <= st:
                            continue
                        output.append((st, en, midi, labels.get(a, "~")))
    return output, line_breaks


def _align_line_synced(notes, rich_lines: list[LyricLine], *, romanized: bool):
    gated = gate_notes(notes, rich_lines)
    fallback_midi = round(float(np.median([m for _, _, m in gated])))
    lang = None
    if romanized:
        from romanize import detect_language, romanize as do_rom
        lang = detect_language([w.text for ln in rich_lines for w in ln.words])
    windows = _line_windows(rich_lines, gated)
    output = []
    line_breaks = set()

    for ln, (win_s, win_e) in zip(rich_lines, windows):
        tokens = []
        for w in ln.words:
            if romanized:
                tokens.extend(do_rom(w.text, lang).split() or [w.text])
            else:
                tokens.append(w.text)
        if not tokens:
            continue
        if output:
            line_breaks.add(len(output))
        ov = _slice_notes(gated, win_s, win_e)
        if not ov:
            midi = _nearest_midi(gated, win_s, fallback_midi)
            dur = max(len(tokens) * MIN_WORD_FRAMES, min(win_e - win_s, 35 * len(tokens)))
            for ti, tok in enumerate(tokens):
                a = win_s + dur * ti // len(tokens)
                b = max(a + 1, win_s + dur * (ti + 1) // len(tokens))
                if output and a < output[-1][1]:
                    a = output[-1][1]
                if b <= a:
                    b = a + 1
                output.append((a, b, midi, tok))
            continue

        spans = np.array([e - s for s, e, _ in ov])
        edges = np.r_[0, np.cumsum(spans)]
        total = int(edges[-1])
        if len(tokens) * MIN_WORD_FRAMES > total:
            # Too few voiced frames inside this line — expand gently across the line window.
            dur = max(len(tokens) * MIN_WORD_FRAMES, win_e - win_s)
            midi = ov[0][2]
            for ti, tok in enumerate(tokens):
                a = win_s + dur * ti // len(tokens)
                b = max(a + 1, win_s + dur * (ti + 1) // len(tokens))
                if output and a < output[-1][1]:
                    a = output[-1][1]
                if b <= a:
                    b = a + 1
                output.append((a, b, midi, tok))
            continue

        weights = np.array([_est_syllables(t) for t in tokens], dtype=np.float64)
        cum = np.r_[0.0, np.cumsum(weights[:-1])] / float(weights.sum())
        labels = {}
        prev = -MIN_WORD_FRAMES
        for ti, (tok, frac) in enumerate(zip(tokens, cum)):
            raw_t = frac * total
            edge = int(edges[np.argmin(np.abs(edges - raw_t))])
            t = edge if ti > 0 and abs(edge - raw_t) <= 8 else int(raw_t)
            t = min(max(t, prev + MIN_WORD_FRAMES if ti > 0 else 0), total - MIN_WORD_FRAMES * (len(tokens) - ti))
            labels[t] = tok
            prev = t
        cuts = sorted(set(edges).union(labels))
        last_word = None
        for a, b in zip(cuts, cuts[1:]):
            idx = int(edges.searchsorted(a, side="right")) - 1
            ns, _, midi = ov[idx]
            st = ns + a - int(edges[idx])
            en = ns + b - int(edges[idx])
            if output and st < output[-1][1]:
                st = output[-1][1]
            if en <= st:
                continue
            if a in labels:
                last_word = st
            elif last_word is not None and (st - output[-1][1] >= PAUSE_FRAMES or st - last_word >= LINE_FRAMES):
                last_word = None
            word = labels.get(a, "~" if last_word is not None else "♪")
            output.append((st, en, midi, word))

    return output, line_breaks


def _align_with_breaks(notes, recognized, lyrics, *, romanized=False):
    if not lyrics or not lyrics.strip():
        return align(notes, recognized, lyrics, romanized=romanized), None
    rich = parse_lyrics_rich(lyrics)
    if rich and all(ln.start is not None for ln in rich):
        total_words = sum(len(ln.words) for ln in rich)
        timed_words = sum(1 for ln in rich for w in ln.words if w.start is not None)
        if total_words > 0 and timed_words * 2 >= total_words:
            return _align_word_synced(notes, rich, romanized=romanized)
        return _align_line_synced(notes, rich, romanized=romanized)
    return align(notes, recognized, lyrics, romanized=romanized), None


def align(notes, recognized, lyrics, *, romanized=False):
    """Honor LRC times or match native words before converting their display text."""
    if lyrics and lyrics.strip():
        rich = parse_lyrics_rich(lyrics)
        if rich and all(ln.start is not None for ln in rich):
            total_words = sum(len(ln.words) for ln in rich)
            timed_words = sum(1 for ln in rich for w in ln.words if w.start is not None)
            if total_words > 0 and timed_words * 2 >= total_words:
                aligned, _ = _align_word_synced(notes, rich, romanized=romanized)
                return aligned
            aligned, _ = _align_line_synced(notes, rich, romanized=romanized)
            return aligned

    spans = np.array([e - s for s, e, _ in notes])
    edges = np.r_[0, np.cumsum(spans)]
    capacity = edges[-1] // MIN_WORD_FRAMES
    native = []
    stamps = {}
    for stamp, line in parse_lyrics(lyrics):
        if stamp is not None:
            stamps[len(native)] = stamp
        native.extend(line.split())
        if len(native) > capacity:
            raise LyricsTooLong
    if not native:
        native = [word for word, _ in recognized]
        stamps = {i: point for i, (_, point) in enumerate(recognized)}
    elif not stamps and recognized:
        def clean(word):
            return re.sub(r"\W", "", word.casefold())
        matches = SequenceMatcher(None, [clean(w) for w in native],
                                  [clean(w) for w, _ in recognized], autojunk=False)
        for i, j, size in matches.get_matching_blocks():
            for k in range(size):
                if i + k:
                    stamps[i + k] = recognized[j + k][1]
    if not native:
        return [(s, e, midi, "♪") for s, e, midi in notes]
    starts = np.array([s for s, _, _ in notes])
    anchors = {0: 0}
    text = []
    if romanized:
        from romanize import detect_language, romanize as do_rom
        language = detect_language(native)
    for i, word in enumerate(native):
        if i in stamps:
            point = stamps[i]
            idx = max(0, starts.searchsorted(point, side="right") - 1)
            anchors[len(text)] = edges[idx] + min(max(0, point - starts[idx]), spans[idx])
        if romanized:
            text.extend(do_rom(word, language).split() or [word])
        else:
            text.append(word)
        if len(text) > capacity:
            raise LyricsTooLong
    anchors[len(text)] = int(edges[-1])
    keys = sorted(anchors)
    times = np.interp(np.arange(len(text)), keys, [anchors[x] for x in keys])
    labels = {}
    previous = -MIN_WORD_FRAMES
    for i, (word, time_val) in enumerate(zip(text, times)):
        edge = edges[np.argmin(abs(edges - time_val))]
        t = int(edge if i not in anchors and abs(edge - time_val) <= 8 else time_val)
        t = min(max(t, previous + MIN_WORD_FRAMES), edges[-1] - MIN_WORD_FRAMES * (len(text) - i))
        labels[t] = word
        previous = t
    cuts = sorted(set(edges).union(labels))
    output = []
    last_word = None
    for a, b in zip(cuts, cuts[1:]):
        idx = edges.searchsorted(a, side="right") - 1
        s, _, midi = notes[idx]
        start = s + a - edges[idx]
        if a in labels:
            last_word = start
        elif last_word is not None and (start - output[-1][1] >= PAUSE_FRAMES or start - last_word >= LINE_FRAMES):
            last_word = None
        word = labels.get(a, "~" if last_word is not None else "♪")
        output.append((start, s + b - edges[idx], midi, word))
    return output


def render(notes, audio, title, artist, bpm, *, line_breaks=None, no_lyrics=False):
    grid = bpm * 6
    lines = [f"#TITLE:{title}", f"#ARTIST:{artist}", f"#MP3:{audio.name}",
             f"#BPM:{grid}", "#GAP:0"]
    if no_lyrics:
        lines.append("#NOLYRICS:1")
    previous = 0
    line_start = notes[0][0] if notes else 0
    pause = PAUSE_FRAMES * grid / 1500
    breaks = set(line_breaks) if line_breaks else set()
    for idx, (s, e, midi, word) in enumerate(notes):
        start = max(previous, round((s - 0.5) * grid / 1500))
        end = max(start + 1, round((e - 0.5) * grid / 1500))
        need_break = previous and (
            idx in breaks or (word != "~" and (start - previous >= pause or s - line_start >= LINE_FRAMES))
        )
        if need_break:
            lines.append(f"- {previous}")
            line_start = s
        if no_lyrics:
            lines.append(f": {start} {end - start} {midi - 60}  ")
        else:
            space = "" if word == "~" else " "
            lines.append(f": {start} {end - start} {midi - 60} {space}{word}")
        previous = end
    return "\n".join(lines) + "\nE\n"


def audio_tags(audio):
    """Read metadata tags from any local audio or video-with-audio format."""
    if not audio.is_file():
        raise ValueError("Choose a local audio file.")
    ffmpeg = shutil.which("ffmpeg")
    probe = media_formats.find_ffprobe(ffmpeg)
    if probe:
        info = media_formats._ffprobe_json(probe, audio)
        if info and any(s.get("codec_type") == "audio" for s in info.get("streams") or []):
            return {
                k.lower(): v
                for section in [*(info.get("streams") or []), info.get("format") or {}]
                for k, v in (section.get("tags") or {}).items()
                if isinstance(v, str)
            }
    fb = media_formats.probe_fallback_audio(audio, ffmpeg)
    if fb:
        return {k.lower(): str(v) for k, v in (fb.get("tags") or {}).items() if v}
    return {}


def local_lyrics(audio, tags=None, duration=1200):
    sidecar = audio.with_suffix(".lrc")
    if not sidecar.exists():
        sidecar = audio.with_suffix(".LRC")
    if sidecar.is_file() and not sidecar.is_symlink() and sidecar.stat().st_size <= 2_000_000:
        try:
            text = sidecar.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeDecodeError):
            text = ""
        if usable_lyrics(text, duration):
            return {"lyrics": text, "status": "Using local .lrc lyrics.", "provider": "Local .lrc",
                    "sync": "line" if LRC_TIME.search(text) else "plain"}
    if tags is None:
        tags = audio_tags(audio)
    embedded = [value for key, value in tags.items()
                if re.fullmatch(r"(?:(?:un)?synced[ _-]?)?lyrics(?:[-:].*)?|uslt|sylt", key)
                and usable_lyrics(value, duration)]
    if embedded:
        text = max(embedded, key=lambda value: bool(LRC_TIME.search(value)))
        return {"lyrics": text.strip(), "status": "Using embedded lyrics.", "provider": "Embedded tags",
                "sync": "line" if LRC_TIME.search(text) else "plain"}
    return {"lyrics": "", "status": "", "provider": "", "sync": ""}


def track_info(audio, data, tags=None):
    if tags is None:
        tags = audio_tags(audio)
    duration = core.probe_duration(audio)
    if not 0 < duration <= 1200:
        raise ValueError("Choose a single track up to 20 minutes long.")
    artist, _, title = audio.stem.rpartition(" - ")

    def field(key, default):
        return " ".join((data.get(key, "").strip() or tags.get(key, "").strip() or default).split())

    return field("artist", artist), field("title", title), duration


def usable_lyrics(text, duration, *, timed=False):
    if (not isinstance(text, str) or len(text) > 120_000 or re.search(r"[\x00\ud800-\udfff]", text)
            or re.search(r"(?im)^\s*(?:https?://|www\.)", text)):
        return False
    lines = parse_lyrics(text)
    return (any(any(c.isalnum() for c in line) for _, line in lines)
            and (not timed or any(t is not None for t, _ in lines))
            and all(t is None or t < (duration + 5.0) * 100 for t, _ in lines))


def search_lyrics(artist, title, duration, *, extra=True, progress=None):
    """Query all free zero-key online lyrics providers in parallel."""
    del extra  # All free providers are now always enabled.
    return lyrics_providers.search_all_providers(artist, title, duration, progress=progress)


def lookup(audio: Path, data, *, progress=None):
    artist, title, duration = track_info(audio, data)
    return search_lyrics(artist, title, duration, progress=progress)


def _fmt_cs_tag(cs: int) -> str:
    cs = max(0, int(cs))
    mins, rem = divmod(cs, 6000)
    secs, frac = divmod(rem, 100)
    return f"{mins:02d}:{secs:02d}.{frac:02d}"


def extract_pack_chart(pack: Path, song_id: str, duration_ms: int) -> tuple[list[list[int]], str, int]:
    """Read existing P1 vocal notes, timed Enhanced LRC lyrics, and BPM from a packaged song."""
    import json
    import preview

    described = preview.describe(pack, song_id, duration_ms)
    p1 = [n for n in described.get("notes", []) if n.get("player", 1) == 1]
    notes: list[list[int]] = []
    by_line: dict[int, list[dict]] = {}
    for n in p1:
        s_cs = max(0, round(n["start"] / 10))
        e_cs = max(s_cs + 1, round(n["end"] / 10))
        if notes and s_cs < notes[-1][1]:
            s_cs = notes[-1][1]
            e_cs = max(s_cs + 1, e_cs)
        notes.append([s_cs, e_cs, int(n["pitch"])])
        by_line.setdefault(int(n.get("line", 0)), []).append(n)

    lrc_lines: list[str] = []
    for line_idx in sorted(by_line):
        items = by_line[line_idx]
        words_out: list[tuple[int, int, str]] = []
        buf = ""
        w_start: int | None = None
        w_end = 0
        for item in items:
            raw = item.get("text") or ""
            if not raw or raw.strip() in ("", "♪", "~", "-"):
                if w_start is not None:
                    w_end = max(w_end, round(item.get("lyric_end", item["end"]) / 10))
                continue
            st = max(0, round(item["start"] / 10))
            en = max(st + 1, round(item.get("lyric_end", item["end"]) / 10))
            if w_start is None:
                w_start = st
            buf += raw
            w_end = max(w_end, en)
            if raw.endswith(" "):
                cleaned = buf.strip()
                if cleaned and cleaned != "♪":
                    words_out.append((w_start, w_end, cleaned))
                buf = ""
                w_start = None
                w_end = 0
        if buf.strip() and buf.strip() != "♪" and w_start is not None:
            words_out.append((w_start, w_end, buf.strip()))
        if words_out:
            line_start = words_out[0][0]
            line_end = words_out[-1][1]
            segs = [f"<{_fmt_cs_tag(ws)}>{w}" for ws, _we, w in words_out]
            lrc_lines.append(f"[{_fmt_cs_tag(line_start)}]" + " ".join(segs) + f"<{_fmt_cs_tag(line_end)}>")

    bpm = 120
    beats_path = pack / "Songs" / "beats" / f"{song_id}.json"
    if beats_path.is_file():
        try:
            beats_data = json.loads(beats_path.read_text(encoding="utf-8"))
            val = int(round(float(beats_data["bpm"][0]["value"])))
            if 40 <= val <= 240:
                bpm = val
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            pass

    return notes, "\n".join(lrc_lines), bpm


def resync_lyrics(audio: Path, existing_notes: list, bpm: int, models: Path, data: dict, *, progress=None) -> dict:
    """Keep existing vocal pitch notes, fetch synced lyrics online, and realign."""
    if not existing_notes:
        raise ValueError("This song has no existing vocal notes to resync. Use Rescan vocals & resync lyrics instead.")
    tags = audio_tags(audio)
    artist, title, duration = track_info(audio, data, tags)
    no_lyrics = bool(data.get("no_lyrics", False))
    user_lyrics = data.get("lyrics", "").strip()
    romanized = bool(data.get("romanize", False))
    notes = [[int(s), int(e), int(m)] for s, e, m in existing_notes]

    if no_lyrics:
        if progress:
            progress(0.85, "Building lyricsless chart", f"{len(notes)} existing pitch notes")
        aligned = [(s, e, midi, " ") for s, e, midi in notes]
        chart = render(aligned, audio, title, artist or "Unknown artist", bpm, no_lyrics=True)
        if progress:
            progress(1.0, "Draft ready", f"{len(aligned)} notes · no lyrics")
        return {
            "chart": chart,
            "notes": len(aligned),
            "bpm": bpm,
            "words": 0,
            "status": "Lyricsless pitch chart ready (existing vocals kept).",
            "credit": {},
            "provider": "",
            "sync": "",
            "no_lyrics": True,
        }

    if user_lyrics:
        sync_kind = "word" if WORD_TIME.search(user_lyrics) else ("line" if LRC_TIME.search(user_lyrics) else "plain")
        credit = data.get("credit") or {}
        prov = "Unison" if isinstance(credit, dict) and credit.get("song") else "Manual"
        source = {"lyrics": user_lyrics, "status": "Using supplied lyrics.",
                  "provider": prov, "sync": sync_kind, "credit": credit}
    else:
        if not (artist and title):
            raise ValueError("Enter both Artist and Title to fetch synced lyrics online.")
        if progress:
            progress(0.10, "Fetching synced lyrics online", f"{artist} - {title}")
        source = search_lyrics(
            artist, title, duration,
            progress=(lambda v, st, det="": progress(0.10 + 0.65 * v, st, det)) if progress else None,
        )

    lyrics = (source or {}).get("lyrics", "").strip()
    if not lyrics:
        raise ValueError(
            "No online lyrics found for this artist and title. "
            "Check the artist/title spelling, paste lyrics manually, or use Rescan vocals & resync lyrics."
        )

    status = (source or {}).get("status", "")
    words = []
    if not LRC_TIME.search(lyrics):
        # Plain lyrics: use local Whisper over the existing vocal segments when models are available.
        try:
            import sherpa_onnx  # noqa: F401
            if models.is_dir() and all((models / f).is_file() for f in MODELS[2:]):
                if progress:
                    progress(0.65, "Timing plain lyrics against audio", "Running local word alignment")
                voice, _, _ = decode_stems(audio, models, bool(data.get("isolate", True))
                                           and all((models / f).is_file() for f in MODELS[:2]))
                words = transcribe(voice, notes, models, progress=progress)
                voiced = sum(end - start for start, end, _ in notes)
                if len(words) > voiced // MIN_WORD_FRAMES or not any(c.isalnum() for w, _ in words for c in w):
                    words = []
        except Exception:
            words = []

    if progress:
        progress(0.88, "Aligning synced lyrics to vocal notes", f"{len(notes)} existing notes")

    aligned, line_breaks = _align_with_breaks(notes, words, lyrics, romanized=romanized)
    if source.get("sync") == "word":
        status += " Word-level timing (existing vocals kept)."
    elif LRC_TIME.search(lyrics):
        status += " Line-synced & gated (existing vocals kept)."
    else:
        status += " Aligned to existing vocals."

    chart = render(aligned, audio, title, artist or "Unknown artist", bpm, line_breaks=line_breaks)
    if progress:
        progress(1.0, "Draft ready", status)
    return {
        "chart": chart,
        "notes": len(aligned),
        "bpm": bpm,
        "words": sum(n[3] not in ("~", "♪", " ") for n in aligned),
        "status": status.strip(),
        "credit": source.get("credit", {}),
        "provider": source.get("provider", ""),
        "sync": source.get("sync", ""),
        "no_lyrics": False,
    }


def generate(audio, models, data, *, progress=None):
    tags = audio_tags(audio)
    artist, title, duration = track_info(audio, data, tags)
    no_lyrics = bool(data.get("no_lyrics", False))
    user_lyrics = data.get("lyrics", "").strip()
    force_online = data.get("online", True) is not False

    # Start online multi-provider lyrics lookup in parallel with vocal separation!
    lyrics_pool = None
    online_future = None
    if not no_lyrics and not user_lyrics and force_online and artist and title:
        lyrics_pool = ThreadPoolExecutor(max_workers=1)
        online_future = lyrics_pool.submit(search_lyrics, artist, title, duration)

    try:
        voice, accomp_env, raw_env = decode_stems(audio, models, data.get("isolate", True), progress=progress)
        if progress:
            progress(0.58, "Tracking vocal pitch", "Analyzing melody & filtering non-vocal sounds")
        pitch, _ = pitch_track(voice, accomp_env=accomp_env, raw_env=raw_env)
        bpm = tempo(voice)
        notes = detect_notes(pitch)

        if no_lyrics:
            if progress:
                progress(0.92, "Building lyricsless chart", f"{len(notes)} pitch notes")
            aligned = [(s, e, midi, " ") for s, e, midi in notes]
            chart = render(aligned, audio, title, artist or "Unknown artist", bpm, no_lyrics=True)
            if progress:
                progress(1.0, "Draft ready", f"{len(aligned)} notes · no lyrics")
            return {
                "chart": chart,
                "notes": len(aligned),
                "bpm": bpm,
                "words": 0,
                "status": "Lyricsless pitch chart ready.",
                "credit": {},
                "provider": "",
                "sync": "",
                "no_lyrics": True,
            }

        source = None
        if user_lyrics:
            source = {"lyrics": user_lyrics, "status": "Using pasted lyrics.",
                      "provider": "Manual", "sync": "line" if LRC_TIME.search(user_lyrics) else "plain", "credit": {}}
        else:
            if online_future is not None:
                if progress:
                    progress(0.64, "Waiting for online lyrics", "Finishing multi-provider lookup")
                try:
                    online_res = online_future.result()
                except Exception:
                    online_res = {"lyrics": "", "status": "Online lyrics lookup failed.", "provider": "", "sync": "", "credit": {}}
            else:
                online_res = {"lyrics": "", "status": "", "provider": "", "sync": "", "credit": {}}

            local_res = local_lyrics(audio, tags, duration)
            if online_res.get("lyrics") and online_res.get("sync") in ("word", "line"):
                source = online_res
            elif local_res.get("lyrics") and local_res.get("sync") == "line":
                source = local_res
            elif online_res.get("lyrics"):
                source = online_res
            elif local_res.get("lyrics"):
                source = local_res
            else:
                source = online_res

        lyrics = (source or {}).get("lyrics", "").strip()
        status = (source or {}).get("status", "")
        voiced = sum(end - start for start, end, _ in notes)
        capacity = voiced // MIN_WORD_FRAMES
        words = []

        # Skip Whisper completely whenever we already have synced lyrics!
        if not LRC_TIME.search(lyrics):
            try:
                words = transcribe(voice, notes, models, progress=progress)
                if len(words) > capacity or not any(c.isalnum() for word, _ in words for c in word):
                    words = []
                    if not lyrics:
                        status = (status + " " if status else "") + "No usable transcribed words."
                elif not lyrics:
                    status = "Local transcription."
            except Exception:
                words = []
                if not lyrics:
                    status = (status + " " if status else "") + "Local transcription failed."

        if progress:
            progress(0.90, "Aligning lyrics to vocal notes", f"{len(notes)} notes detected")

        romanized = data.get("romanize", False)
        line_breaks = None
        try:
            aligned, line_breaks = _align_with_breaks(notes, words, lyrics, romanized=romanized)
        except LyricsTooLong:
            if user_lyrics or not lyrics:
                raise
            lyrics, status = "", "Found lyrics are too long for the detected vocal."
            aligned, line_breaks = _align_with_breaks(notes, words, lyrics, romanized=romanized)

        if not lyrics:
            if not words:
                status = (status + " No lyrics found. Paste lyrics or toggle lyricsless.").strip()
            else:
                status = (status + " Check words in draft.").strip()
        elif source.get("sync") == "word":
            status += " Word-level timing."
        elif LRC_TIME.search(lyrics):
            status += " Line-synced & gated."

        chart = render(aligned, audio, title, artist or "Unknown artist", bpm, line_breaks=line_breaks)
        if progress:
            progress(1.0, "Draft ready", status)
        return {
            "chart": chart,
            "notes": len(aligned),
            "bpm": bpm,
            "words": sum(n[3] not in ("~", "♪", " ") for n in aligned),
            "status": status,
            "credit": source.get("credit", {}) if lyrics else {},
            "provider": source.get("provider", "") if lyrics else "",
            "sync": source.get("sync", "") if lyrics else "",
            "no_lyrics": False,
        }
    finally:
        if lyrics_pool is not None:
            lyrics_pool.shutdown(wait=False, cancel_futures=True)


def events(song):
    clock = core.make_clock(song["tags"])
    return [(clock(n["start"]), clock(n["start"] + n["length"]), n["pitch"] + core.MIDI_OFFSET)
            for n in song["notes"] if n["kind"] != "F" and n["player"] == 1]


def compare(detected, reference):
    """One-to-one exact MIDI matches with onset and end within 50 ms."""
    matched = 0
    remaining = list(reference)
    for start, end, midi in detected:
        for i, (s, e, m) in enumerate(remaining):
            if m == midi and max(abs(s - start), abs(e - end)) <= 0.050001:
                remaining.pop(i)
                matched += 1
                break
    return {"matched": matched, "detected": len(detected), "reference": len(reference),
            "f1": round(200 * matched / max(1, len(detected) + len(reference)), 2)}

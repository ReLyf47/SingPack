"""Turn local audio into an editable, single-voice UltraStar draft."""

import json
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from difflib import SequenceMatcher
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import letssing as core

RATE = 16000
HOP = 160  # Analysis times are in hundredths of a second.
MIN_WORD_FRAMES = 3
MODELS = ("vocals.fp16.onnx", "accompaniment.fp16.onnx", "tiny-encoder.int8.onnx",
          "tiny-decoder.int8.onnx", "tiny-tokens.txt")


def decode(audio, models, isolate):
    """Separate in short blocks so a long track doesn't exhaust memory."""
    ffmpeg = core.require_ffmpeg()
    if not isolate:
        raw = subprocess.check_output([ffmpeg, "-v", "error", "-i", str(audio), "-vn",
                                       "-ac", "1", "-ar", str(RATE), "-f", "f32le", "pipe:1"],
                                      stdin=subprocess.DEVNULL)
        return np.frombuffer(raw, dtype="<f4")
    import sherpa_onnx as so
    config = so.OfflineSourceSeparationConfig(model=so.OfflineSourceSeparationModelConfig(
        spleeter=so.OfflineSourceSeparationSpleeterModelConfig(
            vocals=str(models / MODELS[0]), accompaniment=str(models / MODELS[1])),
        num_threads=2))
    if not config.validate():
        raise ValueError("The vocal separation models are missing or damaged.")
    separator = so.OfflineSourceSeparation(config)
    with tempfile.TemporaryDirectory() as folder:
        mono = Path(folder) / "voice.f32"
        cmd = [ffmpeg, "-v", "error", "-i", str(audio), "-vn", "-ac", "2", "-ar", "44100",
               "-f", "f32le", "pipe:1"]
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as process, \
                mono.open("wb") as out:
            while block := process.stdout.read(44100 * 10 * 8):
                stereo = np.frombuffer(block, dtype="<f4").reshape(-1, 2).T.copy()
                count = stereo.shape[1]
                if count < 44100:
                    stereo = np.pad(stereo, ((0, 0), (0, 44100-count)))
                streams = separator.process(sample_rate=44100, samples=stereo)
                voice = np.asarray(streams.stems[0].data, dtype="<f4")
                out.write(voice.mean(axis=0)[:count].tobytes())
            if process.wait():
                raise ValueError("FFmpeg could not decode this recording.")
        raw = subprocess.check_output([ffmpeg, "-v", "error", "-f", "f32le", "-ac", "1",
                                       "-ar", "44100", "-i", str(mono), "-ar", str(RATE),
                                       "-f", "f32le", "pipe:1"], stdin=subprocess.DEVNULL)
    return np.frombuffer(raw, dtype="<f4")


def pitch_track(samples):
    """McLeod normalized autocorrelation with sub-sample peak interpolation."""
    if len(samples) < RATE // 10 or not np.isfinite(samples).all():
        raise ValueError("No usable audio samples.")
    frames = sliding_window_view(np.pad(samples, 512), 1024)[::HOP]
    energy = np.zeros(len(frames))
    pitch = np.zeros(len(frames))
    clarity = np.zeros(len(frames))
    for i in range(0, len(frames), 512):
        x = frames[i:i+512]
        x = x - x.mean(axis=1, keepdims=True)
        energy[i:i+len(x)] = (x[:, 432:592] ** 2).mean(axis=1)
        spectrum = np.fft.rfft(x, n=2048)
        correlation = np.fft.irfft(spectrum.real**2 + spectrum.imag**2)[:, :250]
        sums = np.pad(np.cumsum(x*x, axis=1), ((0, 0), (1, 0)))
        norm = sums[:, -1:] - sums[:, :250] + sums[:, :-251:-1]
        score = 2 * correlation / np.maximum(norm, 1e-9)
        middle = score[:, 1:-1]
        peaks = (middle > score[:, :-2]) & (middle >= score[:, 2:])
        peaks[:, :9] = False
        best = np.max(np.where(peaks, middle, 0), axis=1)
        clarity[i:i+len(x)] = best
        # Prefer the shortest strong period over integer multiples.
        lag = 1 + np.argmax(peaks & (middle >= best[:, None] * .91), axis=1)
        rows = np.arange(len(x))
        a, b, c = (score[rows, lag+k] for k in (-1, 0, 1))
        offset = np.clip((c-a) / np.maximum(2*(2*b-a-c), 1e-9), -.5, .5)
        midi = 69 + 12 * np.log2(RATE / (440 * (lag + offset)))
        pitch[i:i+len(x)] = np.where(best >= .64, midi, 0)
    local_peak = sliding_window_view(np.pad(energy, 20), 41).max(axis=1)
    active = energy >= np.maximum(max(1e-9, np.percentile(energy, 95) * .0015), local_peak * .025)
    pitch[~active] = 0
    # A separator can erase the melody on a track that is already highly periodic.
    isolated = np.any(active) and np.mean(clarity[active] > .94) > .8
    return np.median(sliding_window_view(np.pad(pitch, 3), 7), axis=1), isolated


def detect_notes(pitch):
    """Keep stable notes, merging brief vibrato excursions around a sustained pitch."""
    notes = []
    start = 0
    while start < len(pitch):
        if not pitch[start]:
            start += 1
            continue
        end = start + 1
        while end < len(pitch) and pitch[end]:
            if abs(pitch[end] - pitch[start]) > .85:
                if abs(np.median(pitch[end:end+6]) - pitch[start]) > .85:
                    break
            end += 1
        if end - start >= 6:
            midi = round(float(np.median(pitch[start:end])))
            if notes and start - notes[-1][1] <= 4 and notes[-1][2] == midi:
                notes[-1][1] = end
            else:
                notes.append([start, end, midi])
        start = end
    if not notes:
        raise ValueError("No stable pitches detected. Try a clear solo vocal or disable vocal separation.")
    return notes


def tempo(samples):
    """Estimate the pulse from spectral changes in the recording."""
    frames = sliding_window_view(samples, 512)[::HOP]
    flux = []
    for i in range(0, len(frames), 1024):
        x = frames[i:i+1025] * np.hanning(512)
        mag = np.log1p(np.abs(np.fft.rfft(x)))
        flux.extend(np.maximum(0, np.diff(mag, axis=0)).sum(axis=1))
    if len(flux) < 300:
        return 120
    onset = np.asarray(flux) - np.mean(flux)
    corr = np.fft.irfft(abs(np.fft.rfft(onset, n=len(onset)*2))**2)
    lags = np.arange(32, 91)
    scores = corr[lags] + .35 * corr[2*lags]
    if scores.max() < .1 * corr[0] or not corr[0]:
        return 120
    return round(6000 / lags[scores.argmax()])


def transcribe(samples, notes, models):
    """Break near pauses so each phrase fits in Whisper's 30-second window."""
    if not all((models / name).is_file() for name in MODELS[2:]):
        raise ValueError("The local transcription models are missing.")
    import sherpa_onnx as so
    recognizer = so.OfflineRecognizer.from_whisper(
        encoder=str(models / MODELS[2]), decoder=str(models / MODELS[3]),
        tokens=str(models / MODELS[4]), num_threads=2, language="",
        enable_segment_timestamps=True)
    words = []
    start = max(0, notes[0][0] - 35)
    while start < notes[-1][1]:
        stop = min(start+2500, notes[-1][1]+40)
        if stop < notes[-1][1]:
            gaps = [(b[0]-a[1], (a[1]+b[0])//2) for a, b in zip(notes, notes[1:])
                    if start+1400 < (a[1]+b[0])//2 <= stop]
            if gaps:
                stop = max(gaps)[1]
        clip = samples[start*HOP:stop*HOP]
        if any(s < stop and e > start for s, e, _ in notes) and len(clip):
            stream = recognizer.create_stream()
            stream.accept_waveform(RATE, clip / max(.01, float(abs(clip).max())))
            recognizer.decode_stream(stream)
            r = stream.result
            segments = list(zip(r.segment_texts, r.segment_timestamps, r.segment_durations))
            for text, offset, duration in segments or [(r.text, 0, (stop-start)/100)]:
                line = [w for w in re.sub(r"\[.*?\]|[♪♫]", "", text).split()
                        if any(c.isalnum() for c in w)]
                left = start + round(offset*100)
                right = min(stop, left + round(duration*100))
                if right <= left:
                    continue
                words.extend((w, left + (right-left)*i//len(line)) for i, w in enumerate(line))
        start = stop
    return words


def align(notes, recognized, lyrics):
    """Use recognized words as anchors for supplied lyrics. Preserve all detected notes."""
    text = lyrics.split() or [w for w, _ in recognized]
    spans = np.array([e-s for s, e, _ in notes])
    edges = np.r_[0, np.cumsum(spans)]
    if not text:
        return [(s, e, midi, "♪") for s, e, midi in notes]
    if len(text) * MIN_WORD_FRAMES > edges[-1]:
        raise ValueError("Too many words for the detected vocal. Check the lyrics or try a cleaner track.")
    starts = np.array([s for s, _, _ in notes])
    anchors = {0: 0, len(text): int(edges[-1])}
    def clean(word):
        return re.sub(r"\W", "", word.casefold())
    matches = SequenceMatcher(None, [clean(w) for w in text],
                              [clean(w) for w, _ in recognized], autojunk=False)
    for i, j, size in matches.get_matching_blocks():
        for k in range(size):
            point = recognized[j+k][1]
            idx = max(0, starts.searchsorted(point, side="right") - 1)
            if i+k:
                anchors[i+k] = edges[idx] + min(max(0, point-starts[idx]), spans[idx])
    keys = sorted(anchors)
    times = np.interp(np.arange(len(text)), keys, [anchors[x] for x in keys])
    # Snap onsets to nearby pitch changes. Repeated pitches can still carry new words.
    labels = {}
    previous = -MIN_WORD_FRAMES
    for i, (word, time) in enumerate(zip(text, times)):
        edge = edges[np.argmin(abs(edges-time))]
        t = int(edge if abs(edge-time) <= 8 else time)
        t = min(max(t, previous + MIN_WORD_FRAMES), edges[-1] - MIN_WORD_FRAMES*(len(text)-i))
        labels[t] = word
        previous = t
    cuts = sorted(set(edges).union(labels))
    output = []
    for a, b in zip(cuts, cuts[1:]):
        idx = edges.searchsorted(a, side="right") - 1
        s, _, midi = notes[idx]
        output.append((s+a-edges[idx], s+b-edges[idx], midi, labels.get(a, "~")))
    return output


def render(notes, audio, title, artist, bpm):
    # A denser UltraStar beat grid keeps the timing resolution under 40 ms.
    grid = bpm * 6
    lines = [f"#TITLE:{title}", f"#ARTIST:{artist}", f"#MP3:{audio.name}",
             f"#BPM:{grid}", "#GAP:0"]
    previous = 0
    line_start = 0
    for s, e, midi, word in notes:
        # A transition is halfway between consecutive 10 ms frame centers.
        start = max(previous, round((s-.5)*grid/1500))
        end = max(start+1, round((e-.5)*grid/1500))
        if previous and (start-previous >= grid/30 or s-line_start >= 550):
            lines.append(f"- {previous}")
            line_start = s
        space = "" if word == "~" else " "
        lines.append(f": {start} {end-start} {midi-60} {space}{word}")
        previous = end
    return "\n".join(lines) + "\nE\n"


def track_info(audio, data):
    if not audio.is_file() or audio.suffix.lower() not in (".mp3", ".wav", ".ogg", ".flac", ".m4a"):
        raise ValueError("Choose a local MP3, WAV, Ogg, FLAC or M4A file.")
    duration = core.probe_duration(audio)
    if not 0 < duration <= 1200:
        raise ValueError("Choose a single track up to 20 minutes long.")
    artist, _, title = audio.stem.rpartition(" - ")
    tags = {}
    if shutil.which("ffprobe"):
        result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=artist,title",
                                 "-of", "json", str(audio)], capture_output=True, stdin=subprocess.DEVNULL)
        if result.returncode == 0:
            tags = {k.lower(): v for k, v in json.loads(result.stdout).get("format", {}).get("tags", {}).items()}

    def field(key, default):
        return " ".join((data.get(key, "").strip() or tags.get(key, "").strip() or default).split())

    return field("artist", artist), field("title", title), duration


_retry_at = 0


def search_lyrics(artist, title, duration):
    """Send only the artist and title. Check the recording length locally."""
    global _retry_at
    if not artist or not title or artist.casefold() == "unknown artist":
        return {"lyrics": "", "status": "Enter the artist and title to look up lyrics."}
    if any(re.search(r"(^|\s)(?:[A-Za-z]:|~|\.{1,2})?[/\\]|file://", value, re.I)
           for value in (artist, title)):
        return {"lyrics": "", "status": "Enter the artist and title without file paths."}
    if time.monotonic() < _retry_at:
        return {"lyrics": "", "status": "LRCLIB is busy. Try again later."}
    try:
        query = urlencode({"artist_name": artist, "track_name": title})
        request = Request("https://lrclib.net/api/search?" + query,
                          headers={"User-Agent": "SingPack/1.1.0 (desktop karaoke chart editor)"})
        with urlopen(request, timeout=8) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("Search result too large.")
            records = json.loads(raw)
        if not isinstance(records, list):
            raise ValueError("Invalid search result.")
    except (OSError, HTTPException, ValueError, RecursionError) as exc:
        if isinstance(exc, HTTPError) and exc.code == 429:
            delay = (exc.headers or {}).get("Retry-After", "")
            _retry_at = time.monotonic() + (int(delay) if delay.isdecimal() and len(delay) < 9 else 60)
        return {"lyrics": "", "status": "LRCLIB unavailable. Try again later."}

    def normalized(value):
        return unicodedata.normalize("NFKC", " ".join(value.split())).casefold() if isinstance(value, str) else ""

    best, distance = "", float("inf")
    for record in records:
        if not isinstance(record, dict) or record.get("instrumental"):
            continue
        length = record.get("duration")
        text = record.get("plainLyrics")
        if (type(length) in (int, float) and duration - 2 <= length <= duration + 2
                and normalized(record.get("artistName")) == normalized(artist)
                and normalized(record.get("trackName")) == normalized(title)
                and isinstance(text, str) and any(c.isalnum() for c in text)
                and not re.search(r"[\x00\ud800-\udfff]", text)):
            if abs(length - duration) < distance:
                distance = abs(length - duration)
                best = text.strip()
    if not best:
        return {"lyrics": "", "status": "No matching plain lyrics found on LRCLIB."}
    return {"lyrics": best, "status": "Found matching lyrics on LRCLIB. Review them before saving."}


def lookup(audio: Path, data):
    return search_lyrics(*track_info(audio, data))


def generate(audio, models, data):
    artist, title, duration = track_info(audio, data)
    voice = decode(audio, models, False)
    pitch, isolated = pitch_track(voice)
    bpm = tempo(voice)
    if data.get("isolate", True) and not isolated:
        voice = decode(audio, models, True)
        pitch, _ = pitch_track(voice)
    notes = detect_notes(pitch)
    lyrics = data.get("lyrics", "").strip()
    capacity = sum(end-start for start, end, _ in notes) // MIN_WORD_FRAMES
    try:
        words = transcribe(voice, notes, models)
        status = "Local transcription."
        if len(words) > capacity or not any(c.isalnum() for word, _ in words for c in word):
            words = []
            status = "No usable words detected."
    except Exception:
        # A failed speech model must not discard the pitch analysis.
        words = []
        status = "Local transcription failed."
    if lyrics:
        status = "Using supplied lyrics."
    elif not words and data.get("online") is True:
        match = search_lyrics(artist, title, duration)
        lyrics, status = match["lyrics"], match["status"]
        if len(lyrics.split()) > capacity:
            lyrics, status = "", "LRCLIB lyrics are too long for the detected notes."
    if not lyrics and not words:
        status += " Notes kept without lyrics."
    aligned = align(notes, words, lyrics)
    return {"chart": render(aligned, audio, title, artist or "Unknown artist", bpm),
            "notes": len(aligned), "bpm": bpm, "words": len(lyrics.split()) if lyrics else len(words),
            "status": status}


def events(song):
    clock = core.make_clock(song["tags"])
    return [(clock(n["start"]), clock(n["start"]+n["length"]), n["pitch"]+core.MIDI_OFFSET)
            for n in song["notes"] if n["kind"] != "F" and n["player"] == 1]


def compare(detected, reference):
    """One-to-one exact MIDI matches with onset and end within 50 ms."""
    matched = 0
    remaining = list(reference)
    for start, end, midi in detected:
        for i, (s, e, m) in enumerate(remaining):
            if m == midi and max(abs(s-start), abs(e-end)) <= .050001:
                remaining.pop(i)
                matched += 1
                break
    return {"matched": matched, "detected": len(detected), "reference": len(reference),
            "f1": round(200*matched / max(1, len(detected)+len(reference)), 2)}

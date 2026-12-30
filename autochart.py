"""Turn local audio into an editable, single-voice UltraStar draft."""

import json
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import letssing as core

RATE = 16000
HOP = 160  # Analysis times are in hundredths of a second.
MIN_WORD_FRAMES = 3
LINE_FRAMES = 550
PAUSE_FRAMES = 50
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


LRC_TIME = re.compile(r"[\[<](\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?[\]>]")


class LyricsTooLong(ValueError):
    def __init__(self):
        super().__init__("Too many words for the detected vocal. Check the lyrics or try a cleaner track.")


def parse_lyrics(text):
    """Return (10 ms frame or None, text) pairs for plain, line or word timed lyrics."""
    offset = re.search(r"\[offset:\s*([+-]?\d{1,9})\s*\]", text, re.I)
    shift = int(offset[1]) if offset else 0
    lines = []
    for line in text.lstrip("\ufeff").replace("\x00", "").splitlines():
        stamps = []
        end = 0
        for tag in LRC_TIME.finditer(line):
            part = line[end:tag.start()].strip()
            if part and not re.fullmatch(r"\[.*\]", part):
                lines.extend((stamp, part) for stamp in stamps or [None])
            # Repeated [mm:ss] tags share a line. A <mm:ss> tag starts a word.
            if part or tag[0].startswith("<"):
                stamps.clear()
            ms = (60 * int(tag[1]) + int(tag[2])) * 1000 + int((tag[3] or "").ljust(3, "0"))
            stamps.append(max(0, round((ms - shift) / 10)))
            end = tag.end()
        part = line[end:].strip()
        if part and not re.fullmatch(r"\[.*\]", part):
            lines.extend((stamp, part) for stamp in stamps or [None])
    if all(stamp is not None for stamp, _ in lines):
        lines.sort(key=lambda item: item[0])
    return lines


def align(notes, recognized, lyrics, *, romanized=False):
    """Honor LRC times or match native words before converting their display text."""
    spans = np.array([e-s for s, e, _ in notes])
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
                if i+k:
                    stamps[i+k] = recognized[j+k][1]
    if not native:
        return [(s, e, midi, "♪") for s, e, midi in notes]
    starts = np.array([s for s, _, _ in notes])
    anchors = {0: 0}
    text = []
    if romanized:
        from romanize import detect_language, romanize
        language = detect_language(native)
    for i, word in enumerate(native):
        if i in stamps:
            point = stamps[i]
            idx = max(0, starts.searchsorted(point, side="right") - 1)
            anchors[len(text)] = edges[idx] + min(max(0, point-starts[idx]), spans[idx])
        if romanized:
            text.extend(romanize(word, language).split() or [word])
        else:
            text.append(word)
        if len(text) > capacity:
            raise LyricsTooLong
    anchors[len(text)] = int(edges[-1])
    keys = sorted(anchors)
    times = np.interp(np.arange(len(text)), keys, [anchors[x] for x in keys])
    # Snap onsets to nearby pitch changes. Repeated pitches can still carry new words.
    labels = {}
    previous = -MIN_WORD_FRAMES
    for i, (word, time) in enumerate(zip(text, times)):
        edge = edges[np.argmin(abs(edges-time))]
        t = int(edge if i not in anchors and abs(edge-time) <= 8 else time)
        t = min(max(t, previous + MIN_WORD_FRAMES), edges[-1] - MIN_WORD_FRAMES*(len(text)-i))
        labels[t] = word
        previous = t
    cuts = sorted(set(edges).union(labels))
    output = []
    last_word = None
    for a, b in zip(cuts, cuts[1:]):
        idx = edges.searchsorted(a, side="right") - 1
        s, _, midi = notes[idx]
        start = s+a-edges[idx]
        if a in labels:
            last_word = start
        elif last_word is not None and (start-output[-1][1] >= PAUSE_FRAMES or start-last_word >= LINE_FRAMES):
            # A missed phrase should not stretch the previous syllable across a whole verse.
            last_word = None
        word = labels.get(a, "~" if last_word is not None else "♪")
        output.append((start, s+b-edges[idx], midi, word))
    return output


def render(notes, audio, title, artist, bpm):
    # A denser UltraStar beat grid keeps the timing resolution under 40 ms.
    grid = bpm * 6
    lines = [f"#TITLE:{title}", f"#ARTIST:{artist}", f"#MP3:{audio.name}",
             f"#BPM:{grid}", "#GAP:0"]
    previous = 0
    line_start = notes[0][0] if notes else 0
    pause = PAUSE_FRAMES * grid / 1500
    for s, e, midi, word in notes:
        # A transition is halfway between consecutive 10 ms frame centers.
        start = max(previous, round((s-.5)*grid/1500))
        end = max(start+1, round((e-.5)*grid/1500))
        if previous and word != "~" and (start-previous >= pause or s-line_start >= LINE_FRAMES):
            lines.append(f"- {previous}")
            line_start = s
        space = "" if word == "~" else " "
        lines.append(f": {start} {end-start} {midi-60} {space}{word}")
        previous = end
    return "\n".join(lines) + "\nE\n"


def audio_tags(audio):
    """Vorbis stores metadata on the audio stream, while MP3 usually uses format tags."""
    if not audio.is_file() or audio.suffix.lower() not in (".mp3", ".wav", ".ogg", ".flac", ".m4a"):
        raise ValueError("Choose a local MP3, WAV, Ogg, FLAC or M4A file.")
    if not shutil.which("ffprobe"):
        return {}
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                             "-show_entries", "format_tags:stream_tags", "-of", "json", str(audio)],
                            capture_output=True, stdin=subprocess.DEVNULL)
    if result.returncode:
        return {}
    info = json.loads(result.stdout)
    return {k.lower(): v for section in [*info.get("streams", []), info.get("format", {})]
            for k, v in section.get("tags", {}).items() if isinstance(v, str)}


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
            return {"lyrics": text, "status": "Using local .lrc lyrics."}
    if tags is None:
        tags = audio_tags(audio)
    embedded = [value for key, value in tags.items()
                if re.fullmatch(r"(?:(?:un)?synced[ _-]?)?lyrics(?:[-:].*)?|uslt|sylt", key)
                and usable_lyrics(value, duration)]
    if embedded:
        text = max(embedded, key=lambda value: bool(LRC_TIME.search(value)))
        return {"lyrics": text.strip(), "status": "Using embedded lyrics."}
    return {"lyrics": "", "status": ""}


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


_retry_at = {}


def lyric_request(provider, url):
    if time.monotonic() < _retry_at.get(provider, 0):
        return None
    try:
        request = Request(url, headers={"User-Agent": "SingPack/1.1.0 (desktop karaoke chart editor)"})
        with urlopen(request, timeout=6) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                return None
            return json.loads(raw)
    except HTTPError as exc:
        if exc.code == 404:
            return []
        if exc.code in (429, 503):
            delay = (exc.headers or {}).get("Retry-After", "")
            _retry_at[provider] = time.monotonic() + (int(delay) if delay.isdecimal() and len(delay) < 9 else 60)
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    return None


def ttml_lyrics(text):
    """Convert timed paragraphs to LRC so local files and Unison use the same alignment."""
    if "<!DOCTYPE" in text or re.search(r"[\x00\ud800-\udfff]", text):
        return ""
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        return ""
    lines = []
    for p in root.iterfind(".//{*}p"):
        words = " ".join("".join(p.itertext()).split())
        if not words:
            continue
        start = p.get("begin") or next((s.get("begin") for s in p if s.get("begin")), "")
        clock = re.fullmatch(r"(?:(?:(\d{1,2}):)?(\d{1,3}):)?(\d{1,6}(?:\.\d+)?)(ms|s)?", start)
        if clock:
            seconds = float(clock[3]) / (1000 if clock[4] == "ms" else 1)
            minutes = 60 * int(clock[1] or 0) + int(clock[2] or 0)
            mins, cs = divmod(minutes * 6000 + round(100 * seconds), 6000)
            words = f"[{mins:02}:{cs // 100:02}.{cs % 100:02}]{words}"
        lines.append(words)
    return "\n".join(lines)


def usable_lyrics(text, duration, *, timed=False):
    if (not isinstance(text, str) or len(text) > 100_000 or re.search(r"[\x00\ud800-\udfff]", text)
            or re.search(r"(?im)^\s*(?:https?://|www\.)", text)):
        return False
    lines = parse_lyrics(text)
    return (any(any(c.isalnum() for c in line) for _, line in lines)
            and (not timed or any(t is not None for t, _ in lines))
            and all(t is None or t < duration * 100 for t, _ in lines))


def search_lyrics(artist, title, duration, *, extra=False):
    """Prefer verified timed lyrics. Additional providers are opt-in."""
    title = re.sub(r"\s*[\[(]official (?:music )?video[\])]$", "", title, flags=re.I).strip()
    if not artist or not title or artist.casefold() == "unknown artist":
        return {"lyrics": "", "status": "Enter the artist and title to look up lyrics."}
    if any(re.search(r"(^|\s)(?:[A-Za-z]:|~|\.{1,2})?[/\\]|file://", value, re.I)
           or value in (".", "..") or len(value) > 512 for value in (artist, title)):
        return {"lyrics": "", "status": "Enter the artist and title without file paths."}

    def normalized(value):
        return unicodedata.normalize("NFKC", " ".join(value.split())).casefold() if isinstance(value, str) else ""

    def matches(a, t):
        return normalized(a) == normalized(artist) and normalized(t) == normalized(title)

    query = urlencode({"artist_name": artist, "track_name": title})
    records = lyric_request("LRCLIB", "https://lrclib.net/api/search?" + query)
    unavailable = not isinstance(records, list)
    best, rank = None, (False, -float("inf"))
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or record.get("instrumental"):
            continue
        length = record.get("duration")
        if (type(length) not in (int, float) or not duration - 2 <= length <= duration + 2
                or not matches(record.get("artistName"), record.get("trackName"))):
            continue
        for key, timed in (("syncedLyrics", True), ("plainLyrics", False)):
            text = record.get(key)
            score = (timed, -abs(length-duration))
            if score > rank and usable_lyrics(text, duration, timed=timed):
                rank = score
                best = {"lyrics": text.strip(), "status": "Found matching lyrics on LRCLIB."}
    if best and (rank[0] or not extra):
        return best

    if extra:
        query = urlencode({"song": title, "artist": artist, "duration": round(duration)})
        result = lyric_request("Unison", "https://unison.betterlyrics.org/lyrics?" + query)
        unavailable |= result is None
        entry = result.get("data") if isinstance(result, dict) and result.get("success") else None
        if isinstance(entry, dict) and matches(entry.get("artist"), entry.get("song")):
            text = entry.get("lyrics")
            if isinstance(text, str) and entry.get("format") == "ttml":
                text = ttml_lyrics(text)
            submitter = entry.get("submitter")
            if isinstance(submitter, dict) and usable_lyrics(text, duration):
                credit = {"song": entry.get("videoId"), "curator": submitter.get("keyId"),
                          "name": submitter.get("displayName")}
                if (all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", v)
                        for v in (credit["song"], credit["curator"]))
                        and isinstance(credit["name"], str) and re.fullmatch(r"[^\x00-\x1f\ud800-\udfff]{1,80}", credit["name"])
                        and (not best or LRC_TIME.search(text))):
                    return {"lyrics": text.strip(), "status": "Found lyrics on Unison.", "credit": credit}
        if best:
            return best
        url = f"https://api.lyrics.ovh/v1/{quote(artist, safe='')}/{quote(title, safe='')}"
        result = lyric_request("lyrics.ovh", url)
        unavailable |= result is None
        if isinstance(result, dict) and usable_lyrics(result.get("lyrics"), duration):
            return {"lyrics": result["lyrics"].strip(),
                    "status": "Lyrics from lyrics.ovh. Check the song version and timing."}
    return {"lyrics": "", "status": ("Lyrics lookup unavailable. Try again later." if unavailable
                                      else "No matching lyrics found.")}


def lookup(audio: Path, data):
    return search_lyrics(*track_info(audio, data), extra=data.get("extra_sources", False))


def generate(audio, models, data):
    tags = audio_tags(audio)
    artist, title, duration = track_info(audio, data, tags)
    voice = decode(audio, models, False)
    pitch, isolated = pitch_track(voice)
    bpm = tempo(voice)
    if data.get("isolate", True) and not isolated:
        voice = decode(audio, models, True)
        pitch, _ = pitch_track(voice)
    notes = detect_notes(pitch)
    source = data if data.get("lyrics", "").strip() else local_lyrics(audio, tags, duration)
    lyrics = source["lyrics"].strip()
    voiced = sum(end-start for start, end, _ in notes)
    capacity = voiced // MIN_WORD_FRAMES
    words = []
    if not LRC_TIME.search(lyrics):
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
    # shortcut: sparse words can also mean slow singing, use alignment confidence when the model provides it.
    sparse = len(words) * 300 < voiced or len(words) * 8 < len(notes)
    if lyrics:
        status = source.get("status", "Using supplied lyrics.")
    elif sparse and data.get("online") is True:
        source = search_lyrics(artist, title, duration, extra=data.get("extra_sources", False))
        lyrics, status = source["lyrics"], source["status"]
    romanized = data.get("romanize", False)
    try:
        aligned = align(notes, words, lyrics, romanized=romanized)
    except LyricsTooLong:
        if source is data or not lyrics:
            raise
        lyrics, status = "", "Found lyrics are too long for the detected vocal."
        aligned = align(notes, words, lyrics, romanized=romanized)
    if not lyrics:
        if not words:
            status += " No lyrics. Choose Edit inputs to paste words."
        elif sparse:
            status += " Few words detected. Choose Edit inputs to paste lyrics."
    elif LRC_TIME.search(lyrics):
        status += " LRC timing with approximate word spacing."
    return {"chart": render(aligned, audio, title, artist or "Unknown artist", bpm),
            "notes": len(aligned), "bpm": bpm, "words": sum(n[3] not in ("~", "♪") for n in aligned),
            "status": status, "credit": source.get("credit", {}) if lyrics else {}}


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

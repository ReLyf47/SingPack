#!/usr/bin/env python3
"""Build Let's Sing 2025 DLC song packs from UltraStar songs.

    python3 letssing.py init  <pack_dir> [--name songs_custom]
    python3 letssing.py add   <song.txt> --pack <pack_dir> [options]
    python3 letssing.py check <pack_dir>
    python3 letssing.py gp4   <pack_dir>

Standard library only. External programs used:
  * ffmpeg  -- audio, cover and video staging (must be on PATH)
  * a Bink 2 encoder -- optional background video, see docs/TOOLING.md

The pack directory this produces is the payload of a Let's Sing 2025
additional-content PKG. See docs/PACKAGING.md for turning it into an
installable ac.pkg, and LEGAL.md for what this project is and is not.

Research tool. Requires a lawfully obtained copy of the game and of any music
you convert; the packs it builds are not for redistribution.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import media_formats

# ---------------------------------------------------------------- constants

VIDEO_W, VIDEO_H, VIDEO_FPS = 1280, 720, 25
VIDEO_COLOR, VIDEO_BITRATE = "0x1A1A2E", 100000
AUDIO_RATE, AUDIO_CHANNELS = 48000, 2
COVER_SIZE = 512
PREVIEW_SECONDS = 30

SONG_FILES = {
    "audio": "{id}.ogg",
    "audio_preview": "{id}_preview.ogg",
    "beats": "{id}.json",
    "covers": "{id}.png",
    "videos": "{id}.bk2",
    "vxla": "{id}.vxla",
    "vxla_feat": "{id}_feat.vxla",
}
SUBDIRS = tuple(SONG_FILES)

GENDERS = ("Women", "Men", "Both")
DIFFICULTIES = ("VeryEasy", "Easy", "Medium", "Hard", "VeryHard")
GENRES = ("Pop", "Rock", "Ballad")
THEMES = ("Love", "Deep", "Party")

# UltraStar note types. '-' line breaks and 'E' are handled separately.
NOTE_RE = re.compile(r"^([:*FRG])\s+(-?\d+)\s+(\d+)\s+(-?\d+)\s(.*)$")
BREAK_RE = re.compile(r"^-\s+(-?\d+)")
# Duets split the chart with P1 / P2 markers; notes after one belong to that voice.
PLAYER_RE = re.compile(r"^P\s*(\d+)\s*$")

# UltraStar pitch 0 is middle C, which is MIDI note 60.
MIDI_OFFSET = 60
# Median note of a chart people can sing, and the band left untouched.
# Retail songs have medians from 47 to 73 and a median-of-medians of 61.
SINGABLE_CENTRE = 60
SINGABLE_RANGE = (48, 72)


class BuildError(Exception):
    """Anything the user can fix by changing input or options."""


# ------------------------------------------------------------ ultrastar in


def read_text(path: Path) -> str:
    """UltraStar files are UTF-8 in the good case and CP1252 in the wild."""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise BuildError(f"{path}: cannot decode as UTF-8 or CP1252")


def parse_number(value: str) -> float:
    """UltraStar writers disagree on the decimal separator."""
    return float(value.strip().replace(",", "."))


def parse_ultrastar(path: Path) -> dict:
    """Return {'tags': {...}, 'notes': [...], 'breaks': [beat, ...]}."""
    tags: dict[str, str] = {}
    notes: list[dict] = []
    breaks: list[int] = []
    player = 1

    for line in read_text(path).splitlines():
        if not line.strip():
            continue
        if line.startswith("#"):
            key, _, value = line[1:].partition(":")
            tags[key.strip().upper()] = value.strip()
            continue
        match = PLAYER_RE.match(line)
        if match:
            player = int(match.group(1))
            continue
        if line.startswith("E"):
            break
        match = NOTE_RE.match(line)
        if match:
            kind, start, length, pitch, text = match.groups()
            notes.append({
                "kind": kind,
                "start": int(start),
                "length": int(length),
                "pitch": int(pitch),
                "text": text,
                "player": player,
            })
            continue
        match = BREAK_RE.match(line)
        if match:
            breaks.append(int(match.group(1)))

    if not notes:
        raise BuildError(f"{path}: no note lines found, is this an UltraStar file?")
    for required in ("BPM", "TITLE", "ARTIST"):
        if required not in tags:
            raise BuildError(f"{path}: missing #{required} tag")

    return {"tags": tags, "notes": notes, "breaks": breaks}


def make_clock(tags: dict):
    """Return beat -> seconds.

    An UltraStar beat is a sixteenth note, hence the factor 4. #GAP is the
    offset of beat 0 within the audio file, in milliseconds.
    """
    bpm = parse_number(tags["BPM"])
    if bpm <= 0:
        raise BuildError(f"#BPM must be positive, got {bpm}")
    gap_ms = parse_number(tags.get("GAP", "0"))
    beat_ms = 60000.0 / (bpm * 4.0)
    return lambda beat: (gap_ms + beat * beat_ms) / 1000.0


# ------------------------------------------------------------------- vxla


def xml_escape(text: str) -> str:
    """Escape only what would break a double-quoted attribute.

    Apostrophes are left raw because the game's own files leave them raw.
    """
    return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))


def interval(t1: float, t2: float, value: str) -> str:
    return f'\t\t<Interval t1="{t1:.3f}" t2="{t2:.3f}" value="{xml_escape(value)}" />\r\n'


def interval_layer(name: str, items: list[tuple[float, float, str]]) -> str:
    body = "".join(interval(*item) for item in items)
    return (f'\t<IntervalLayer datatype="STRING" name="{name}">\r\n'
            f'{body}\t</IntervalLayer>\r\n\r\n')


def build_pages(notes: list[dict], breaks: list[int], clock, song_end: float):
    """Tile [0, song_end] with one interval per lyric line.

    Boundaries come from UltraStar's '-' line breaks. The game's own files
    tile the whole song this way, including the intro before the first note.
    """
    boundaries = [0.0]
    for beat in sorted(breaks):
        seconds = clock(beat)
        if seconds > boundaries[-1] + 0.001:
            boundaries.append(seconds)
    boundaries.append(song_end)
    return [(boundaries[i], boundaries[i + 1], "")
            for i in range(len(boundaries) - 1)
            if boundaries[i + 1] > boundaries[i]]


def render_lyrics(notes: list[dict], breaks: list[int]) -> list[str | None]:
    """Convert UltraStar syllable spacing to the Let's Sing convention.

    UltraStar marks a new word with a *leading* space on the syllable, and some
    writers use a trailing space instead. Let's Sing only ever uses a trailing
    space, and never puts one on the last syllable of a displayed line -- both
    verified against the retail French pack, 0 leading spaces in 355 syllables
    and 0 trailing spaces on 60 line endings. None extends a held syllable.
    """
    ordered = sorted(breaks)
    pages = [bisect_right(ordered, note["start"]) for note in notes]
    out = []
    syllable = 0
    for i, note in enumerate(notes):
        text = note["text"].strip()
        if text in ("~", r"\~"):
            if not i or notes[i - 1]["kind"] == "F":
                text = "♪"
            elif pages[i] != pages[i - 1]:
                text = out[syllable]
            else:
                text = None
        if text is not None:
            syllable = i
        out.append(text)
        if i + 1 == len(notes) or pages[i + 1] != pages[i]:
            out[syllable] = out[syllable].rstrip()
        elif notes[i + 1]["text"].startswith(" ") or note["text"].endswith(" "):
            out[syllable] = out[syllable].rstrip() + " "
    return out


def is_duet(song: dict) -> bool:
    return len({note["player"] for note in song["notes"]}) > 1


def octave_shift(song: dict) -> int:
    """Semitones to move a chart into a range someone can actually sing.

    UltraStar scores by pitch class, so the octave a chart is written in is
    arbitrary and authors do not agree: taking pitch 0 as middle C puts some
    charts around MIDI 128, three octaves above anything a person produces.
    Let's Sing draws an absolute pitch bar, so the octave has to be right.

    Charts already sitting in SINGABLE_RANGE are left alone -- a low male part
    is not an error to be centred away. Anything outside moves by whole octaves,
    which is musically neutral here, landing as near SINGABLE_CENTRE as it can.

    Measured on the retail French pack: median note 61, songs spanning 47-73.
    """
    midi = sorted(n["pitch"] + MIDI_OFFSET for n in song["notes"])
    median = midi[len(midi) // 2]
    if SINGABLE_RANGE[0] <= median <= SINGABLE_RANGE[1]:
        return 0
    return 12 * min(range(-8, 9), key=lambda k: abs(median + 12 * k - SINGABLE_CENTRE))


def build_voice(notes: list[dict], breaks: list[int], clock, song_end: float,
                bonus_notes: bool, transpose: int = 0, no_lyrics: bool = False):
    """Return the (pages, lyrics, notes_full) layers for one singer."""
    if not notes:
        return [], [], []

    rendered = [] if no_lyrics else render_lyrics(notes, breaks)
    lyrics: list[tuple[float, float, str]] = []
    notes_full: list[tuple[float, float, str]] = []

    for index, note in enumerate(notes):
        t1 = clock(note["start"])
        t2 = clock(note["start"] + note["length"])
        midi = note["pitch"] + MIDI_OFFSET + transpose

        if note["kind"] == "F":
            # Freestyle notes carry no scored lyric; retail files write '-'
            # into notes_full and omit the note from the lyrics layer.
            notes_full.append((t1, t2, f"#p{midi}#.-"))
            continue

        suffix = "#h" if (bonus_notes and note["kind"] in ("*", "G")) else ""
        if no_lyrics:
            notes_full.append((t1, t2, f"#p{midi}#.{suffix}"))
            continue

        lyric_start, text = t1, rendered[index]
        if text is None:
            lyric_start, _, text = lyrics.pop()
        lyrics.append((lyric_start, t2, text))
        # '#h' highlights a lyric as a bonus note, worth extra points when hit.
        # UltraStar calls these golden notes: '*' sung, 'G' rapped.
        notes_full.append((t1, t2, f"#p{midi}#.{text.strip()}{suffix}"))

    return build_pages(notes, breaks, clock, song_end), lyrics, notes_full


def is_no_lyrics(tags: dict, args=None) -> bool:
    if getattr(args, "no_lyrics", False):
        return True
    raw = str(tags.get("NOLYRICS") or tags.get("LYRICSLESS") or "").strip().lower()
    return raw in ("1", "true", "yes")


def build_vxla(song: dict, clock, song_end: float, language: str,
               bonus_notes: bool, feat: bool = False,
               transpose: int | None = None, no_lyrics: bool = False) -> str:
    """Render a .vxla annotation file.

    The game ships two charts per song and they are not the same document:

    * `vxla/<id>.vxla` is the solo chart and carries a `practice` layer.
    * `vxla_feat/<id>_feat.vxla` drops `practice` and adds `pages2`, `lyrics2`
      and `notes2_full` for a second singer. When a song has no second voice
      those three layers are present but **empty** -- the retail packs never
      invent one, so neither do we.

    Formatting mirrors the retail files: CRLF, tab indentation, three decimals.
    """
    breaks = song["breaks"]
    duet = is_duet(song)
    voice1 = [n for n in song["notes"] if n["player"] == 1] if duet else song["notes"]
    voice2 = [n for n in song["notes"] if n["player"] != 1] if duet else []
    # One shift for the whole song: the two voices must stay in the same key.
    shift = octave_shift(song) if transpose is None else transpose

    pages, lyrics, notes_full = build_voice(voice1, breaks, clock, song_end,
                                            bonus_notes, shift, no_lyrics=no_lyrics)

    parts = ['<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n',
             '<AnnotationFile version="3.0">\r\n']
    # `segments` cuts the song into sections and tags some of them "feat".
    # What earns that tag is not understood -- solo songs carry it too, so it
    # is not the second voice. Leaving every section untagged is the safe
    # reading; see docs/FORMATS.md.
    parts.append(interval_layer("segments", [(0.0, song_end, "")]))
    if not feat:
        parts.append(interval_layer("practice", [(0.0, song_end, "practice")]))
    parts.append(interval_layer("pages", pages))
    parts.append(interval_layer("lyrics", lyrics))
    parts.append(interval_layer("notes_full", notes_full))
    if feat:
        pages2, lyrics2, notes2 = build_voice(voice2, breaks, clock, song_end,
                                              bonus_notes, shift, no_lyrics=no_lyrics)
        parts.append(interval_layer("pages2", pages2))
        parts.append(interval_layer("lyrics2", lyrics2))
        parts.append(interval_layer("notes2_full", notes2))
    parts.append(interval_layer("language", [(0.0, song_end, language)]))
    parts.append("</AnnotationFile>\r\n")
    return "".join(parts)


def shift_vxla_file(src: Path, dst: Path, offset_sec: float, duration: float) -> int:
    """Shift a .vxla chart's timed layers by offset_sec seconds while preserving format."""
    try:
        root = ET.parse(src).getroot()
    except (OSError, ET.ParseError) as exc:
        raise BuildError(f"Cannot read chart {src.name}: {exc}") from exc

    layers = list(root.findall("./IntervalLayer"))
    if not layers:
        raise BuildError(f"Chart {src.name} contains no layers.")

    timed_names = {"lyrics", "notes_full", "lyrics2", "notes2_full"}
    page_names = {"pages", "pages2"}

    shifted: dict[str, list[tuple[float, float, str]]] = {}
    had_primary_notes = False
    max_note_end = 0.0
    old_end = 0.0

    for layer in layers:
        name = layer.attrib.get("name", "")
        intervals = list(layer.findall("./Interval"))
        for iv in intervals:
            try:
                old_end = max(old_end, float(iv.attrib["t2"]))
            except (KeyError, ValueError):
                pass
        if name not in timed_names:
            continue
        if name == "notes_full" and intervals:
            had_primary_notes = True
        out: list[tuple[float, float, str]] = []
        for iv in intervals:
            try:
                t1 = round(max(0.0, float(iv.attrib["t1"]) + offset_sec), 3)
                t2 = round(min(duration, float(iv.attrib["t2"]) + offset_sec), 3)
            except (KeyError, ValueError) as exc:
                raise BuildError(f"Invalid interval in {src.name}: {exc}") from exc
            if t2 > t1:
                out.append((t1, t2, iv.attrib.get("value", "")))
                if t2 > max_note_end:
                    max_note_end = t2
        shifted[name] = out

    if had_primary_notes and not shifted.get("notes_full"):
        raise BuildError("Timing offset moves all notes outside the song duration.")

    if old_end <= 0.0:
        old_end = duration
    if max_note_end > old_end:
        song_end = round(min(duration, max(max_note_end, max_note_end + 1.0)), 3)
    else:
        song_end = round(min(duration, max(old_end, max_note_end)), 3)
    if song_end <= 0.0:
        song_end = round(duration, 3)

    parts = ['<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n',
             '<AnnotationFile version="3.0">\r\n']
    for layer in layers:
        name = layer.attrib.get("name", "")
        intervals = list(layer.findall("./Interval"))
        if name in timed_names:
            items = shifted.get(name, [])
        elif name in page_names:
            if not intervals:
                items = []
            else:
                bounds = [0.0]
                raw_bounds = []
                for iv in intervals:
                    try:
                        orig_t1 = float(iv.attrib["t1"])
                    except (KeyError, ValueError):
                        continue
                    if orig_t1 > 0.001:
                        raw_bounds.append(round(orig_t1 + offset_sec, 3))
                for b in sorted(raw_bounds):
                    if b > bounds[-1] + 0.001 and b < song_end - 0.001:
                        bounds.append(b)
                bounds.append(song_end)
                items = [(bounds[i], bounds[i + 1], "")
                         for i in range(len(bounds) - 1)
                         if bounds[i + 1] > bounds[i]]
        else:
            items = []
            for iv in intervals:
                try:
                    t1 = round(max(0.0, float(iv.attrib["t1"])), 3)
                    t2 = round(min(duration, float(iv.attrib["t2"])), 3)
                except (KeyError, ValueError):
                    continue
                if t2 > t1:
                    items.append((t1, t2, iv.attrib.get("value", "")))
            if items and items[-1][1] < song_end:
                t1, _t2, val = items[-1]
                items[-1] = (t1, song_end, val)
        parts.append(interval_layer(name, items))

    parts.append("</AnnotationFile>\r\n")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes("".join(parts).encode("utf-8"))
    return len(shifted.get("notes_full", [])) + len(shifted.get("notes2_full", []))


# ------------------------------------------------------------------ beats


def build_beats(song_id: str, bpm: float, duration: float) -> dict:
    """Beat grid plus spectrum analysis config.

    Retail files carry beats detected from the audio and per-song FFT bands.
    Both drive background visuals only, so a regular grid and a generic band
    split are close enough. Replace if the visualiser ever looks wrong.
    """
    period = 60.0 / bpm
    count = int(duration / period) if period > 0 else 0
    beats = [round(i * period, 3) for i in range(count)]
    return {
        "song": song_id,
        "spectrumBands": [
            {"startIndex": 0, "endIndex": 23, "mainIndex": 11},
            {"startIndex": 24, "endIndex": 133, "mainIndex": 78},
            {"startIndex": 134, "endIndex": 511, "mainIndex": 322},
        ],
        "spectrumIndexSelection": [1, 6, 9, 19, 22],
        "bpm": [{"startTime": 0, "value": round(bpm)}],
        "beats": beats,
    }


# ------------------------------------------------------------------ media


def run(cmd: list[str]) -> bytes:
    # stdin=DEVNULL matters: ffmpeg reads stdin, and inside a `find | while read`
    # loop it eats the caller's input, corrupting every other iteration.
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        tail = result.stdout.decode("utf-8", "replace").strip().splitlines()[-15:]
        raise BuildError("command failed: " + " ".join(cmd) + "\n" + "\n".join(tail))
    return result.stdout


def require_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise BuildError("ffmpeg not found on PATH -- see docs/TOOLING.md")
    return exe


def probe_duration(path: Path) -> float:
    """Audio/media length in seconds across all FFmpeg and fallback formats."""
    ffmpeg = shutil.which("ffmpeg")
    probe = media_formats.find_ffprobe(ffmpeg)
    if probe:
        extra = ["-f", "bink"] if path.suffix.lower() in (".bk2", ".bik") else None
        info = media_formats._ffprobe_json(probe, path, extra_args=extra)
        dur = media_formats.extract_duration_from_probe(info, "audio")
        if dur is not None:
            return dur
    if ffmpeg:
        out = subprocess.run([ffmpeg, "-i", str(path)],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL)
        match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)",
                          out.stdout.decode("utf-8", "replace"))
        if match:
            h, m, s = match.groups()
            val = int(h) * 3600 + int(m) * 60 + float(s)
            if val > 0:
                return val
        # Raw/VBR/elementary bitstreams may omit container duration: decode to null to measure exact length.
        if media_formats.can_ffmpeg_decode_stream(ffmpeg, path, "audio"):
            measured = [0.0]
            code, _end, _f, _err = _run_ffmpeg_progress(
                [ffmpeg, "-v", "error", "-progress", "pipe:1", "-i", str(path),
                 "-map", "0:a:0", "-vn", "-f", "null", "-"],
                lambda _fr, t: measured.__setitem__(0, max(measured[0], t)),
            )
            if code == 0 and measured[0] > 0:
                return measured[0]
    fb = media_formats.probe_fallback_audio(path, ffmpeg)
    if fb and fb.get("duration") and float(fb["duration"]) > 0:
        return float(fb["duration"])
    if ffmpeg:
        with media_formats.staged_audio(path, ffmpeg) as ready:
            if ready != path:
                return probe_duration(ready)
    raise BuildError(f"cannot read duration of {path}")


def probe_video_duration(path: Path, ffmpeg: str | None = None) -> float | None:
    """Video stream length in seconds if ffprobe or fallback probe can determine it."""
    probe = media_formats.find_ffprobe(ffmpeg)
    if probe:
        extra = ["-f", "bink"] if path.suffix.lower() in (".bk2", ".bik") else None
        info = media_formats._ffprobe_json(probe, path, extra_args=extra)
        dur = media_formats.extract_duration_from_probe(info, "video")
        if dur is not None:
            return dur
    return media_formats.probe_fallback_video_duration(path, ffmpeg)


def _run_ffmpeg_progress(cmd: list[str], on_progress=None):
    """Stream FFmpeg -progress pipe:1 output without deadlocking stderr."""
    stderr_lines: list[str] = []
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        def drain_stderr():
            for raw in proc.stderr:
                stderr_lines.append(raw.decode("utf-8", "replace"))

        err_thread = threading.Thread(target=drain_stderr, daemon=True)
        err_thread.start()
        last_frame = 0
        last_time = 0.0
        saw_end = False
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key == "frame":
                try:
                    last_frame = max(last_frame, int(value.strip()))
                    if on_progress:
                        on_progress(last_frame, last_time)
                except ValueError:
                    pass
            elif key == "out_time_us":
                try:
                    last_time = max(last_time, int(value.strip()) / 1_000_000.0)
                    if on_progress:
                        on_progress(last_frame, last_time)
                except ValueError:
                    pass
            elif key == "progress" and value.strip() == "end":
                saw_end = True
        code = proc.wait()
        err_thread.join()
    return code, saw_end, last_frame, "".join(stderr_lines).strip()


def encode_audio(ffmpeg: str, src: Path, dst: Path, duration: float | None = None,
                 progress=None) -> None:
    with media_formats.staged_audio(src, ffmpeg) as ready:
        cmd = [ffmpeg, "-y", "-v", "error", "-i", str(ready), "-map", "0:a:0", "-vn",
               "-c:a", "libvorbis", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS),
               "-q:a", "5", str(dst)]
        if not progress or not duration or duration <= 0:
            run(cmd)
            return
        cmd = [ffmpeg, "-y", "-v", "error", "-progress", "pipe:1", *cmd[4:]]
        code, _, _, err = _run_ffmpeg_progress(
            cmd, lambda _f, t: progress(min(1.0, t / duration), f"{min(t, duration):.0f}s / {duration:.0f}s"))
        if code != 0:
            tail = err.splitlines()[-15:]
            raise BuildError("command failed: " + " ".join(cmd) + "\n" + "\n".join(tail))
        progress(1.0, f"{duration:.0f}s / {duration:.0f}s")


def encode_preview(ffmpeg: str, src: Path, dst: Path, start: float) -> None:
    with media_formats.staged_audio(src, ffmpeg) as ready:
        try:
            run([ffmpeg, "-y", "-abort_on", "empty_output", "-ss", f"{start:.3f}",
                 "-t", str(PREVIEW_SECONDS), "-i", str(ready), "-map", "0:a:0", "-vn",
                 "-c:a", "libvorbis", "-ar", str(AUDIO_RATE),
                 "-ac", str(AUDIO_CHANNELS), "-q:a", "4", str(dst)])
        except BuildError:
            # Non-seekable / raw / legacy formats may fail input-side -ss; retry with output-side seek.
            run([ffmpeg, "-y", "-abort_on", "empty_output", "-i", str(ready),
                 "-map", "0:a:0", "-ss", f"{start:.3f}", "-t", str(PREVIEW_SECONDS), "-vn",
                 "-c:a", "libvorbis", "-ar", str(AUDIO_RATE),
                 "-ac", str(AUDIO_CHANNELS), "-q:a", "4", str(dst)])


def encode_cover(ffmpeg: str, src: Path, dst: Path, stream: str = "0:v:0", start: int = 0) -> None:
    scale = (f"scale={COVER_SIZE}:{COVER_SIZE}:force_original_aspect_ratio=increase,"
             f"crop={COVER_SIZE}:{COVER_SIZE}")
    seek = ["-ss", str(start)] if start else []
    try:
        run([ffmpeg, "-y", "-abort_on", "empty_output", "-protocol_whitelist", "file",
             *seek, "-i", str(src), "-map", stream, "-vf", scale, "-frames:v", "1",
             "-pix_fmt", "rgb24", str(dst)])
    except BuildError:
        if start == 0 and stream == "0:v:0":
            with tempfile.TemporaryDirectory(prefix="singpack-img-") as tmp:
                png = Path(tmp) / "cover.png"
                if media_formats.transcode_fallback_image(src, png, ffmpeg):
                    run([ffmpeg, "-y", "-abort_on", "empty_output", "-protocol_whitelist", "file",
                         "-i", str(png), "-map", "0:v:0", "-vf", scale, "-frames:v", "1",
                         "-pix_fmt", "rgb24", str(dst)])
                    return
        raise


def placeholder_cover(ffmpeg: str, dst: Path, color: str = VIDEO_COLOR) -> None:
    run([ffmpeg, "-y", "-f", "lavfi", "-i", f"color=c={color}:s={COVER_SIZE}x{COVER_SIZE}",
         "-frames:v", "1", "-pix_fmt", "rgb24", str(dst)])


def auto_cover(ffmpeg: str, audio: Path, video: Path | None, dst: Path,
               color: str = VIDEO_COLOR) -> bool:
    """Prefer embedded artwork in any container, then a video frame. Return False for a solid cover."""
    if not video and media_formats.can_ffmpeg_decode_stream(ffmpeg, audio, "video"):
        video = audio
    # 1. Embedded album art (attached_pic) in any audio or video container.
    # 2. A frame from the video (skipping opening fades when possible, accepting short clips too).
    # 3. Fallback single-picture video stream on the audio file.
    candidates = [
        (audio, "0:v:disp:attached_pic:0", 0),
        (video, "0:V:0", 5),
        (video, "0:V:0", 0),
        (audio, "0:v:0", 0),
    ]
    for source, stream, start in candidates:
        if source and source.is_file():
            try:
                encode_cover(ffmpeg, source, dst, stream, start)
                return True
            except BuildError:
                continue
    placeholder_cover(ffmpeg, dst, color)
    return False


def native_bink() -> str | None:
    """Stock FFmpeg lacks the Bink 2 encoder provided by Mobipeg."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            encoders = run([ffmpeg, "-hide_banner", "-encoders"])
        except (OSError, BuildError):
            return None
        if b" bink2video " in encoders:
            return ffmpeg
    return None


def stitch_bink2(chunk_paths: list[Path], dst: Path) -> int:
    """Concatenate audio-free KB2j chunks into one valid KB2j file."""
    if not chunk_paths:
        raise BuildError("Bink 2 produced no video chunks.")
    if len(chunk_paths) == 1:
        chunk_paths[0].replace(dst)
        header = dst.read_bytes()[:48]
        return struct.unpack_from("<I", header, 8)[0]

    meta = None
    frame_entries: list[int] = []
    chunks_payload: list[tuple[Path, int, int]] = []
    largest_frame = 0
    total_payload = 0

    for path in chunk_paths:
        size = path.stat().st_size
        if size < 52:
            raise BuildError(f"Bink 2 chunk {path.name} is truncated.")
        with path.open("rb") as src:
            header = src.read(48)
            if len(header) < 48 or header[:4] != b"KB2j":
                raise BuildError(f"Unexpected Bink 2 header in {path.name}.")
            nframes, _maxf, _nframes2, w, h, fps_n, fps_d, vflags, atracks, kb2_extra = (
                struct.unpack_from("<10I", header, 8))
            if atracks != 0 or nframes == 0:
                raise BuildError(f"Invalid Bink 2 chunk {path.name} (frames={nframes}, audio={atracks}).")
            cur_meta = (w, h, fps_n, fps_d, vflags, kb2_extra)
            if meta is None:
                meta = cur_meta
            elif cur_meta != meta:
                raise BuildError(f"Mismatched Bink 2 chunk parameters in {path.name}.")
            table_bytes = src.read(4 * (nframes + 1))
            if len(table_bytes) < 4 * (nframes + 1):
                raise BuildError(f"Truncated Bink 2 frame table in {path.name}.")
            offsets = struct.unpack(f"<{nframes + 1}I", table_bytes)
            data_start = 48 + 4 * (nframes + 1)
            payload_len = (offsets[-1] & ~1) - data_start
            if payload_len <= 0 or data_start + payload_len > size:
                raise BuildError(f"Invalid Bink 2 frame offsets in {path.name}.")
            for i in range(nframes):
                fsize = (offsets[i + 1] & ~1) - (offsets[i] & ~1)
                if fsize <= 0 or (fsize & 3):
                    raise BuildError(f"Invalid Bink 2 frame size in {path.name}.")
                key = offsets[i] & 1
                frame_entries.append((fsize, key))
                if fsize > largest_frame:
                    largest_frame = fsize
            chunks_payload.append((path, data_start, payload_len))
            total_payload += payload_len

    total_frames = len(frame_entries)
    header_size = 48 + 4 * (total_frames + 1)
    total_size = header_size + total_payload
    if total_size > 0xFFFFFFFF:
        raise BuildError("Combined Bink 2 video exceeds 4 GiB limit.")
    w, h, fps_n, fps_d, vflags, kb2_extra = meta
    with dst.open("wb") as out:
        out.write(b"KB2j")
        out.write(struct.pack("<11I", total_size - 8, total_frames, largest_frame, total_frames,
                              w, h, fps_n, fps_d, vflags, 0, kb2_extra))
        offset = header_size
        table = bytearray(4 * (total_frames + 1))
        for i, (fsize, key) in enumerate(frame_entries):
            struct.pack_into("<I", table, i * 4, offset | key)
            offset += fsize
        struct.pack_into("<I", table, total_frames * 4, offset)
        out.write(table)
        for path, data_start, payload_len in chunks_payload:
            with path.open("rb") as src:
                src.seek(data_start)
                remaining = payload_len
                while remaining > 0:
                    buf = src.read(min(1024 * 1024, remaining))
                    if not buf:
                        raise BuildError(f"Unexpected EOF copying {path.name}.")
                    out.write(buf)
                    remaining -= len(buf)
    return total_frames


def encode_native(ffmpeg, src, dst, duration, color, bitrate, progress=None,
                  *, safe=False, salvage=False):
    frames = max(1, round(duration * VIDEO_FPS))
    # Handle interlaced (DVD/broadcast/DV), anamorphic SAR, HDR/10-bit, RGB/paletted
    # and arbitrary aspect ratios cleanly in one normalized filter graph.
    scale = (
        f"bwdif=mode=send_frame:parity=auto:deint=interlaced,"
        f"fps={VIDEO_FPS},"
        f"scale=iw*sar:ih:flags=bicubic,"
        f"scale={VIDEO_W}:{VIDEO_H}:force_original_aspect_ratio=decrease:out_range=full,"
        f"pad={VIDEO_W}:{VIDEO_H}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
    )
    # Single linear pass with retail-standard 4 slices (flags_b2=18) avoids
    # seek/Open-GOP corruption, VFR drift and chunk-boundary jumps while still
    # saturating slice threads across CPU cores.
    mv4 = "1" if safe else "0"
    enc_flags = ["-pix_fmt", "yuv420p", "-color_range", "pc", "-c:v", "bink2video",
                 "-flags_b2", "18", "-mv4", mv4, "-search", "16",
                 "-b:v", str(bitrate * 8), "-f", "bink2"]
    started = time.monotonic()

    src_dur = probe_video_duration(src, ffmpeg) if src else None
    effective_dur = min(duration, src_dur) if src_dur and src_dur > 0 else duration
    target_frames = max(1, min(frames, round(effective_dur * VIDEO_FPS)))

    stage_label = "Re-encoding Bink 2 video" if safe else "Encoding Bink 2 video"

    def on_prog(done, _t):
        if not progress:
            return
        elapsed = max(0.01, time.monotonic() - started)
        fps = done / elapsed
        rem = max(0, target_frames - done)
        eta = max(0.0, rem / max(0.1, fps))
        progress(min(0.99, done / max(1, target_frames)), stage_label,
                 f"{done} / {target_frames} frames · {fps:.1f} fps · ~{eta:.0f}s left")

    def run_pass(input_path, *, map_stream="0:V:0", use_salvage=salvage):
        if input_path is None:
            source = ["-f", "lavfi", "-i", f"color=c={color}:s={VIDEO_W}x{VIDEO_H}:r={VIDEO_FPS}"]
        else:
            source = []
            if use_salvage:
                source.extend(["-err_detect", "ignore_err"])
            if Path(input_path).suffix.lower() in (".bk2", ".bik"):
                source.extend(["-f", "bink"])
            source.extend(["-i", str(input_path)])
        strict = [] if use_salvage else ["-xerror"]
        cmd = [ffmpeg, "-y", *strict, "-v", "error", "-progress", "pipe:1", *source,
               "-map", map_stream, "-vf", scale, "-frames:v", str(frames), "-an",
               "-threads", "0", *enc_flags, str(dst)]
        return _run_ffmpeg_progress(cmd, on_prog)

    if progress:
        progress(0.0, stage_label, f"0 / {target_frames} frames")

    code, saw_end, last_frame, err = run_pass(src)
    if (code != 0 or not saw_end or not 0 < last_frame <= frames) and src is not None:
        # Some containers/images mark the only picture stream without V:0 or need an
        # external fallback decoder (AVS2, LCEVC, JXL, OS DirectShow/QuickTime codecs).
        fallback_ok = False
        if not media_formats.can_ffmpeg_decode_stream(ffmpeg, Path(src), "video"):
            y4m = Path(dst).with_suffix(".fallback.y4m")
            try:
                if progress:
                    progress(0.02, "Decoding exotic video format", Path(src).name)
                if media_formats.transcode_fallback_video_to_y4m(
                    Path(src), y4m, duration, VIDEO_W, VIDEO_H, VIDEO_FPS, ffmpeg
                ):
                    code, saw_end, last_frame, err = run_pass(y4m, map_stream="0:v:0", use_salvage=True)
                    fallback_ok = code == 0 and saw_end and 0 < last_frame <= frames
            finally:
                y4m.unlink(missing_ok=True)
        if not fallback_ok and (code != 0 or not saw_end or not 0 < last_frame <= frames):
            # Retry with 0:v:0 in case the only visual stream was flagged attached_pic.
            code2, saw_end2, last_frame2, err2 = run_pass(src, map_stream="0:v:0")
            if code2 == 0 and saw_end2 and 0 < last_frame2 <= frames:
                code, saw_end, last_frame, err = code2, saw_end2, last_frame2, err2

    if code != 0 or not saw_end or not 0 < last_frame <= frames:
        raise BuildError("FFmpeg did not finish encoding Bink 2 video."
                         + (f"\n{err[-1000:]}" if err else ""))
    if progress:
        progress(1.0, stage_label, f"{last_frame} / {last_frame} frames")
    return last_frame


def stage_frames(ffmpeg: str, src: Path | None, stage: Path,
                 duration: float, color: str) -> tuple[str, int]:
    """Prepare Bink's input and return (input spec, frame count).

    Bink reads image sequences, which is what makes this work under Wine: its
    own AVI and QuickTime readers go through Wine's media backend and fail
    there. Two shapes, both documented in the compressor's own help text:

    * a numbered sequence, `f????.png*1-N`, for a real source video;
    * a .LST list file, one filename per line, for a solid background -- the
      same single PNG repeated, so a four-minute background costs one image on
      disk instead of six thousand.
    """
    stage.mkdir(parents=True, exist_ok=True)
    frames = max(1, round(duration * VIDEO_FPS))

    if src is None:
        still = stage / "bg.png"
        run([ffmpeg, "-y", "-f", "lavfi",
             "-i", f"color=c={color}:s={VIDEO_W}x{VIDEO_H}",
             "-frames:v", "1", str(still)])
        listing = stage / "frames.lst"
        listing.write_text((windows_path(still) + "\n") * frames, encoding="utf-8")
        return windows_path(listing), frames

    scale = (f"scale={VIDEO_W}:{VIDEO_H}:force_original_aspect_ratio=decrease,"
             f"pad={VIDEO_W}:{VIDEO_H}:(ow-iw)/2:(oh-ih)/2,fps={VIDEO_FPS}")
    run([ffmpeg, "-y", "-xerror", "-i", str(src), "-map", "0:V:0", "-vf", scale,
         "-t", f"{duration:.3f}", "-an", "-pix_fmt", "rgb24", str(stage / "f%05d.png")])
    made = len(list(stage.glob("f*.png")))
    if not made:
        raise BuildError(f"ffmpeg produced no frames from {src}")
    return f"{windows_path(stage / 'f?????.png')}*1-{made}", made


def windows_path(path: Path | str) -> str:
    """Path as the Windows-side program will see it."""
    if os.name == "nt":
        return str(path)
    out = subprocess.run(["winepath", "-w", str(path)], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=180)
    if out.returncode or not out.stdout.strip():
        raise BuildError("Wine could not prepare the video path. Check your desktop session and Wine setup.")
    return out.stdout.decode().strip()


def encode_bink(bink_exe: str, spec: str, dst: Path, bitrate: int) -> None:
    """Compress to Bink 2 at the frame rate the game's own videos use.

    `radvideo64.exe` dispatches on its first argument; `Bink2c` is the
    compressor. /F forces the output frame rate, /D caps the data rate in bytes
    per second, and /O overwrites without prompting -- a prompt would hang a
    batch forever.

    /V200+6144 selects Bink 2 with four slices. Measured on 250 identical
    frames with the machine quiet: 127 s at the default, 51 s with two slices,
    32 s with four, 36 s with eight. Four wins; eight oversubscribes. Output size
    varies by under 500 bytes across all four.

    Do not pass /U. Capping the CPU count made the encoder exit in seconds
    having written nothing at all.

    For reference, the retail videos run at 298 KB/s, 47 MB for a song.
    """
    cmd = [] if os.name == "nt" or not bink_exe.lower().endswith(".exe") else ["wine"]
    cmd += [bink_exe, "Bink2c", spec, windows_path(dst),
            f"/F{VIDEO_FPS}", "/V200+6144", f"/D{bitrate}", "/O", "/AutoClose"]
    run_watched(cmd, [dst, dst.with_suffix(".bk2.tmp")])
    if not dst.is_file():
        raise BuildError("Bink 2 produced no video. Check available disk space and the encoder window.")


def write_video(ffmpeg, bink_exe, src, dst, duration, color=VIDEO_COLOR, bitrate=VIDEO_BITRATE,
                progress=None, *, safe=False, salvage=False):
    """Publish a video only after the encoder has finalized the complete file."""
    stage = dst.parents[2] / "_stage"
    stage.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage) as folder:
        temp = Path(folder) / "video.bk2"
        if not src:
            bitrate = min(bitrate, 20000)
        if bitrate <= 0:
            raise BuildError("Video bitrate must be positive.")
        if Path(bink_exe).stem.lower() == "ffmpeg":
            frames = encode_native(bink_exe, src, temp, duration, color, bitrate,
                                   progress=progress, safe=safe, salvage=salvage)
        else:
            spec, frames = stage_frames(ffmpeg, src, Path(folder), duration, color)
            encode_bink(bink_exe, spec, temp, bitrate)
        print(f"    {frames} frames -> Bink 2 at {bitrate // 1000} KB/s")
        with temp.open("rb") as stream:
            header = stream.read(36)
        size = temp.stat().st_size
        if (len(header) < 36 or not header.startswith(b"KB2")
                or struct.unpack_from("<II", header, 4) != (size - 8, frames)
                or struct.unpack_from("<IIII", header, 20) != (VIDEO_W, VIDEO_H, VIDEO_FPS, 1)):
            raise BuildError("Bink 2 output is incomplete or has the wrong frame count, resolution or frame rate.")
        dst.parent.mkdir(exist_ok=True)
        temp.replace(dst)
        print(f"    {size / 1e6:.1f} MB")


def run_watched(cmd: list[str], outputs: list[Path], stall: int = 180,
                poll: float = 3.0) -> None:
    """Run a command, and stop waiting once its output stops growing.

    Bink creates a window, so it cannot run under Wine with the graphics driver
    disabled, and anything that puts a dialog on that window blocks forever. A
    batch that hits one waits until someone notices.

    Rather than trust it to exit, watch the file it is writing. Progress is
    growth; the process is given `stall` seconds of no growth before being
    killed. Whether that killed a hang or a finished process that would not quit
    does not matter here: the caller checks the output is a valid Bink file
    either way.
    """
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    largest = 0
    last_growth = time.monotonic()
    while proc.poll() is None:
        time.sleep(poll)
        size = 0
        for path in outputs:
            try:
                size = max(size, path.stat().st_size)
            except FileNotFoundError:
                pass
        if size > largest:
            largest, last_growth = size, time.monotonic()
        elif time.monotonic() - last_growth > stall:
            proc.kill()
            proc.wait()
            return
    proc.wait()


# ------------------------------------------------------------------- pack


def clean_title(title: str) -> str:
    """Drop the bracketed markers USDB charts append, e.g. 'Eté 90 [DUET]'."""
    return re.sub(r"\s*\[[^\]]*\]", "", title).strip() or title.strip()


def song_id_from_title(title: str) -> str:
    """'C'est la Vie (MIK)' -> 'CEstLaVieMIK', matching retail ids."""
    plain = unicodedata.normalize("NFKD", title)
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    tokens = [t for t in re.split(r"[^0-9A-Za-z]+", plain) if t]
    if not tokens:
        raise BuildError(f"cannot derive an id from title {title!r}")
    # Keep acronyms as written, title-case everything else.
    return "".join(t if t.isupper() and len(t) > 1 else t[:1].upper() + t[1:]
                   for t in tokens)


def catalog_path(pack: Path) -> Path:
    name = (pack / "name.txt").read_text(encoding="utf-8").strip()
    return pack / f"{name}.json"


def load_catalog(pack: Path) -> dict:
    path = catalog_path(pack)
    if not path.exists():
        raise BuildError(f"{path} not found -- run 'init' first")
    return json.loads(path.read_text(encoding="utf-8"))


def save_catalog(pack: Path, catalog: dict) -> None:
    catalog_path(pack).write_text(
        json.dumps(catalog, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")


PARAM_SFX = """\
<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<paramsfo>
<param key="FORMAT">obs</param>
<param key="CATEGORY">ac</param>
<param key="CONTENT_ID">{content_id}</param>
<param key="TITLE_ID">{title_id}</param>
<param key="VERSION">01.00</param>
<param key="TITLE">{title}</param>
<param key="ATTRIBUTE">0</param>
</paramsfo>
"""


# --------------------------------------------------------------- commands


def cmd_init(args) -> int:
    pack = Path(args.pack_dir)
    for sub in SUBDIRS:
        (pack / "Songs" / sub).mkdir(parents=True, exist_ok=True)
    (pack / "sce_sys").mkdir(exist_ok=True)
    (pack / "name.txt").write_text(args.name, encoding="utf-8")

    catalog = pack / f"{args.name}.json"
    if not catalog.exists():
        catalog.write_text(
            json.dumps({"name": args.pack_label, "songs": []}, indent=4,
                       ensure_ascii=False) + "\n", encoding="utf-8")

    (pack / "param.sfx").write_text(
        PARAM_SFX.format(content_id=args.content_id,
                         title_id=args.content_id.split("-")[1].split("_")[0],
                         title=args.title), encoding="utf-8")
    print(f"initialised pack at {pack}")
    print(f"  name.txt      {args.name}")
    print(f"  catalog       {catalog.name}")
    print(f"  CONTENT_ID    {args.content_id}")
    return 0


def song_length(song: dict, tags: dict, clock, duration: float) -> float:
    """Where the chart ends, never past the end of the audio."""
    if tags.get("END"):
        return min(parse_number(tags["END"]) / 1000.0, duration)
    last = song["notes"][-1]
    return min(clock(last["start"] + last["length"]) + 1.0, duration)


def write_charts(songs: Path, song_id: str, song: dict, clock, song_end: float,
                 tags: dict, args, no_lyrics: bool = False) -> int:
    """Write both .vxla files and report the transposition applied."""
    language = (tags.get("LANGUAGE") or args.language).lower()
    bonus = not getattr(args, "no_bonus_notes", False)
    transpose = getattr(args, "transpose", None)
    shift = octave_shift(song) if transpose is None else transpose
    if shift:
        print(f"    transposed {shift:+d} semitones into singing range")

    (songs / "vxla" / f"{song_id}.vxla").write_bytes(
        build_vxla(song, clock, song_end, language, bonus,
                   transpose=shift, no_lyrics=no_lyrics).encode("utf-8"))
    (songs / "vxla_feat" / f"{song_id}_feat.vxla").write_bytes(
        build_vxla(song, clock, song_end, language, bonus, feat=True,
                   transpose=shift, no_lyrics=no_lyrics).encode("utf-8"))
    return shift


def resolve_asset(tags: dict, key: str, txt_path: Path, override: str | None):
    """Locate a media file referenced by an UltraStar tag."""
    if override:
        path = Path(override)
        if not path.exists():
            raise BuildError(f"{path} not found")
        return path
    name = tags.get(key)
    if not name:
        return None
    # USDB writes streaming descriptors here, e.g. "#VIDEO:v=Y1sWOW23md0,co=..."
    # rather than a filename. Nothing local to use.
    if "=" in name and "," in name:
        return None
    path = txt_path.parent / name
    return path if path.exists() else None


def cmd_add(args, progress=None) -> int:
    pack = Path(args.pack)
    txt = Path(args.song)
    if not (pack / "name.txt").exists():
        raise BuildError(f"{pack} is not an initialised pack -- run 'init' first")

    song = parse_ultrastar(txt)
    tags = song["tags"]
    clock = make_clock(tags)
    title = clean_title(tags["TITLE"])
    song_id = args.id or song_id_from_title(title)
    no_lyrics = is_no_lyrics(tags, args)

    # Checked before touching ffmpeg: two different songs can derive the same
    # id -- "Dernière Danse" by Kyo collides with the retail pack's entry --
    # and overwriting silently destroys the audio, chart and cover already there.
    existing = {s["id"]: s for s in load_catalog(pack)["songs"]}
    if song_id in existing and not args.replace and not (args.charts_only
                                                        or args.video_only):
        other = existing[song_id]
        raise BuildError(
            f"{song_id} is already in this pack ({other['artist']} - {other['title']}). "
            f"Pass --replace to overwrite it, or --id to give this song another name.")

    if args.charts_only:
        # Rewriting the two .vxla files after a converter fix should not cost
        # an hour of re-encoding audio that has not changed.
        songs = pack / "Songs"
        existing_audio = songs / "audio" / f"{song_id}.ogg"
        if not existing_audio.exists():
            raise BuildError(f"--charts-only needs {song_id} already in the pack")
        song_end = song_length(song, tags, clock, probe_duration(existing_audio))
        write_charts(songs, song_id, song, clock, song_end, tags, args, no_lyrics=no_lyrics)
        print(f"[{song_id}] charts rewritten")
        return 0

    if args.video_only:
        # Adding backgrounds to a finished pack. Re-encoding the audio would
        # add nothing and, over a whole library, hours.
        songs = pack / "Songs"
        existing_audio = songs / "audio" / f"{song_id}.ogg"
        if not existing_audio.exists():
            raise BuildError(f"--video-only needs {song_id} already in the pack")
        bk2 = songs / "videos" / f"{song_id}.bk2"
        if bk2.exists() and not args.replace:
            print(f"[{song_id}] video already present, left as is")
            return 0
        video_src = resolve_asset(tags, "VIDEO", txt, args.video)
        if video_src is None:
            print(f"[{song_id}] no source video, left as is")
            return 0
        bink_exe = args.bink_exe or native_bink() or shutil.which("radvideo64.exe")
        if not bink_exe:
            raise BuildError("--video-only needs --bink-exe")
        duration = probe_duration(existing_audio)
        print(f"[{song_id}] video")
        write_video(require_ffmpeg(), bink_exe, video_src, bk2, duration,
                    args.video_color, args.video_bitrate, progress=progress)
        return 0

    ffmpeg = require_ffmpeg()
    orig_audio_src = (resolve_asset(tags, "MP3", txt, args.audio)
                      or resolve_asset(tags, "AUDIO", txt, None))
    if orig_audio_src is None:
        raise BuildError("no audio file: set #MP3 in the .txt or pass --audio")
    cover_src = resolve_asset(tags, "COVER", txt, args.cover) if args.cover != "" else None
    video_src = resolve_asset(tags, "VIDEO", txt, args.video) if args.video != "" else None

    with media_formats.staged_audio(orig_audio_src, ffmpeg) as audio_src:
        duration = probe_duration(audio_src)
        song_end = song_length(song, tags, clock, duration)
        duet = is_duet(song)

        print(f"[{song_id}] {tags['ARTIST']} - {title}  ({duration:.1f}s)"
              + ("  duet" if duet else ""))

        # A failed conversion must not publish an orphaned video or overwrite a working song.
        stage = pack / "_stage"
        stage.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=stage) as folder:
            songs = Path(folder) / "Songs"
            for sub in SUBDIRS:
                (songs / sub).mkdir(parents=True)

            bink_exe = args.bink_exe
            if not args.no_video and not bink_exe:
                bink_exe = (native_bink() if video_src else None) or shutil.which("radvideo64.exe")
            run_video = not args.no_video and bool(bink_exe)

            prog_lock = threading.Lock()
            parts = {"video": 0.0, "audio": 0.0, "preview": 0.0, "cover": 0.0, "charts": 0.0}
            weights = ({"video": 0.72, "audio": 0.16, "preview": 0.05, "cover": 0.05, "charts": 0.02}
                       if run_video else
                       {"video": 0.0, "audio": 0.65, "preview": 0.18, "cover": 0.12, "charts": 0.05})
            last_stage = ["Converting song" if not run_video else "Converting audio & video"]

            def report_part(part: str, val: float, stage_text: str | None = None, detail: str = ""):
                if not progress:
                    return
                with prog_lock:
                    parts[part] = max(parts[part], min(1.0, val))
                    if stage_text:
                        last_stage[0] = stage_text
                    total = min(0.96, sum(parts[k] * weights[k] for k in weights))
                    progress(total, last_stage[0], detail)

            def do_video():
                print("  video" + ("" if video_src else f"  (solid {args.video_color})"))
                write_video(ffmpeg, bink_exe, video_src, songs / "videos" / f"{song_id}.bk2",
                            duration, args.video_color, args.video_bitrate,
                            progress=lambda v, st, det="": report_part("video", v, st, det))

            def do_audio():
                print("  audio")
                encode_audio(ffmpeg, audio_src, songs / "audio" / f"{song_id}.ogg", duration,
                             progress=lambda v, det="": report_part("audio", v, None, det if not run_video else ""))

            preview_start = (args.preview_start if args.preview_start is not None
                             else min(clock(song["notes"][0]["start"]),
                                      max(duration - PREVIEW_SECONDS, 0.0)))

            def do_preview():
                print(f"  preview (from {preview_start:.1f}s)")
                encode_preview(ffmpeg, audio_src,
                               songs / "audio_preview" / f"{song_id}_preview.ogg", preview_start)
                report_part("preview", 1.0)

            def do_cover():
                print("  cover")
                cover_dst = songs / "covers" / f"{song_id}.png"
                if cover_src:
                    encode_cover(ffmpeg, cover_src, cover_dst)
                else:
                    vsrc = video_src
                    if vsrc and not args.video and not vsrc.resolve().is_relative_to(txt.parent.resolve()):
                        vsrc = None
                    if not auto_cover(ffmpeg, orig_audio_src, vsrc, cover_dst, args.video_color):
                        print("    no artwork or usable video, wrote a solid placeholder")
                report_part("cover", 1.0)

            def do_charts():
                print("  vxla" + ("  (no lyrics)" if no_lyrics else
                                  "  (P2 -> the *2 layers of _feat)" if duet
                                  else "  (_feat second-voice layers left empty)"))
                write_charts(songs, song_id, song, clock, song_end, tags, args, no_lyrics=no_lyrics)
                print("  beats")
                beats = build_beats(song_id, parse_number(tags["BPM"]), duration)
                (songs / "beats" / f"{song_id}.json").write_text(
                    json.dumps(beats, indent=1, ensure_ascii=False), encoding="utf-8")
                report_part("charts", 1.0)

            if args.no_video:
                print("  video: skipped")
            elif not bink_exe:
                print("  video: skipped, no --bink-exe given")

            tasks = [do_audio, do_preview, do_cover, do_charts]
            if run_video:
                tasks.insert(0, do_video)
            with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
                futures = [pool.submit(fn) for fn in tasks]
                for fut in futures:
                    fut.result()

            for path in songs.glob("*/*"):
                dest = pack / "Songs" / path.relative_to(songs)
                dest.parent.mkdir(exist_ok=True)
                path.replace(dest)
    return finish(pack, song_id, tags, title, args)


_catalog_lock = threading.Lock()


def finish(pack: Path, song_id: str, tags: dict, title: str, args) -> int:
    """Append or replace this song's catalog entry."""
    with _catalog_lock:
        catalog = load_catalog(pack)
        catalog["songs"] = [s for s in catalog["songs"] if s["id"] != song_id]
        catalog["songs"].append({
            "id": song_id,
            "artist": tags["ARTIST"],
            "title": title,
            "gender": args.gender,
            "year": int(tags.get("YEAR") or args.year),
            "timeless": "Timeless" if args.timeless else "",
            "genre": args.genre,
            "theme": args.theme,
            "difficulty": args.difficulty,
            "coopfriendly": "Coop" if args.coop else "",
        })
        save_catalog(pack, catalog)
        count = len(catalog["songs"])
    print(f"  catalog: {count} song(s)")
    return 0


GP4_TEMPLATE = """\
<?xml version="1.0"?>
<psproject xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" \
xmlns:xsd="http://www.w3.org/2001/XMLSchema" fmt="gp4" version="1000">
  <volume>
    <volume_type>pkg_ps4_ac_data</volume_type>
    <volume_ts>{ts}</volume_ts>
    <package content_id="{content_id}" passcode="{passcode}" \
entitlement_key="{passcode}" c_date="{date}" />
  </volume>
  <files img_no="0">
{files}
  </files>
  <rootdir>
    <dir targ_name="sce_sys" />
    <dir targ_name="Songs">
{dirs}
    </dir>
  </rootdir>
</psproject>
"""


def cmd_gp4(args) -> int:
    """Rewrite Project.gp4 from what is actually on disk.

    pkg_build packages exactly the files the project lists, so a song added
    after the project was generated is silently left out of the PKG unless the
    list is refreshed.
    """
    pack = Path(args.pack_dir)
    project = pack / "Project.gp4"

    content_id, passcode, ts, date = args.content_id, args.passcode, None, None
    if project.exists():
        text = project.read_text(encoding="utf-8")
        for pattern, name in ((r'content_id="([^"]+)"', "content_id"),
                              (r'passcode="([^"]+)"', "passcode"),
                              (r"<volume_ts>([^<]+)</volume_ts>", "ts"),
                              (r'c_date="([^"]+)"', "date")):
            found = re.search(pattern, text)
            if found:
                value = found.group(1)
                if name == "content_id" and not args.content_id_given:
                    content_id = value
                elif name == "passcode" and not args.passcode_given:
                    passcode = value
                elif name == "ts":
                    ts = value
                elif name == "date":
                    date = value

    if ts is None:
        # No timestamp source and Date.now() is not something a build should
        # bake in silently; the console does not check it.
        ts, date = "2020-01-01 00:00:00", "2020-01-01"

    skip = {"Project.gp4"}
    entries = []
    for path in sorted(pack.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(pack).as_posix()
        if rel in skip or rel.startswith("_stage/") or path.name == ".DS_Store":
            continue
        entries.append(f'    <file targ_path="{rel}" orig_path="{rel}" />')

    dirs = "\n".join(f'      <dir targ_name="{sub}" />' for sub in SUBDIRS)
    project.write_text(
        GP4_TEMPLATE.format(ts=ts, date=date, content_id=content_id,
                            passcode=passcode, files="\n".join(entries), dirs=dirs),
        encoding="utf-8")
    print(f"{project}: {len(entries)} file(s), content_id {content_id}")
    return 0


def cmd_check(args) -> int:
    pack = Path(args.pack_dir)
    catalog = load_catalog(pack)
    songs = pack / "Songs"
    problems = 0
    for entry in catalog["songs"]:
        missing = [f"{sub}/{tpl.format(id=entry['id'])}"
                   for sub, tpl in SONG_FILES.items()
                   if not (songs / sub / tpl.format(id=entry["id"])).exists()]
        if missing:
            problems += 1
            print(f"{entry['id']}: missing {', '.join(missing)}")

    listed = {e["id"] for e in catalog["songs"]}
    for path in sorted((songs / "vxla").glob("*.vxla")):
        if path.stem not in listed:
            problems += 1
            print(f"{path.stem}: files present but absent from the catalog")

    # _stage holds Bink input that must not end up inside the PKG
    staged = list((pack / "_stage").glob("*")) if (pack / "_stage").exists() else []
    if staged:
        problems += 1
        print(f"_stage/ still holds {len(staged)} file(s) awaiting Bink encoding; "
              f"delete the folder before packaging")

    total = sum(f.stat().st_size for f in pack.rglob("*")
                if f.is_file() and "_stage" not in f.parts)
    print(f"{len(catalog['songs'])} song(s), {total / 1e6:.1f} MB, {problems} problem(s)")
    return 1 if problems else 0


# ------------------------------------------------------------------- main


def main(argv=None, progress=None) -> int:
    parser = argparse.ArgumentParser(
        prog="letssing", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create an empty song pack")
    p.add_argument("pack_dir")
    p.add_argument("--name", default="songs_fr",
                   help="pack name, also the catalog filename (default: songs_fr)")
    p.add_argument("--pack-label", default="Fr",
                   help='"name" field inside the catalog (default: Fr)')
    p.add_argument("--content-id", default="EP3617-CUSA46879_00-LS2025FRADLC0000")
    p.add_argument("--title", default="Let's Sing 2025 custom songs")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("add", help="convert one UltraStar song into the pack")
    p.add_argument("song", help="path to the UltraStar .txt")
    p.add_argument("--pack", required=True)
    p.add_argument("--id", help="override the derived song id")
    p.add_argument("--replace", action="store_true",
                   help="overwrite a song already in the pack with this id")
    p.add_argument("--audio", help="override #MP3")
    p.add_argument("--cover", help="override #COVER (pass an empty string to use embedded art or a video frame)")
    p.add_argument("--video", help="override #VIDEO")
    p.add_argument("--preview-start", type=float,
                   help="preview start in seconds (default: first sung note)")
    p.add_argument("--video-color", default=VIDEO_COLOR,
                   help="background colour when there is no video (default: 0x1A1A2E)")
    p.add_argument("--video-bitrate", type=int, default=VIDEO_BITRATE,
                   help="Bink data rate in bytes per second; retail videos run at "
                        "300000 (47 MB a song), the default 100000 gives ~20 MB")
    p.add_argument("--bink-exe",
                   help="path to Mobipeg's ffmpeg or the legacy RAD radvideo64.exe")
    p.add_argument("--no-video", action="store_true",
                   help="ship no background video at all; keeps a song near 5 MB "
                        "instead of 55 MB, but the game may require one")
    p.add_argument("--gender", default="Both", choices=GENDERS)
    p.add_argument("--difficulty", default="Medium", choices=DIFFICULTIES)
    p.add_argument("--genre", default="Pop", choices=GENRES)
    p.add_argument("--theme", default="Love", choices=THEMES)
    p.add_argument("--year", type=int, default=2020, help="fallback when #YEAR is absent")
    p.add_argument("--language", default="english", help="fallback when #LANGUAGE is absent")
    p.add_argument("--timeless", action="store_true")
    p.add_argument("--coop", action="store_true")
    p.add_argument("--no-bonus-notes", action="store_true",
                   help="do not turn UltraStar golden notes into #h bonus notes")
    p.add_argument("--no-lyrics", action="store_true",
                   help="omit on-screen lyrics while keeping pitch bars and scoring")
    p.add_argument("--transpose", type=int,
                   help="semitones to shift the chart, overriding the automatic "
                        "octave correction; 0 disables it")
    p.add_argument("--charts-only", action="store_true",
                   help="rewrite only the two .vxla files for a song already in "
                        "the pack, leaving its audio and cover alone")
    p.add_argument("--video-only", action="store_true",
                   help="encode only the background video for a song already in "
                        "the pack; skips songs whose chart names no video")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("gp4", help="refresh Project.gp4 from the files on disk")
    p.add_argument("pack_dir")
    p.add_argument("--content-id", default="EP3617-CUSA46879_00-LS2025FRADLC0000",
                   help="only used when Project.gp4 does not already exist")
    p.add_argument("--passcode", default="0" * 32)
    p.set_defaults(func=cmd_gp4)

    p = sub.add_parser("check", help="verify a pack is complete and consistent")
    p.add_argument("pack_dir")
    p.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    raw = argv if argv is not None else sys.argv[1:]
    args.content_id_given = "--content-id" in raw
    args.passcode_given = "--passcode" in raw
    try:
        if args.func is cmd_add:
            return cmd_add(args, progress=progress)
        return args.func(args)
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

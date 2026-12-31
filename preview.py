"""Play one local song preview at a time, extract waveforms, and bridge charts with the editor."""

import array
import atexit
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from bisect import bisect_right
from contextlib import ExitStack
from pathlib import Path

import letssing as core
import media_formats

if os.name == "nt":
    import winsound
else:
    winsound = None


_playback = ExitStack()
_win_pcm_cache: dict[str, object] = {"key": None, "path": None}


def describe(pack: Path, song_id: str, duration: int) -> dict:
    """Read the complete chart on the packaged audio timeline in milliseconds."""
    pack = pack.resolve()
    songs = pack / "Songs"
    if not re.fullmatch(r"[\w-]+", song_id):
        raise ValueError("Invalid song ID.")
    chart = songs / "vxla_feat" / f"{song_id}_feat.vxla"
    if not chart.is_file():
        chart = songs / "vxla" / f"{song_id}.vxla"
    if not chart.resolve().is_relative_to(pack):
        raise ValueError("The chart must be inside this pack.")

    def layer(name):
        return document.findall(f"./IntervalLayer[@name='{name}']/Interval")

    def ms(item, key="t1"):
        return round(float(item.attrib[key]) * 1000)

    notes = []
    try:
        document = ET.parse(chart)
        for player, suffix in ((1, ""), (2, "2")):
            pages = sorted(ms(item) for item in layer("pages" + suffix))
            lyrics = {ms(item): item for item in layer("lyrics" + suffix)}
            held = None
            for item in layer(f"notes{suffix}_full"):
                match = re.fullmatch(r"#p(-?\d+)#\.(.*)", item.get("value", ""))
                if not match:
                    continue
                start = ms(item)
                end = min(duration, ms(item, "t2"))
                if end <= max(0, start):
                    continue
                line = max(0, bisect_right(pages, start) - 1)
                syllable = match[2].removesuffix("#h")
                lyric = lyrics.get(start)
                if lyric is None:
                    text, lyric_end = ("" if syllable == "-" else syllable), end
                else:
                    text = lyric.get("value", "")
                    lyric_end = max(end, min(duration, ms(lyric, "t2")))
                if held and held["line"] != line:
                    held = None
                if text.strip() in ("~", r"\~"):  # Older packs stored literal continuations.
                    if held:
                        held["lyric_end"] = max(held["lyric_end"], lyric_end)
                        if text.endswith(" "):
                            held["text"] = held["text"].rstrip() + " "
                    text = ""
                elif lyric is None and held and start < held["lyric_end"]:
                    text = ""
                note = {"start": max(0, start), "end": end, "lyric_end": lyric_end,
                        "pitch": int(match[1]), "text": text,
                        "player": player, "line": line, "bonus": match[2].endswith("#h")}
                notes.append(note)
                if text:
                    held = note
    except (ET.ParseError, KeyError, ValueError, OverflowError) as exc:
        raise core.BuildError(f"Invalid preview chart {chart.name}: {exc}") from exc

    notes.sort(key=lambda note: note["start"])
    return {"notes": notes}


def _read_pack_bpm(pack: Path, song_id: str) -> int:
    beats_path = pack / "Songs" / "beats" / f"{song_id}.json"
    if beats_path.is_file():
        try:
            data = json.loads(beats_path.read_text(encoding="utf-8"))
            val = float(data["bpm"][0]["value"])
            return _musical_bpm(val)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            pass
    return 120


def _musical_bpm(raw: float) -> int:
    bpm = float(raw) if raw and raw > 0 else 120.0
    if bpm > 240.0:
        # Autochart emits grid = musical_bpm * 6; try dividing by 6 first.
        if 40.0 <= bpm / 6.0 <= 240.0:
            bpm /= 6.0
        else:
            while bpm > 240.0:
                bpm /= 2.0
    while bpm < 40.0:
        bpm *= 2.0
    return max(40, min(240, int(round(bpm))))


def describe_editor_pack(pack: Path, song_id: str, duration: int) -> dict:
    """Read a packaged song's VXLA into editable millisecond notes, line breaks, and BPM."""
    pack = pack.resolve()
    songs = pack / "Songs"
    if not re.fullmatch(r"[\w-]+", song_id):
        raise ValueError("Invalid song ID.")
    chart = songs / "vxla_feat" / f"{song_id}_feat.vxla"
    if not chart.is_file():
        chart = songs / "vxla" / f"{song_id}.vxla"
    if not chart.is_file() or not chart.resolve().is_relative_to(pack):
        raise ValueError("The song's chart file is missing.")

    def layer(name):
        return document.findall(f"./IntervalLayer[@name='{name}']/Interval")

    def ms(item, key="t1"):
        return round(float(item.attrib[key]) * 1000)

    notes: list[dict] = []
    breaks_set: set[int] = set()
    has_any_lyrics = False
    language = "english"
    try:
        document = ET.parse(chart)
        lang_items = layer("language")
        if lang_items and lang_items[0].get("value"):
            language = lang_items[0].get("value").strip().lower()

        for player, suffix in ((1, ""), (2, "2")):
            pages = sorted(ms(item) for item in layer("pages" + suffix))
            for boundary in pages:
                if 10 < boundary < max(10, duration - 10):
                    breaks_set.add(boundary)
            lyric_items = layer("lyrics" + suffix)
            if lyric_items:
                has_any_lyrics = True
            lyrics = {ms(item): item for item in lyric_items}
            held_end = -1
            prev_line = -1
            prev_ended_space = True

            for item in layer(f"notes{suffix}_full"):
                match = re.fullmatch(r"#p(-?\d+)#\.(.*)", item.get("value", ""))
                if not match:
                    continue
                start = max(0, ms(item))
                end = min(duration, ms(item, "t2"))
                if end <= start:
                    continue
                pitch = int(match[1])
                bonus = match[2].endswith("#h")
                raw_syl = match[2].removesuffix("#h")
                line = max(0, bisect_right(pages, start) - 1)
                if line != prev_line:
                    held_end = -1
                    prev_ended_space = True
                    prev_line = line

                lyric = lyrics.get(start)
                if raw_syl == "-" and lyric is None:
                    notes.append({
                        "start": start, "end": end, "pitch": pitch,
                        "text": "", "new_word": True, "player": player, "kind": "F",
                    })
                    prev_ended_space = True
                    held_end = -1
                    continue

                kind = "*" if bonus else ":"
                if lyric is not None:
                    lval = lyric.get("value", "")
                    held_end = max(end, min(duration, ms(lyric, "t2")))
                    if lval.strip() in ("~", r"\~"):
                        text = "~"
                        new_word = False
                    else:
                        text = lval.rstrip()
                        new_word = prev_ended_space
                    prev_ended_space = lval.endswith(" ")
                elif held_end > start:
                    text = "~"
                    new_word = False
                else:
                    text = "" if raw_syl == "-" else raw_syl
                    new_word = prev_ended_space
                    prev_ended_space = True
                notes.append({
                    "start": start, "end": end, "pitch": pitch,
                    "text": text, "new_word": new_word, "player": player, "kind": kind,
                })
    except (ET.ParseError, KeyError, ValueError, OverflowError) as exc:
        raise core.BuildError(f"Invalid chart {chart.name}: {exc}") from exc

    notes.sort(key=lambda n: (n["start"], n["player"]))
    no_lyrics = bool(notes) and not has_any_lyrics and not any(
        n["text"].strip(" ♪~") for n in notes if n["kind"] != "F"
    )
    return {
        "notes": notes,
        "breaks": sorted(breaks_set),
        "bpm": _read_pack_bpm(pack, song_id),
        "no_lyrics": no_lyrics,
        "language": language,
    }


def describe_editor_ultrastar(text: str, duration: int) -> dict:
    """Parse an UltraStar .txt string into editable millisecond notes, breaks, and BPM."""
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder) / "chart.txt"
        tmp.write_text(text, encoding="utf-8")
        parsed = core.parse_ultrastar(tmp)

    tags = parsed["tags"]
    clock = core.make_clock(tags)
    shift = core.octave_shift(parsed)
    bpm = _musical_bpm(core.parse_number(tags["BPM"]))
    no_lyrics = core.is_no_lyrics(tags)
    ordered_breaks = sorted(parsed["breaks"])
    breaks_ms = sorted({
        ms_val
        for beat in ordered_breaks
        for ms_val in (round(clock(beat) * 1000),)
        if 10 < ms_val < max(10, duration - 10)
    })

    notes: list[dict] = []
    for player in sorted({n["player"] for n in parsed["notes"]}):
        voice = [n for n in parsed["notes"] if n["player"] == player]
        prev_line = -1
        prev_ended_space = True
        for n in voice:
            start = max(0, round(clock(n["start"]) * 1000))
            end = round(clock(n["start"] + n["length"]) * 1000)
            if duration > 0:
                start = min(start, max(0, duration - 20))
                end = min(duration, max(start + 20, end))
            else:
                end = max(start + 20, end)
            pitch = int(n["pitch"]) + core.MIDI_OFFSET + shift
            line = bisect_right(ordered_breaks, n["start"])
            if line != prev_line:
                prev_ended_space = True
                prev_line = line
            kind = "F" if n["kind"] == "F" else ("*" if n["kind"] in ("*", "G") else ":")
            raw = n["text"]
            stripped = raw.strip()
            if kind == "F":
                syl = ""
                new_word = True
                prev_ended_space = True
            elif no_lyrics:
                syl = ""
                new_word = True
                prev_ended_space = True
            elif stripped in ("~", r"\~"):
                syl = "~"
                new_word = False
                if raw.endswith(" "):
                    prev_ended_space = True
            else:
                syl = stripped
                new_word = prev_ended_space or raw.startswith(" ")
                prev_ended_space = raw.endswith(" ")
            notes.append({
                "start": start, "end": end, "pitch": pitch,
                "text": syl, "new_word": new_word,
                "player": 2 if player != 1 else 1, "kind": kind,
            })

    notes.sort(key=lambda n: (n["start"], n["player"]))
    return {
        "notes": notes,
        "breaks": breaks_ms,
        "bpm": bpm,
        "no_lyrics": no_lyrics,
        "title": core.clean_title(tags.get("TITLE", "")),
        "artist": tags.get("ARTIST", ""),
        "language": (tags.get("LANGUAGE") or "english").strip().lower(),
    }


def _normalize_editor_notes(notes: list[dict], duration_ms: int) -> list[dict]:
    cleaned: list[dict] = []
    for raw in notes:
        start = max(0, int(round(float(raw.get("start", 0)))))
        end = max(start + 20, int(round(float(raw.get("end", start + 250)))))
        if duration_ms > 0:
            if start >= duration_ms:
                continue
            end = min(duration_ms, end)
            if end <= start:
                continue
        pitch = max(24, min(108, int(round(float(raw.get("pitch", 60))))))
        player = 2 if int(raw.get("player", 1)) == 2 else 1
        kind = str(raw.get("kind", ":")).strip()
        if kind not in (":", "*", "F"):
            kind = ":"
        text = str(raw.get("text", "")).replace("\r", " ").replace("\n", " ").strip()
        new_word = bool(raw.get("new_word", True))
        cleaned.append({
            "start": start, "end": end, "pitch": pitch,
            "text": text, "new_word": new_word, "player": player, "kind": kind,
        })
    cleaned.sort(key=lambda n: (n["player"], n["start"], n["end"]))
    return cleaned


def editor_to_preview_notes(notes: list[dict], breaks: list[int], duration_ms: int,
                            *, no_lyrics: bool = False) -> list[dict]:
    """Convert editor notes + breaks directly to preview.describe note format."""
    cleaned = _normalize_editor_notes(notes, duration_ms)
    ordered_breaks = sorted({int(b) for b in breaks if 0 < int(b) < max(1, duration_ms)})
    out: list[dict] = []
    for player in (1, 2):
        voice = [n for n in cleaned if n["player"] == player]
        if not voice:
            continue
        lines = [bisect_right(ordered_breaks, n["start"]) for n in voice]
        held = None
        for idx, n in enumerate(voice):
            line = lines[idx]
            if held and held["line"] != line:
                held = None
            is_last_on_line = (idx + 1 == len(voice)) or (lines[idx + 1] != line)
            next_is_new_word = (not is_last_on_line) and voice[idx + 1]["new_word"] and voice[idx + 1]["text"] != "~"
            if n["kind"] == "F" or no_lyrics:
                disp = ""
                held = None
            elif n["text"] in ("~", r"\~"):
                disp = ""
                if held:
                    held["lyric_end"] = max(held["lyric_end"], n["end"])
                    if not is_last_on_line and next_is_new_word:
                        held["text"] = held["text"].rstrip() + " "
                else:
                    disp = "♪" + (" " if next_is_new_word else "")
            else:
                base = n["text"] or "♪"
                disp = base + (" " if next_is_new_word else "")
            item = {
                "start": n["start"],
                "end": n["end"],
                "lyric_end": n["end"],
                "pitch": n["pitch"],
                "text": disp,
                "player": player,
                "line": line,
                "bonus": n["kind"] == "*",
            }
            out.append(item)
            if disp:
                held = item
    out.sort(key=lambda n: (n["start"], n["player"]))
    return out


def _build_editor_voice_layers(voice: list[dict], breaks_ms: list[int], song_end: float,
                               bonus_notes: bool, no_lyrics: bool):
    if not voice:
        return [], [], []
    ordered_breaks = sorted({b for b in breaks_ms if 10 < b < round(song_end * 1000) - 10})
    boundaries = [0.0]
    for b in ordered_breaks:
        sec = round(b / 1000.0, 3)
        if sec > boundaries[-1] + 0.001 and sec < song_end - 0.001:
            boundaries.append(sec)
    boundaries.append(round(song_end, 3))
    pages = [(boundaries[i], boundaries[i + 1], "")
             for i in range(len(boundaries) - 1) if boundaries[i + 1] > boundaries[i]]

    line_ids = [bisect_right(ordered_breaks, n["start"]) for n in voice]
    lyrics: list[tuple[float, float, str]] = []
    notes_full: list[tuple[float, float, str]] = []
    last_lyric_line = -1

    for idx, n in enumerate(voice):
        t1 = round(n["start"] / 1000.0, 3)
        t2 = round(max(n["end"], n["start"] + 20) / 1000.0, 3)
        midi = n["pitch"]
        line = line_ids[idx]
        if n["kind"] == "F":
            notes_full.append((t1, t2, f"#p{midi}#.-"))
            last_lyric_line = -1
            continue

        suffix = "#h" if (bonus_notes and n["kind"] == "*") else ""
        if no_lyrics:
            notes_full.append((t1, t2, f"#p{midi}#.{suffix}"))
            continue

        is_last_on_line = (idx + 1 == len(voice)) or (line_ids[idx + 1] != line)
        next_starts_word = (
            not is_last_on_line
            and voice[idx + 1]["kind"] != "F"
            and voice[idx + 1]["text"] not in ("~", r"\~")
            and voice[idx + 1]["new_word"]
        )
        raw_text = n["text"].strip()
        if raw_text in ("~", r"\~"):
            if lyrics and last_lyric_line == line:
                prev_t1, _prev_t2, prev_text = lyrics.pop()
                if is_last_on_line:
                    prev_text = prev_text.rstrip()
                elif next_starts_word:
                    prev_text = prev_text.rstrip() + " "
                lyrics.append((prev_t1, t2, prev_text))
                notes_full.append((t1, t2, f"#p{midi}#.{prev_text.strip()}{suffix}"))
                continue
            raw_text = "♪"
        if not raw_text:
            raw_text = "♪"
        out_text = raw_text if is_last_on_line else (raw_text + " " if next_starts_word else raw_text)
        lyrics.append((t1, t2, out_text))
        notes_full.append((t1, t2, f"#p{midi}#.{raw_text}{suffix}"))
        last_lyric_line = line

    return pages, lyrics, notes_full


def build_editor_vxla(notes: list[dict], breaks: list[int], duration: float,
                      *, language: str = "english", bonus_notes: bool = True,
                      feat: bool = False, no_lyrics: bool = False) -> str:
    """Render exact-millisecond VXLA XML directly from editor notes & breaks."""
    duration_ms = max(1000, round(duration * 1000))
    cleaned = _normalize_editor_notes(notes, duration_ms)
    if not cleaned:
        raise core.BuildError("Add at least one note before saving the chart.")

    last_end = max(n["end"] for n in cleaned) / 1000.0
    song_end = round(max(duration, last_end + 1.0), 3) if duration > 0 else round(last_end + 1.0, 3)

    voice1 = [n for n in cleaned if n["player"] == 1]
    voice2 = [n for n in cleaned if n["player"] == 2]
    if not voice1 and voice2:
        voice1, voice2 = voice2, []

    pages, lyrics, notes_full = _build_editor_voice_layers(
        voice1, breaks, song_end, bonus_notes, no_lyrics,
    )
    parts = ['<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n',
             '<AnnotationFile version="3.0">\r\n']
    parts.append(core.interval_layer("segments", [(0.0, song_end, "")]))
    if not feat:
        parts.append(core.interval_layer("practice", [(0.0, song_end, "practice")]))
    parts.append(core.interval_layer("pages", pages))
    parts.append(core.interval_layer("lyrics", lyrics))
    parts.append(core.interval_layer("notes_full", notes_full))
    if feat:
        pages2, lyrics2, notes2 = _build_editor_voice_layers(
            voice2, breaks, song_end, bonus_notes, no_lyrics,
        )
        parts.append(core.interval_layer("pages2", pages2))
        parts.append(core.interval_layer("lyrics2", lyrics2))
        parts.append(core.interval_layer("notes2_full", notes2))
    parts.append(core.interval_layer("language", [(0.0, song_end, language or "english")]))
    parts.append("</AnnotationFile>\r\n")
    return "".join(parts)


def editor_to_ultrastar(notes: list[dict], breaks: list[int], meta: dict) -> str:
    """Serialize millisecond editor notes & breaks into a valid UltraStar .txt chart."""
    duration_ms = int(meta.get("duration", 0) or 0)
    cleaned = _normalize_editor_notes(notes, duration_ms)
    if not cleaned:
        raise core.BuildError("Add at least one note before saving the chart.")

    title = (meta.get("title") or "").strip() or "Untitled"
    artist = (meta.get("artist") or "").strip() or "Unknown artist"
    mp3 = (meta.get("mp3") or "").strip()
    cover = (meta.get("cover") or "").strip()
    video = (meta.get("video") or "").strip()
    no_lyrics = bool(meta.get("no_lyrics", False))
    language = (meta.get("language") or "").strip()
    year = str(meta.get("year") or "").strip()

    # #BPM:1500 with #GAP:0 gives exact 10 ms per UltraStar sixteenth beat (60000 / 6000 = 10 ms).
    grid_bpm = 1500
    lines = [f"#TITLE:{title}", f"#ARTIST:{artist}"]
    if mp3:
        lines.append(f"#MP3:{mp3}")
    if cover:
        lines.append(f"#COVER:{cover}")
    if video:
        lines.append(f"#VIDEO:{video}")
    if language:
        lines.append(f"#LANGUAGE:{language}")
    if re.fullmatch(r"[0-9]{4}", year):
        lines.append(f"#YEAR:{year}")
    lines.append(f"#BPM:{grid_bpm}")
    lines.append("#GAP:0")
    if no_lyrics:
        lines.append("#NOLYRICS:1")

    def to_beat(ms_val: int) -> int:
        return max(0, int(round(ms_val / 10.0)))

    ordered_breaks = sorted({int(b) for b in breaks if int(b) > 10})
    voice1 = [n for n in cleaned if n["player"] == 1]
    voice2 = [n for n in cleaned if n["player"] == 2]
    duet = bool(voice1 and voice2)

    def emit_voice(voice: list[dict]):
        brk_idx = 0
        prev_end = 0
        first_in_line = True
        for n in voice:
            while brk_idx < len(ordered_breaks) and ordered_breaks[brk_idx] <= n["start"]:
                if prev_end > 0:
                    lines.append(f"- {to_beat(ordered_breaks[brk_idx])}")
                    first_in_line = True
                brk_idx += 1
            sb = to_beat(n["start"])
            eb = max(sb + 1, to_beat(n["end"]))
            pitch = n["pitch"] - core.MIDI_OFFSET
            kind = n["kind"]
            if kind == "F":
                lines.append(f"F {sb} {eb - sb} {pitch} -")
            elif no_lyrics:
                lines.append(f"{kind} {sb} {eb - sb} {pitch}  ")
            elif n["text"] in ("~", r"\~"):
                lines.append(f"{kind} {sb} {eb - sb} {pitch} ~")
            else:
                word = n["text"] or "♪"
                prefix = " " if (n["new_word"] and not first_in_line) else (" " if n["new_word"] else "")
                lines.append(f"{kind} {sb} {eb - sb} {pitch} {prefix}{word}")
            prev_end = eb
            first_in_line = False

    if duet:
        lines.append("P1")
        emit_voice(voice1)
        lines.append("P2")
        emit_voice(voice2)
    else:
        emit_voice(voice1 or voice2)
    lines.append("E")
    return "\n".join(lines) + "\n"


def waveform(source: Path, duration_ms: int, out_path: Path, bin_ms: int = 20) -> int:
    """Decode audio cheaply at 4 kHz mono and write 0..255 peak bytes (one per bin_ms)."""
    if not source.is_file() or duration_ms <= 0:
        out_path.write_bytes(b"")
        return 0
    ffmpeg = core.require_ffmpeg()
    rate = 4000
    samples_per_bin = max(1, (rate * bin_ms) // 1000)
    with media_formats.staged_audio(source, ffmpeg) as ready:
        cmd = [ffmpeg, "-v", "error", "-i", str(ready), "-map", "0:a:0", "-vn",
               "-ac", "1", "-ar", str(rate), "-f", "s16le", "pipe:1"]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    raw = proc.stdout
    if len(raw) < 2:
        out_path.write_bytes(b"")
        return 0
    pcm = array.array("h")
    pcm.frombytes(raw[:len(raw) - (len(raw) % 2)])
    n_bins = len(pcm) // samples_per_bin
    if n_bins <= 0:
        out_path.write_bytes(b"")
        return 0
    peaks = bytearray(n_bins)
    global_max = 1
    raw_peaks: list[int] = [0] * n_bins
    for i in range(n_bins):
        chunk = pcm[i * samples_per_bin:(i + 1) * samples_per_bin]
        mx = max(abs(min(chunk)), abs(max(chunk)))
        raw_peaks[i] = mx
        if mx > global_max:
            global_max = mx
    scale = 255.0 / float(global_max)
    for i, val in enumerate(raw_peaks):
        peaks[i] = min(255, int(val * scale))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    tmp.write_bytes(bytes(peaks))
    tmp.replace(out_path)
    return n_bins


def frames(source: Path, folder: Path, duration: int, start_ms: int = 0) -> int:
    """Decode just ahead of playback and keep a two-second window of RGBA frames."""
    if not source.is_file():
        raise core.BuildError(f"Missing video file: {source}")
    start_ms = max(0, min(start_ms, max(0, duration - 80)))
    remaining = max(0, duration - start_ms)
    if remaining <= 0:
        return 0
    filters = ("fps=25/2,scale=384:216:force_original_aspect_ratio=decrease,"
               "pad=384:216:(ow-iw)/2:(oh-ih)/2")
    is_bink = source.suffix.lower() in (".bk2", ".bik")
    cmd = [core.require_ffmpeg(), "-v", "error"]
    if is_bink:
        cmd.extend(["-xerror", "-f", "bink", "-i", str(source)])
        if start_ms > 0:
            cmd.extend(["-ss", f"{start_ms / 1000:.3f}"])
    else:
        if start_ms > 0:
            cmd.extend(["-ss", f"{start_ms / 1000:.3f}"])
        cmd.extend(["-i", str(source)])
    cmd.extend(["-map", "0:V:0", "-an", "-vf", filters, "-t", f"{remaining / 1000:.3f}",
                "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1"])
    proc = _playback.enter_context(subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE))
    cancel = threading.Event()
    start = time.monotonic()

    def feed():
        size = 384 * 216 * 4
        try:
            index = 1
            while not cancel.wait(start + (index - 1) * .08 - 1 - time.monotonic()):
                frame = proc.stdout.read(size)
                if len(frame) != size:
                    break
                (folder / f"f{index}.rgba").write_bytes(frame)
                if index > 25:
                    (folder / f"f{index - 25}.rgba").unlink(missing_ok=True)
                index += 1
            if (proc.wait() or index == 1) and not cancel.is_set():
                (folder / "error").write_text("decode")
        except OSError:
            proc.kill()

    worker = threading.Thread(target=feed, daemon=True)
    worker.start()
    _playback.callback(worker.join)
    _playback.callback(proc.kill)
    _playback.callback(cancel.set)
    return (remaining + 79) // 80


@atexit.register
def stop():
    _playback.close()


def _write_wav_from_pcm(pcm_path: Path, wav_path: Path, start_ms: int) -> None:
    bps = core.AUDIO_RATE * core.AUDIO_CHANNELS * 2
    byte_off = max(0, int((start_ms / 1000.0) * bps))
    byte_off -= byte_off % (core.AUDIO_CHANNELS * 2)
    total = pcm_path.stat().st_size
    if byte_off >= total:
        byte_off = max(0, total - (core.AUDIO_CHANNELS * 2))
    data_size = max(0, total - byte_off)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16, 1, core.AUDIO_CHANNELS, core.AUDIO_RATE,
        bps, core.AUDIO_CHANNELS * 2, 16,
        b"data", data_size,
    )
    with pcm_path.open("rb") as src, wav_path.open("wb") as dst:
        dst.write(header)
        src.seek(byte_off)
        shutil.copyfileobj(src, dst, 1024 * 1024)


def play(path: Path, start_ms: int = 0, session: Path | None = None):
    """Start playback from start_ms for any supported local audio or packaged Ogg."""
    global _playback
    stop()
    if not path.is_file():
        raise core.BuildError(f"Missing preview file: {path}")
    start_ms = max(0, int(start_ms))
    ffmpeg = core.require_ffmpeg()
    with ExitStack() as clip:
        is_ogg = path.suffix.lower() == ".ogg"
        if is_ogg:
            ready = path
        else:
            ready = clip.enter_context(media_formats.staged_audio(path, ffmpeg))

        if winsound:
            st = ready.stat()
            cache_key = (str(ready.resolve()), st.st_mtime_ns, st.st_size)
            pcm_file = _win_pcm_cache.get("path")
            if session is not None and _win_pcm_cache.get("key") == cache_key and pcm_file and Path(pcm_file).is_file():
                cached_pcm = Path(pcm_file)
            elif session is not None:
                cached_pcm = session / "preview_cache.pcm"
                cmd = [ffmpeg, "-v", "error"]
                if is_ogg:
                    cmd.extend(["-f", "ogg"])
                cmd.extend(["-i", str(ready), "-map", "0:a:0", "-vn",
                            "-ac", str(core.AUDIO_CHANNELS), "-ar", str(core.AUDIO_RATE),
                            "-f", "s16le", str(cached_pcm)])
                core.run(cmd)
                _win_pcm_cache["key"] = cache_key
                _win_pcm_cache["path"] = cached_pcm
            else:
                cached_pcm = None

            wav = Path(clip.enter_context(tempfile.TemporaryDirectory())) / "preview.wav"
            if cached_pcm is not None:
                _write_wav_from_pcm(cached_pcm, wav, start_ms)
            else:
                cmd = [ffmpeg, "-v", "error"]
                if start_ms > 0:
                    cmd.extend(["-ss", f"{start_ms / 1000:.3f}"])
                if is_ogg:
                    cmd.extend(["-f", "ogg"])
                cmd.extend(["-i", str(ready), "-map", "0:a:0", "-vn",
                            "-ac", str(core.AUDIO_CHANNELS), "-ar", str(core.AUDIO_RATE),
                            "-c:a", "pcm_s16le", str(wav)])
                core.run(cmd)
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(str(wav), flags)
            clip.callback(winsound.PlaySound, None, 0)
        else:
            player = shutil.which("paplay") or shutil.which("pw-play") or shutil.which("aplay")
            if not player:
                raise core.BuildError("Preview playback needs paplay, pw-play or aplay.")
            args = (["-t", "raw", "-f", "dat"] if Path(player).name == "aplay" else
                    ["--raw", f"--rate={core.AUDIO_RATE}", f"--channels={core.AUDIO_CHANNELS}"])
            cmd = [ffmpeg, "-v", "error"]
            if start_ms > 0:
                cmd.extend(["-ss", f"{start_ms / 1000:.3f}"])
            if is_ogg:
                cmd.extend(["-f", "ogg"])
            cmd.extend(["-i", str(ready), "-map", "0:a:0", "-vn",
                        "-ac", str(core.AUDIO_CHANNELS), "-ar", str(core.AUDIO_RATE),
                        "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"])
            decoder = clip.enter_context(subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE))
            clip.callback(decoder.kill)
            proc = clip.enter_context(subprocess.Popen([player, *args], stdin=decoder.stdout))
            decoder.stdout.close()
            clip.callback(proc.kill)
            for child in (decoder, proc):
                threading.Thread(target=child.wait, daemon=True).start()
        _playback = clip.pop_all()

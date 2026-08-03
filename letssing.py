#!/usr/bin/env python3
"""Build Let's Sing 2025 DLC song packs from UltraStar songs.

    python letssing.py init  <pack_dir> [--name songs_custom]
    python letssing.py add   <song.txt> --pack <pack_dir> [options]
    python letssing.py check <pack_dir>

Standard library only. External programs used:
  * ffmpeg  -- audio, cover and video staging (must be on PATH)
  * a Bink 2 encoder -- final video step, see docs/FORMATS.md

The pack directory this produces is the payload of a Let's Sing 2025
additional-content PKG. See docs/PACKAGING.md for turning it into an
installable ac.pkg.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

# ---------------------------------------------------------------- constants

VIDEO_W, VIDEO_H, VIDEO_FPS = 1280, 720, 25
AUDIO_RATE, AUDIO_CHANNELS = 48000, 2
COVER_SIZE = 512
PREVIEW_SECONDS = 30

SUBDIRS = ("audio", "audio_preview", "beats", "covers", "videos", "vxla", "vxla_feat")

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


def render_lyrics(notes: list[dict], breaks: list[int]) -> list[str]:
    """Convert UltraStar syllable spacing to the Let's Sing convention.

    UltraStar marks a new word with a *leading* space on the syllable, and some
    writers use a trailing space instead. Let's Sing only ever uses a trailing
    space, and never puts one on the last syllable of a displayed line -- both
    verified against the retail French pack, 0 leading spaces in 355 syllables
    and 0 trailing spaces on 60 line endings.
    """
    ordered = sorted(breaks)

    def page_of(note: dict) -> int:
        page = 0
        for beat in ordered:
            if note["start"] >= beat:
                page += 1
        return page

    def starts_word(i: int) -> bool:
        if i == 0:
            return True
        return notes[i]["text"].startswith(" ") or notes[i - 1]["text"].endswith(" ")

    out = []
    for i, note in enumerate(notes):
        text = note["text"].strip()
        following = i + 1 < len(notes)
        if following and starts_word(i + 1) and page_of(notes[i + 1]) == page_of(note):
            text += " "
        out.append(text)
    return out


def build_segments(song: dict, clock, song_end: float
                   ) -> list[tuple[float, float, str]]:
    """Mark which stretches of the song belong to the second voice.

    Retail duet charts tile the song with intervals whose value is "feat" over
    the featured singer's parts and empty elsewhere. For a solo chart there is
    one empty interval spanning everything.
    """
    if not is_duet(song):
        return [(0.0, song_end, "")]

    spans: list[tuple[float, str]] = []
    for note in song["notes"]:
        value = "feat" if note["player"] != 1 else ""
        start = clock(note["start"])
        if not spans or spans[-1][1] != value:
            spans.append((start, value))

    out = []
    for index, (start, value) in enumerate(spans):
        end = spans[index + 1][0] if index + 1 < len(spans) else song_end
        if end > start:
            out.append((start if index else 0.0, end, value))
    return out


def is_duet(song: dict) -> bool:
    return len({note["player"] for note in song["notes"]}) > 1


def build_vxla(song: dict, clock, song_end: float, language: str,
               bonus_notes: bool, player: int | None = None) -> str:
    """Render the .vxla annotation file.

    Layer set and formatting mirror the retail French song pack:
    CRLF line endings, tab indentation, three decimals on every timestamp.
    """
    segments = build_segments(song, clock, song_end)
    notes = song["notes"]
    if player is not None:
        notes = [n for n in notes if n["player"] == player] or notes
    rendered = render_lyrics(notes, song["breaks"])
    lyrics: list[tuple[float, float, str]] = []
    notes_full: list[tuple[float, float, str]] = []

    for index, note in enumerate(notes):
        t1 = clock(note["start"])
        t2 = clock(note["start"] + note["length"])
        midi = note["pitch"] + MIDI_OFFSET

        if note["kind"] == "F":
            # Freestyle notes carry no scored lyric; retail files write '-'
            # into notes_full and omit the note from the lyrics layer.
            notes_full.append((t1, t2, f"#p{midi}#.-"))
            continue

        lyrics.append((t1, t2, rendered[index]))
        # '#h' highlights a lyric as a bonus note, worth extra points when hit.
        # UltraStar calls these golden notes: '*' sung, 'G' rapped.
        suffix = "#h" if (bonus_notes and note["kind"] in ("*", "G")) else ""
        notes_full.append((t1, t2, f"#p{midi}#.{rendered[index].strip()}{suffix}"))

    pages = build_pages(notes, song["breaks"], clock, song_end)

    parts = ['<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n',
             '<AnnotationFile version="3.0">\r\n']
    parts.append(interval_layer("segments", segments))
    parts.append(interval_layer("practice", [(0.0, song_end, "practice")]))
    parts.append(interval_layer("pages", pages))
    parts.append(interval_layer("lyrics", lyrics))
    parts.append(interval_layer("notes_full", notes_full))
    parts.append(interval_layer("language", [(0.0, song_end, language)]))
    parts.append("</AnnotationFile>\r\n")
    return "".join(parts)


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


def run(cmd: list[str]) -> None:
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode != 0:
        tail = result.stdout.decode("utf-8", "replace").strip().splitlines()[-15:]
        raise BuildError("command failed: " + " ".join(cmd) + "\n" + "\n".join(tail))


def require_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise BuildError("ffmpeg not found on PATH -- see docs/WINDOWS.md")
    return exe


def probe_duration(path: Path) -> float:
    """Audio length in seconds, via ffprobe if present, else ffmpeg."""
    probe = shutil.which("ffprobe")
    if probe:
        out = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            return float(out.stdout.decode().strip())
        except ValueError:
            pass
    out = subprocess.run([require_ffmpeg(), "-i", str(path)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)",
                      out.stdout.decode("utf-8", "replace"))
    if not match:
        raise BuildError(f"cannot read duration of {path}")
    h, m, s = match.groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


def encode_audio(ffmpeg: str, src: Path, dst: Path) -> None:
    run([ffmpeg, "-y", "-i", str(src), "-vn", "-c:a", "libvorbis",
         "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS), "-q:a", "5", str(dst)])


def encode_preview(ffmpeg: str, src: Path, dst: Path, start: float) -> None:
    run([ffmpeg, "-y", "-ss", f"{start:.3f}", "-t", str(PREVIEW_SECONDS),
         "-i", str(src), "-vn", "-c:a", "libvorbis", "-ar", str(AUDIO_RATE),
         "-ac", str(AUDIO_CHANNELS), "-q:a", "4", str(dst)])


def encode_cover(ffmpeg: str, src: Path, dst: Path) -> None:
    scale = (f"scale={COVER_SIZE}:{COVER_SIZE}:force_original_aspect_ratio=increase,"
             f"crop={COVER_SIZE}:{COVER_SIZE}")
    run([ffmpeg, "-y", "-i", str(src), "-vf", scale, "-pix_fmt", "rgb24", str(dst)])


def stage_video(ffmpeg: str, src: Path | None, dst: Path,
                duration: float, color: str) -> None:
    """Produce a Bink-ready 1280x720 25fps MJPEG AVI.

    With no source video we render a solid colour, which keeps a song at a
    few MB instead of ~50MB. Backgrounds are the entire size of a song pack.
    """
    common = ["-c:v", "mjpeg", "-q:v", "3", "-an", str(dst)]
    if src is None:
        run([ffmpeg, "-y", "-f", "lavfi",
             "-i", f"color=c={color}:s={VIDEO_W}x{VIDEO_H}:r={VIDEO_FPS}",
             "-t", f"{duration:.3f}"] + common)
        return
    scale = (f"scale={VIDEO_W}:{VIDEO_H}:force_original_aspect_ratio=decrease,"
             f"pad={VIDEO_W}:{VIDEO_H}:(ow-iw)/2:(oh-ih)/2,fps={VIDEO_FPS}")
    run([ffmpeg, "-y", "-i", str(src), "-vf", scale,
         "-t", f"{duration:.3f}"] + common)


def encode_bink(bink_exe: str, src: Path, dst: Path) -> None:
    run([bink_exe, str(src), str(dst), "/O0.0"])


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


def cmd_add(args) -> int:
    pack = Path(args.pack)
    txt = Path(args.song)
    if not (pack / "name.txt").exists():
        raise BuildError(f"{pack} is not an initialised pack -- run 'init' first")

    ffmpeg = require_ffmpeg()
    song = parse_ultrastar(txt)
    tags = song["tags"]
    clock = make_clock(tags)

    audio_src = (resolve_asset(tags, "MP3", txt, args.audio)
                 or resolve_asset(tags, "AUDIO", txt, None))
    if audio_src is None:
        raise BuildError("no audio file: set #MP3 in the .txt or pass --audio")
    cover_src = resolve_asset(tags, "COVER", txt, args.cover)
    video_src = resolve_asset(tags, "VIDEO", txt, args.video)

    title = clean_title(tags["TITLE"])
    song_id = args.id or song_id_from_title(title)
    duration = probe_duration(audio_src)
    if tags.get("END"):
        song_end = min(parse_number(tags["END"]) / 1000.0, duration)
    else:
        last_note = song["notes"][-1]
        song_end = min(clock(last_note["start"] + last_note["length"]) + 1.0, duration)
    songs = pack / "Songs"
    duet = is_duet(song)

    print(f"[{song_id}] {tags['ARTIST']} - {title}  ({duration:.1f}s)"
          + ("  duet" if duet else ""))

    print("  audio")
    encode_audio(ffmpeg, audio_src, songs / "audio" / f"{song_id}.ogg")

    preview_start = (args.preview_start if args.preview_start is not None
                     else min(clock(song["notes"][0]["start"]),
                              max(duration - PREVIEW_SECONDS, 0.0)))
    print(f"  preview (from {preview_start:.1f}s)")
    encode_preview(ffmpeg, audio_src,
                   songs / "audio_preview" / f"{song_id}_preview.ogg", preview_start)

    print("  cover")
    cover_dst = songs / "covers" / f"{song_id}.png"
    if cover_src:
        encode_cover(ffmpeg, cover_src, cover_dst)
    else:
        run([ffmpeg, "-y", "-f", "lavfi",
             "-i", f"color=c={args.video_color}:s={COVER_SIZE}x{COVER_SIZE}",
             "-frames:v", "1", "-pix_fmt", "rgb24", str(cover_dst)])
        print("    no #COVER, wrote a solid placeholder")

    print("  vxla" + ("  (P1 -> vxla, P2 -> vxla_feat)" if duet else ""))
    language = (tags.get("LANGUAGE") or args.language).lower()
    bonus = not args.no_bonus_notes

    def chart(player):
        return build_vxla(song, clock, song_end, language, bonus, player)

    (songs / "vxla" / f"{song_id}.vxla").write_bytes(chart(1 if duet else None)
                                                     .encode("utf-8"))
    (songs / "vxla_feat" / f"{song_id}_feat.vxla").write_bytes(
        chart(2 if duet else None).encode("utf-8"))

    print("  beats")
    beats = build_beats(song_id, parse_number(tags["BPM"]), duration)
    (songs / "beats" / f"{song_id}.json").write_text(
        json.dumps(beats, indent=1, ensure_ascii=False), encoding="utf-8")

    print("  video")
    stage_dir = pack / "_stage"
    stage_dir.mkdir(exist_ok=True)
    staged = stage_dir / f"{song_id}.avi"
    stage_video(ffmpeg, video_src, staged, duration, args.video_color)
    bk2 = songs / "videos" / f"{song_id}.bk2"
    bink_exe = args.bink_exe or shutil.which("binkc") or shutil.which("binkc.exe")
    if bink_exe:
        encode_bink(bink_exe, staged, bk2)
        staged.unlink()
    else:
        print(f"    no Bink encoder found; staged {staged}")
        print(f"    encode it to {bk2} with RAD Video Tools, see docs/WINDOWS.md")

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
    print(f"  catalog: {len(catalog['songs'])} song(s)")
    return 0


def cmd_check(args) -> int:
    pack = Path(args.pack_dir)
    catalog = load_catalog(pack)
    songs = pack / "Songs"
    expected = {
        "audio": "{id}.ogg",
        "audio_preview": "{id}_preview.ogg",
        "beats": "{id}.json",
        "covers": "{id}.png",
        "videos": "{id}.bk2",
        "vxla": "{id}.vxla",
        "vxla_feat": "{id}_feat.vxla",
    }
    problems = 0
    for entry in catalog["songs"]:
        missing = [f"{sub}/{tpl.format(id=entry['id'])}"
                   for sub, tpl in expected.items()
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


def main(argv=None) -> int:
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
    p.add_argument("--audio", help="override #MP3")
    p.add_argument("--cover", help="override #COVER")
    p.add_argument("--video", help="override #VIDEO")
    p.add_argument("--preview-start", type=float,
                   help="preview start in seconds (default: first sung note)")
    p.add_argument("--video-color", default="0x1A1A2E",
                   help="background colour when there is no video (default: 0x1A1A2E)")
    p.add_argument("--bink-exe", help="path to the Bink 2 encoder")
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
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("check", help="verify a pack is complete and consistent")
    p.add_argument("pack_dir")
    p.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

"""Play one local song preview at a time using the desktop audio system."""

import atexit
import os
import re
import shutil
import subprocess
import tempfile
import threading
import wave
import xml.etree.ElementTree as ET
from bisect import bisect_right
from contextlib import ExitStack
from pathlib import Path

import letssing as core

if os.name == "nt":
    import winsound
else:
    winsound = None


_playback = ExitStack()


def describe(pack: Path, song_id: str, preview_start=None) -> dict:
    """Return clip-relative note times in milliseconds. The optional start is in seconds."""
    pack = pack.resolve()
    songs = pack / "Songs"
    if not re.fullmatch(r"[\w-]+", song_id):
        raise ValueError("Invalid song ID.")
    chart = songs / "vxla_feat" / f"{song_id}_feat.vxla"
    if not chart.is_file():
        chart = songs / "vxla" / f"{song_id}.vxla"
    audio = songs / "audio" / f"{song_id}.ogg"
    if any(not path.resolve().is_relative_to(pack) for path in (chart, audio)):
        raise ValueError("The chart and audio must be inside this pack.")

    def layer(name):
        return document.findall(f"./IntervalLayer[@name='{name}']/Interval")

    def ms(item, key="t1"):
        return round(float(item.attrib[key]) * 1000)

    notes = []
    try:
        document = ET.parse(chart)
        for player, suffix in ((1, ""), (2, "2")):
            pages = sorted(ms(item) for item in layer("pages" + suffix))
            lyrics = {ms(item): item.get("value", "") for item in layer("lyrics" + suffix)}
            for item in layer(f"notes{suffix}_full"):
                match = re.fullmatch(r"#p(-?\d+)#\.(.*)", item.get("value", ""))
                if not match:
                    continue
                start = ms(item)
                syllable = match[2].removesuffix("#h")
                notes.append({"start": start, "end": ms(item, "t2"), "pitch": int(match[1]),
                              "text": lyrics.get(start, "" if syllable == "-" else syllable),
                              "player": player, "line": max(0, bisect_right(pages, start) - 1),
                              "bonus": match[2].endswith("#h")})
    except (ET.ParseError, KeyError, ValueError, OverflowError) as exc:
        raise core.BuildError(f"Invalid preview chart {chart.name}: {exc}") from exc

    length = core.PREVIEW_SECONDS * 1000
    duration = round(core.probe_duration(audio) * 1000) if audio.is_file() else None
    if preview_start is None:
        # Match cmd_add before interleaving the two singers.
        offset = notes[0]["start"] if notes else 0
        if duration is not None:
            offset = min(offset, max(0, duration - length))
    else:
        offset = round(float(preview_start) * 1000)
    if duration is not None:
        length = min(length, duration - offset)
    visible = []
    for note in notes:
        note["start"] = max(0, note["start"] - offset)
        note["end"] = min(length, note["end"] - offset)
        if note["start"] < note["end"]:
            visible.append(note)
    visible.sort(key=lambda note: note["start"])
    return {"offset": offset, "notes": visible}


def frames(source: Path, folder: Path, offset: int) -> int:
    """Write one RGBA image per 80 ms, starting at the audio preview offset."""
    if not source.is_file():
        raise core.BuildError(f"Missing video file: {source}")
    filters = ("fps=25/2,scale=384:216:force_original_aspect_ratio=decrease,"
               "pad=384:216:(ow-iw)/2:(oh-ih)/2")
    core.run([core.require_ffmpeg(), "-v", "error", "-xerror", "-ss", f"{offset / 1000:.3f}",
              "-i", str(source), "-map", "0:V:0", "-an", "-vf", filters,
              "-t", str(core.PREVIEW_SECONDS), "-pix_fmt", "rgba", "-c:v", "rawvideo",
              "-f", "image2", str(folder / "f%d.rgba")])
    images = list(folder.glob("f*.rgba"))
    if not images or any(image.stat().st_size != 384 * 216 * 4 for image in images):
        raise core.BuildError("FFmpeg produced no complete video preview at this start time.")
    return len(images)


@atexit.register
def stop():
    _playback.close()


def play(path: Path) -> float:
    """Start playback and return the decoded clip length in seconds."""
    global _playback
    stop()
    if not path.is_file():
        raise core.BuildError(f"Missing preview file: {path}")
    with ExitStack() as clip:
        wav = Path(clip.enter_context(tempfile.TemporaryDirectory())) / "preview.wav"
        core.run([core.require_ffmpeg(), "-v", "error", "-f", "ogg", "-i", str(path),
                  "-vn", "-t", str(core.PREVIEW_SECONDS), "-ac", str(core.AUDIO_CHANNELS),
                  "-ar", str(core.AUDIO_RATE), "-c:a", "pcm_s16le", str(wav)])
        with wave.open(str(wav), "rb") as audio:
            seconds = audio.getnframes() / audio.getframerate()
        if not seconds:
            raise core.BuildError("The song preview contains no audio.")

        if winsound:
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(str(wav), flags)
            clip.callback(winsound.PlaySound, None, 0)
        else:
            player = shutil.which("paplay") or shutil.which("pw-play") or shutil.which("aplay")
            if not player:
                raise core.BuildError("Preview playback needs paplay, pw-play or aplay.")
            proc = clip.enter_context(subprocess.Popen([player, str(wav)], stdin=subprocess.DEVNULL))
            clip.callback(proc.kill)
            threading.Thread(target=proc.wait, daemon=True).start()
        _playback = clip.pop_all()
        return seconds

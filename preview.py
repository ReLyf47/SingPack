"""Play one local song preview at a time using the desktop audio system."""

import atexit
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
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


def frames(source: Path, folder: Path, duration: int) -> int:
    """Decode just ahead of playback and keep a two-second window of RGBA frames."""
    if not source.is_file():
        raise core.BuildError(f"Missing video file: {source}")
    filters = ("fps=25/2,scale=384:216:force_original_aspect_ratio=decrease,"
               "pad=384:216:(ow-iw)/2:(oh-ih)/2")
    cmd = [core.require_ffmpeg(), "-v", "error", "-xerror", "-f", "bink", "-i", str(source),
           "-map", "0:V:0", "-an", "-vf", filters, "-t", f"{duration / 1000:.3f}",
           "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1"]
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
    return (duration + 79) // 80


@atexit.register
def stop():
    _playback.close()


def play(path: Path):
    """Start full-song playback, streaming PCM on Linux."""
    global _playback
    stop()
    if not path.is_file():
        raise core.BuildError(f"Missing preview file: {path}")
    cmd = [core.require_ffmpeg(), "-v", "error", "-f", "ogg", "-i", str(path),
           "-vn", "-ac", str(core.AUDIO_CHANNELS), "-ar", str(core.AUDIO_RATE), "-c:a", "pcm_s16le"]
    with ExitStack() as clip:
        if winsound:
            wav = Path(clip.enter_context(tempfile.TemporaryDirectory())) / "preview.wav"
            core.run([*cmd, str(wav)])
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(str(wav), flags)
            clip.callback(winsound.PlaySound, None, 0)
        else:
            player = shutil.which("paplay") or shutil.which("pw-play") or shutil.which("aplay")
            if not player:
                raise core.BuildError("Preview playback needs paplay, pw-play or aplay.")
            args = (["-t", "raw", "-f", "dat"] if Path(player).name == "aplay" else
                    ["--raw", f"--rate={core.AUDIO_RATE}", f"--channels={core.AUDIO_CHANNELS}"])
            decoder = clip.enter_context(subprocess.Popen([*cmd, "-f", "s16le", "pipe:1"],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE))
            clip.callback(decoder.kill)
            proc = clip.enter_context(subprocess.Popen([player, *args], stdin=decoder.stdout))
            decoder.stdout.close()
            clip.callback(proc.kill)
            for child in (decoder, proc):
                threading.Thread(target=child.wait, daemon=True).start()
        _playback = clip.pop_all()

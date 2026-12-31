#!/usr/bin/env python3
"""Native SingPack launcher and local conversion worker."""

import contextlib
import filecmp
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import letssing as core
import media_formats
import package_pack
import preview


ROOT = Path(__file__).resolve().parent
FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    TOOLS = Path(sys.executable).parent / "tools"
    if not TOOLS.is_dir():
        TOOLS = ROOT / "tools"
else:
    TOOLS = ROOT / "build" / "tools" / ("windows" if os.name == "nt" else "linux")
if TOOLS.is_dir():
    os.environ["PATH"] = str(TOOLS) + os.pathsep + os.environ.get("PATH", "")
BINK = core.native_bink()
MODELS = TOOLS / "models"
PKG = TOOLS / "pkgtool" / ("PkgTool.exe" if os.name == "nt" else "PkgTool.Core")
if not PKG.is_file():
    PKG = shutil.which("PkgTool.Core") or shutil.which("PkgTool")
COVER_THUMB_SIZE = 160
AUDIO_EXTS = media_formats.AUDIO_EXTENSIONS
VIDEO_EXTS = media_formats.VIDEO_EXTENSIONS
COVER_EXTS = media_formats.COVER_EXTENSIONS
MEDIA = {"chart": ".txt", "audio": " ".join(AUDIO_EXTS),
         "video": " ".join(VIDEO_EXTS),
         "cover": " ".join(COVER_EXTS)}


def _decode_cover_rgba(src: Path, dst: Path, rev_file: Path, rev: int) -> bool:
    """Decode any cover image into a cached 160x160 RGBA thumbnail atomically."""
    if not src.is_file():
        return False
    try:
        if rev_file.is_file() and dst.is_file() and rev_file.read_text(encoding="utf-8").strip() == str(rev):
            if dst.stat().st_size == COVER_THUMB_SIZE * COVER_THUMB_SIZE * 4:
                return True
    except OSError:
        pass
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    scale = (
        f"scale={COVER_THUMB_SIZE}:{COVER_THUMB_SIZE}:force_original_aspect_ratio=increase,"
        f"crop={COVER_THUMB_SIZE}:{COVER_THUMB_SIZE}"
    )
    cmd = [ffmpeg, "-v", "error", "-protocol_whitelist", "file", "-i", str(src),
           "-map", "0:v:0", "-vf", scale, "-frames:v", "1", "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1"]
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    expected = COVER_THUMB_SIZE * COVER_THUMB_SIZE * 4
    if proc.returncode != 0 or len(proc.stdout) != expected:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.write_bytes(proc.stdout)
    tmp.replace(dst)
    rev_file.write_text(str(rev), encoding="utf-8")
    return True


def stage_pack_covers(pack: Path, songs: list[dict], session: Path | None, *, limit_sync: int = 36, ids: list[str] | None = None) -> None:
    """Annotate each song with cover_rev and decode RGBA thumbnails into session/covers/."""
    targets = []
    wanted = set(ids) if ids is not None else None
    covers_dir = (session / "covers") if session else None
    for entry in songs:
        sid = entry["id"]
        cover_path = pack / "Songs" / "covers" / f"{sid}.png"
        if cover_path.is_file():
            try:
                rev = max(1, cover_path.stat().st_mtime_ns // 1_000_000)
            except OSError:
                rev = 1
            entry["cover_rev"] = rev
            if covers_dir is not None and (wanted is None or sid in wanted):
                targets.append((cover_path, covers_dir / f"{sid}.rgba", covers_dir / f"{sid}.rev", rev))
        else:
            entry["cover_rev"] = 0
    if not targets:
        return
    immediate = targets[:limit_sync] if wanted is None else targets
    rest = targets[limit_sync:] if wanted is None else []
    workers = min(6, max(1, os.cpu_count() or 2), len(immediate))
    if workers <= 1:
        for item in immediate:
            _decode_cover_rgba(*item)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(lambda it: _decode_cover_rgba(*it), immediate))
    if rest:
        def warm_rest():
            for item in rest:
                with contextlib.suppress(OSError):
                    _decode_cover_rgba(*item)
        threading.Thread(target=warm_rest, daemon=True).start()


def _require_decodable_audio(audio: Path) -> None:
    """Verify `audio` is a local file carrying decodable audio in any supported format."""
    if not audio.is_file():
        raise ValueError("Invalid source audio file.")
    try:
        if core.probe_duration(audio) <= 0:
            raise ValueError("Invalid source audio file.")
    except (core.BuildError, OSError, ValueError) as exc:
        raise ValueError(f"Unsupported or unreadable source audio file ({audio.name}).") from exc



def run(*args, progress=None):
    """Use the same parser, defaults and diagnostics as the command line."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            result = core.main([str(arg) for arg in args], progress=progress)
        except SystemExit as exc:
            raise ValueError(stderr.getvalue().strip().splitlines()[-1]) from exc
    output = stdout.getvalue().strip()
    if result and not (args[0] == "check" and output.endswith("problem(s)")):
        raise core.BuildError(stderr.getvalue().strip().removeprefix("error: ") or "Command failed.")
    return output


def probe_audio(data):
    import autochart
    audio = Path(data["audio"]).expanduser().resolve(strict=True)
    if not audio.is_file():
        raise ValueError("Choose a local audio file.")
    tags = autochart.audio_tags(audio)
    artist, title, _duration = autochart.track_info(audio, {}, tags)
    try:
        song_id = core.song_id_from_title(core.clean_title(title)) if title else ""
    except core.BuildError:
        song_id = ""
    return {"artist": artist, "title": title, "id": song_id}


def auto_chart(action, data, progress=None):
    if action == "compare":
        import autochart
        reference = Path(data["reference"]).expanduser().resolve(strict=True)
        if reference.suffix.lower() != ".txt" or not reference.is_file():
            raise ValueError("Choose a reference UltraStar chart.")
        with tempfile.TemporaryDirectory() as folder:
            draft = Path(folder) / "draft.txt"
            draft.write_text(data["text"], encoding="utf-8")
            return autochart.compare(autochart.events(core.parse_ultrastar(draft)),
                                     autochart.events(core.parse_ultrastar(reference)))
    audio = Path(data["audio"]).expanduser().resolve(strict=True)
    if not audio.is_file() or audio.is_relative_to(Path(data["pack"]).expanduser().resolve()):
        raise ValueError("Choose a local audio file outside your pack.")
    if action == "lyrics":
        import autochart
        return autochart.lookup(audio, data, progress=progress)
    if action == "autochart":
        try:
            import autochart
            import sherpa_onnx
        except ImportError as exc:
            raise ValueError("Auto chart needs the desktop build or the optional chart dependencies.") from exc
        if data.get("isolate", True) and not all((MODELS / f).is_file() for f in autochart.MODELS[:2]):
            raise ValueError("Missing chart models. Run scripts/models.py or use the desktop build.")
        result = autochart.generate(audio, MODELS, data, progress=progress)
        if data.get("source"):
            for key in ("cover", "video"):
                if data.get(key):
                    asset = Path(data[key]).resolve(strict=True)
                    if asset.parent != audio.parent or len(asset.name.splitlines()) != 1:
                        raise ValueError("Keep downloaded media beside the recording.")
                    result["chart"] = f"#{key.upper()}:{asset.name}\n" + result["chart"]
        return result
    _require_decodable_audio(audio)
    chart = _save_chart_file(audio, data["text"])
    try:
        info = inspect_chart(chart, {})
        if info["audio"] != str(audio):
            raise ValueError("Keep the original #MP3 filename in your draft.")
    except Exception:
        chart.unlink()
        raise
    return {"chart": str(chart), "song": info}


def _save_chart_file(audio: Path, text: str) -> Path:
    chart = audio.with_name(audio.stem + " [Auto].txt")
    for number in range(2, 1000):
        if not chart.exists():
            break
        chart = audio.with_name(f"{audio.stem} [Auto {number}].txt")
    with chart.open("x", encoding="utf-8") as handle:
        handle.write(text)
    return chart


def browse(folder, kind, *, fallback=False, show_all=False):
    target = folder.expanduser()
    if fallback:
        if target.is_file():
            target = target.parent
        while not target.is_dir():
            parent = target.parent
            if parent == target:
                target = Path.home()
                break
            target = parent
    folder = target.resolve(strict=True)
    if not folder.is_dir():
        if fallback:
            folder = folder.parent
        else:
            raise ValueError("Choose a folder path.")
    entries = []
    allowed = set(MEDIA.get(kind, "").split())
    for file in folder.iterdir():
        if file.name.startswith("."):
            continue
        directory = file.is_dir()
        if directory or (file.is_file() and ((show_all and kind != "folder") or file.suffix.lower() in allowed)):
            entries.append({"name": file.name, "path": str(file), "folder": directory})
    entries.sort(key=lambda e: (not e["folder"], e["name"].casefold()))
    return {"path": str(folder), "parent": str(folder.parent), "entries": entries}


def inspect_chart(chart, data, *, adding=False):
    if chart.suffix.lower() != ".txt" or not chart.is_file():
        raise ValueError("Choose an UltraStar .txt file.")
    song = core.parse_ultrastar(chart)
    tags = song["tags"]
    core.make_clock(tags)
    if tags.get("YEAR"):
        int(tags["YEAR"])
    title = core.clean_title(tags["TITLE"])
    try:
        song_id = core.song_id_from_title(title)
    except core.BuildError:
        song_id = ""  # A custom ID can still be supplied for non-Latin titles.
    info = {"title": title, "artist": tags["ARTIST"], "id": song_id, "warnings": [],
            "coop": core.is_duet(song) or chart.name.endswith("[MULTI].txt")}
    for name, key in (("audio", "MP3"), ("cover", "COVER"), ("video", "VIDEO")):
        # Empty optional fields opt out of the chart's media tags.
        if name in ("cover", "video") and data.get(name) == "":
            info[name] = ""
            continue
        override = str(Path(data[name]).expanduser()) if data.get(name) else None
        source = core.resolve_asset(tags, key, chart, override)
        if not source and name == "audio":
            source = core.resolve_asset(tags, "AUDIO", chart, None)
        if source:
            source = source.resolve()
            if not source.is_file() or (not override and not source.is_relative_to(chart.parent)):
                message = f"Select a local {name} file. The chart points outside its folder or to a directory."
                if adding:
                    raise ValueError(message)
                info["warnings"].append(message)
                source = None
        info[name] = str(source) if source else ""
    return info


def read_catalog(pack):
    if not (pack / "name.txt").is_file() or not (pack / "Songs").is_dir():
        raise ValueError("Choose a pack folder containing name.txt and Songs.")
    path = core.catalog_path(pack)
    if path.parent != pack or path.is_symlink():
        raise ValueError("The catalog must be inside the pack folder.")
    catalog = core.load_catalog(pack)
    songs = catalog["songs"]
    if not isinstance(songs, list) or any(not isinstance(s, dict) or
            not isinstance(s.get("id"), str) or not re.fullmatch(r"[\w-]+", s["id"]) for s in songs):
        raise ValueError("Invalid song list or unsafe ID in the catalog.")
    return catalog


def preview_start(value, audio):
    try:
        start = float(value)
    except ValueError:
        raise ValueError("Enter the preview start in seconds.") from None
    if not 0 <= start or round(start, 3) >= core.probe_duration(audio):
        raise ValueError("Choose a preview start within the audio duration.")
    return start


def add_song(pack, songs, data, progress=None, *, refresh_gp4=True):
    chart = Path(data["chart"]).expanduser().resolve()
    info = inspect_chart(chart, data, adding=True)
    if any(Path(source).is_relative_to(pack) for source in (chart, info["audio"], info["cover"], info["video"]) if source):
        raise ValueError("Move source files outside the pack. Its entire folder goes into Project.gp4.")
    song_id = data.get("id") or info["id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", song_id):
        raise ValueError("Use letters A–Z, numbers, underscores or hyphens for the song ID.")
    if any(s["id"].casefold() == song_id.casefold() for s in songs):
        raise ValueError(f"{song_id} is in use. Import the song with a different ID.")
    if not info["audio"]:
        raise ValueError("Select the audio file or set #MP3 in the chart.")
    if data.get("preview-start") not in ("", None):
        preview_start(data["preview-start"], Path(info["audio"]))
    args = ["add", chart, "--pack", pack, f"--id={song_id}"]
    if info["video"]:
        if not BINK:
            raise ValueError("Bink 2 is unavailable. Use the bundled FFmpeg or unset the video.")
        args.extend(["--video", info["video"], "--bink-exe", BINK])
    else:
        args.extend(["--no-video", "--video", ""])
    for key in ("genre", "gender", "theme", "difficulty", "transpose", "preview-start"):
        if data.get(key) not in ("", None):
            args.append(f"--{key}={data[key]}")
    args.extend(["--audio", info["audio"], "--cover", info["cover"]])
    if data.get("coop", info["coop"]):
        args.append("--coop")
    if data.get("no-bonus-notes"):
        args.append("--no-bonus-notes")
    if data.get("no_lyrics"):
        args.append("--no-lyrics")
    try:
        log = run(*args, progress=progress)
    except core.BuildError as exc:
        raise core.BuildError(f"{exc}\nCheck the pack for partial files before packaging.") from exc
    if not refresh_gp4:
        return {"log": log, "id": song_id, "video": info["video"]}
    try:
        if progress:
            progress(0.98, "Updating Project.gp4", song_id)
        project = run("gp4", pack)
    except (OSError, core.BuildError) as exc:
        raise core.BuildError(f"Song saved. Refresh Project.gp4 before packaging.\n{exc}") from exc
    if progress:
        progress(1.0, "Song added", song_id)
    return {"log": log + "\n" + project, "id": song_id, "video": info["video"]}


def commit_draft(pack, songs, data, progress=None):
    """Validate, save draft beside audio, encode media and add directly to the pack."""
    audio = Path(data["audio"]).expanduser().resolve(strict=True)
    if not audio.is_file() or audio.is_relative_to(pack):
        raise ValueError("Choose a local audio file outside your pack.")
    _require_decodable_audio(audio)
    # Pre-validate the draft text before saving a file beside the audio.
    with tempfile.TemporaryDirectory() as folder:
        probe_chart = Path(folder) / "draft.txt"
        probe_chart.write_text(data["text"], encoding="utf-8")
        info = inspect_chart(probe_chart, {"audio": str(audio),
                                           "cover": data.get("cover", ""),
                                           "video": data.get("video", "")}, adding=True)
        parsed = core.parse_ultrastar(probe_chart)
        mp3_tag = parsed["tags"].get("MP3", "")
        if not mp3_tag or (audio.parent / mp3_tag).resolve() != audio:
            raise ValueError("Keep the original #MP3 filename in your draft.")
    song_id = (data.get("id") or "").strip() or info["id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", song_id):
        raise ValueError("Use letters A–Z, numbers, underscores or hyphens for the song ID.")
    if any(s["id"].casefold() == song_id.casefold() for s in songs):
        raise ValueError(f"{song_id} is in use. Choose a different song ID.")
    for src_val in (info["audio"], info["cover"], info["video"]):
        if src_val and Path(src_val).is_relative_to(pack):
            raise ValueError("Move source files outside the pack. Its entire folder goes into Project.gp4.")
    if data.get("preview-start") not in ("", None):
        preview_start(data["preview-start"], audio)

    chart = _save_chart_file(audio, data["text"])
    song_data = dict(data, chart=str(chart), id=song_id,
                     audio=info["audio"], cover=info["cover"], video=info["video"])
    try:
        return add_song(pack, songs, song_data, progress=progress)
    except Exception:
        chart.unlink(missing_ok=True)
        raise


def batch_all(pack, songs, data, progress=None):
    """Import a library folder concurrently when audio-only, refreshing GP4 once."""
    charts = list(data.get("charts") or [])
    if not charts:
        raise ValueError("No charts selected to import.")
    videos = bool(data.get("videos", False))
    total = len(charts)
    workers = 1 if videos else min(4, max(1, os.cpu_count() or 2), total)
    lock = threading.Lock()
    done = [0]
    issues = []

    def import_one(chart_path):
        song = {"pack": str(pack), "chart": chart_path}
        if not videos:
            song["video"] = ""
        try:
            def sub_prog(v, st="", det=""):
                if not progress:
                    return
                with lock:
                    overall = min(0.95, (done[0] + v) / total)
                    progress(overall, f"Importing {min(total, done[0] + 1)} of {total}",
                             f"{Path(chart_path).name}" + (f" · {det}" if det else ""))
            add_song(pack, songs, song, progress=sub_prog, refresh_gp4=False)
        except Exception as exc:
            with lock:
                issues.append(f"{chart_path} · {exc}")
        finally:
            with lock:
                done[0] += 1
                if progress:
                    progress(min(0.95, done[0] / total), f"Importing {done[0]} of {total}",
                             Path(chart_path).name)

    if progress:
        progress(0.02, f"Importing 1 of {total}", f"{workers} worker(s)")
    if workers == 1:
        for ch in charts:
            import_one(ch)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(import_one, charts))
    if progress:
        progress(0.97, "Updating Project.gp4", f"{total - len(issues)} imported")
    run("gp4", pack)
    if progress:
        progress(1.0, "Import complete", f"{total - len(issues)} imported · {len(issues)} failed")
    return {"issues": issues, "batch": total}


def edit_song(pack, song, data, files, work, progress=None):
    for key in ("title", "artist"):
        value = data.get(key, song[key]).strip()
        if not value:
            raise ValueError(f"Enter a song {key}.")
        song[key] = value
    for key, choices in (("genre", core.GENRES), ("difficulty", core.DIFFICULTIES),
                         ("gender", core.GENDERS), ("theme", core.THEMES)):
        if key in data and data[key] != song.get(key, ""):
            if data[key] not in choices:
                raise ValueError(f"Choose a valid {key}.")
            song[key] = data[key]
    if "year" in data and str(data["year"]) != str(song.get("year") or ""):
        if not re.fullmatch(r"[0-9]{4}", str(data["year"])):
            raise ValueError("Enter a four-digit year.")
        song["year"] = int(data["year"])
    for field, key, flag in (("coop", "coopfriendly", "Coop"), ("timeless", "timeless", "Timeless")):
        if field in data and data[field] != bool(song.get(key)):
            song[key] = flag if data[field] else ""

    changes = {}
    audio = files["audio"]
    if data.get("start") not in ("", None):
        if progress:
            progress(0.10, "Updating preview clip", "")
        start = preview_start(data["start"], audio)
        clip = work / "preview.ogg"
        core.encode_preview(core.require_ffmpeg(), audio, clip, start)
        changes[files["audio_preview"]] = clip
    sources = {}
    for key in ("cover", "video"):
        if data.get(key):
            path = Path(data[key]).expanduser().resolve()
            if not path.is_file() or path.is_relative_to(pack):
                raise ValueError(f"Choose a local {key} file outside the pack.")
            sources[key] = path
    if "video" in sources:
        if not BINK:
            raise ValueError("Bink 2 is unavailable. Use the bundled FFmpeg or unset the video.")
        video = work / "Songs/videos/video.bk2"
        video.parent.mkdir(parents=True)
        core.write_video(
            BINK, BINK, sources["video"], video, core.probe_duration(audio),
            progress=(lambda v, st, det="": progress(0.15 + 0.72 * v, st, det)) if progress else None,
        )
        changes[files["videos"]] = video
    elif data.get("remove_video"):
        changes[files["videos"]] = None
    cover = work / "cover.png"
    auto = data.get("auto_cover") or not files["covers"].is_file()
    if "video" in sources and "cover" not in sources and not auto:
        core.placeholder_cover(BINK, cover)
        auto = filecmp.cmp(cover, files["covers"], shallow=False)
    if "cover" in sources:
        if progress:
            progress(0.90, "Updating cover image", "")
        core.encode_cover(core.require_ffmpeg(), sources["cover"], cover)
        changes[files["covers"]] = cover
    elif auto:
        if progress:
            progress(0.90, "Extracting cover image", "")
        source = sources.get("video", files["videos"])
        if data.get("remove_video") or not source.is_file():
            source = None
        found = core.auto_cover(core.require_ffmpeg(), audio, source, cover)
        if not found and data.get("auto_cover"):
            raise ValueError("Could not extract artwork. Choose a cover image instead.")
        changes[files["covers"]] = cover
    return changes


def _pack_song_audio(pack: Path, songs: list[dict], song_id: str) -> tuple[dict, Path]:
    matches = [s for s in songs if s["id"].casefold() == song_id.casefold()]
    if len(matches) != 1 or matches[0]["id"] != song_id:
        raise ValueError("Choose a song with a unique ID from this pack.")
    audio = (pack / "Songs" / "audio" / f"{song_id}.ogg").resolve()
    if not audio.is_file() or not audio.is_relative_to(pack):
        raise ValueError("The song's packaged audio file is missing.")
    return matches[0], audio


def _read_existing_language(vxla_path: Path) -> str:
    import xml.etree.ElementTree as ET
    try:
        doc = ET.parse(vxla_path)
        item = doc.find("./IntervalLayer[@name='language']/Interval")
        if item is not None and item.get("value"):
            return item.get("value").strip().lower()
    except (OSError, ET.ParseError):
        pass
    return "english"


def rescan_or_resync_song(pack: Path, songs: list[dict], action: str, data: dict, progress=None) -> dict:
    """Fetch synced lyrics, rescan vocals, and/or resync lyrics on an already-packaged song."""
    import autochart
    song, audio = _pack_song_audio(pack, songs, data["id"])
    artist = (data.get("artist") or "").strip() or song.get("artist", "")
    title = (data.get("title") or "").strip() or song.get("title", "")
    opts = dict(data, artist=artist, title=title, audio=str(audio))

    if action == "song-lyrics":
        return autochart.lookup(audio, opts, progress=progress)

    duration_ms = round(1000 * core.probe_duration(audio))
    if action == "resync-lyrics":
        if progress:
            progress(0.04, "Reading existing vocal chart", song["id"])
        existing_notes, _existing_lrc, bpm = autochart.extract_pack_chart(pack, song["id"], duration_ms)
        return autochart.resync_lyrics(audio, existing_notes, bpm, MODELS, opts, progress=progress)

    try:
        import sherpa_onnx  # noqa: F401
    except ImportError as exc:
        raise ValueError("Vocal rescanning needs the desktop build or the optional chart dependencies.") from exc
    if opts.get("isolate", True) and not all((MODELS / f).is_file() for f in autochart.MODELS[:2]):
        raise ValueError("Missing vocal separation models. Run scripts/models.py or use the desktop build.")

    if action == "rescan-vocals":
        user_lyrics = (opts.get("lyrics") or "").strip()
        if not user_lyrics and not opts.get("no_lyrics"):
            _notes, existing_lrc, _bpm = autochart.extract_pack_chart(pack, song["id"], duration_ms)
            if existing_lrc:
                opts["lyrics"] = existing_lrc
                opts["online"] = False
                res = autochart.generate(audio, MODELS, opts, progress=progress)
                res["provider"] = "Existing chart"
                res["sync"] = "word"
                res["status"] = "Vocals rescanned; existing lyrics kept."
                return res
        return autochart.generate(audio, MODELS, opts, progress=progress)

    # action == "rescan-both": full vocal separation + pitch tracking + fresh 17-provider synced lyrics
    opts["online"] = True
    return autochart.generate(audio, MODELS, opts, progress=progress)


def save_song_chart(pack: Path, catalog: dict, data: dict, progress=None) -> None:
    """Atomically replace a packaged song's VXLA charts and beats without re-encoding audio/video."""
    import types
    song_id = data["id"]
    song, audio = _pack_song_audio(pack, catalog["songs"], song_id)
    files = {sub: pack / "Songs" / sub / template.format(id=song_id)
             for sub, template in core.SONG_FILES.items()}
    catalog_file = core.catalog_path(pack)
    modified = catalog_file.stat().st_mtime_ns
    stage = pack / "_stage"
    if any(p.resolve() != p for p in (*files.values(), stage)):
        raise ValueError("Song files and staging must be inside this pack.")
    stage.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory(dir=stage) as folder:
        work = Path(folder)
        if progress:
            progress(0.20, "Validating edited chart", song_id)
        draft_txt = work / "draft.txt"
        draft_txt.write_text(data["text"], encoding="utf-8")
        parsed = core.parse_ultrastar(draft_txt)
        tags = parsed["tags"]
        clock = core.make_clock(tags)
        duration = core.probe_duration(audio)
        song_end = core.song_length(parsed, tags, clock, duration)
        no_lyrics = bool(data.get("no_lyrics", False)) or core.is_no_lyrics(tags)
        language = _read_existing_language(files["vxla"])
        chart_args = types.SimpleNamespace(
            language=language,
            no_bonus_notes=not data.get("bonus", True),
            transpose=int(data["transpose"]) if str(data.get("transpose", "")).strip() else None,
        )

        staged = work / "Songs"
        for sub in ("vxla", "vxla_feat", "beats"):
            (staged / sub).mkdir(parents=True)
        if progress:
            progress(0.55, "Writing VXLA charts & beats", song_id)
        core.write_charts(staged, song_id, parsed, clock, song_end, tags, chart_args, no_lyrics=no_lyrics)
        beats = core.build_beats(song_id, core.parse_number(tags["BPM"]), duration)
        beats_file = staged / "beats" / f"{song_id}.json"
        beats_file.write_text(json.dumps(beats, indent=1, ensure_ascii=False), encoding="utf-8")

        for key in ("title", "artist"):
            val = (data.get(key) or "").strip()
            if val:
                song[key] = val

        if core.catalog_path(pack) != catalog_file or catalog_file.stat().st_mtime_ns != modified:
            raise ValueError("The pack changed during conversion. Reopen it before saving.")
        project = pack / "Project.gp4"
        changes = {
            files["vxla"]: staged / "vxla" / f"{song_id}.vxla",
            files["vxla_feat"]: staged / "vxla_feat" / f"{song_id}_feat.vxla",
            files["beats"]: beats_file,
            catalog_file: None,
            project: shutil.copy2(project, work / project.name) if project.is_file() else None,
        }
        backup = Path(tempfile.mkdtemp(dir=stage))
        try:
            with contextlib.ExitStack() as undo:
                for i, (path, replacement) in enumerate(changes.items()):
                    if path.exists():
                        if not path.is_file():
                            raise ValueError(f"Expected a file at {path}.")
                        saved = path.replace(backup / f"{i}-{path.name}")
                        undo.callback(saved.replace, path)
                    else:
                        undo.callback(path.unlink, missing_ok=True)
                    if replacement:
                        path.parent.mkdir(exist_ok=True)
                        replacement.replace(path)
                if progress:
                    progress(0.85, "Updating Project.gp4", song_id)
                core.save_catalog(pack, catalog)
                run("gp4", pack)
                undo.pop_all()
        finally:
            shutil.rmtree(backup, ignore_errors=True)
    if progress:
        progress(1.0, "Chart updated", song_id)


def load_editor(pack: Path | None, songs: list[dict] | None, data: dict, *, session: Path | None = None) -> dict:
    """Load a packaged song, UltraStar .txt, draft text, or blank audio into the Chart Editor."""
    mode = str(data.get("mode") or "pack").strip()
    if mode == "pack":
        if pack is None or songs is None:
            raise ValueError("Open a pack before editing a song chart.")
        song, audio = _pack_song_audio(pack, songs, data["id"])
        duration = round(1000 * core.probe_duration(audio))
        if duration <= 0:
            raise core.BuildError("The song contains no audio.")
        parsed = preview.describe_editor_pack(pack, song["id"], duration)
        video = pack / "Songs" / "videos" / f"{song['id']}.bk2"
        has_video = video.is_file()
        wf_len = preview.waveform(audio, duration, session / "waveform.bin") if session else 0
        return {
            "editor_notes": parsed["notes"],
            "breaks": parsed["breaks"],
            "bpm": parsed["bpm"],
            "no_lyrics": parsed["no_lyrics"],
            "duration": duration,
            "has_video": has_video,
            "title": song.get("title", ""),
            "artist": song.get("artist", ""),
            "id": song["id"],
            "waveform_len": wf_len,
            "status": f"{len(parsed['notes'])} notes · {parsed['bpm']} BPM",
        }

    if mode == "import":
        chart = Path(data["chart"]).expanduser().resolve(strict=True)
        info = inspect_chart(chart, data)
        audio_str = data.get("audio") or info.get("audio") or ""
        if not audio_str:
            raise ValueError("Select the audio file or set #MP3 in the chart.")
        audio = Path(audio_str).expanduser().resolve(strict=True)
        _require_decodable_audio(audio)
        duration = round(1000 * core.probe_duration(audio))
        raw_text = core.read_text(chart)
        parsed = preview.describe_editor_ultrastar(raw_text, duration)
        wf_len = preview.waveform(audio, duration, session / "waveform.bin") if session else 0
        video_str = data.get("video") if data.get("video") is not None else info.get("video", "")
        has_video = bool(video_str and Path(video_str).expanduser().is_file())
        return {
            "editor_notes": parsed["notes"],
            "breaks": parsed["breaks"],
            "bpm": parsed["bpm"],
            "no_lyrics": bool(data.get("no_lyrics", parsed["no_lyrics"])),
            "duration": duration,
            "has_video": has_video,
            "title": parsed.get("title") or info.get("title", ""),
            "artist": parsed.get("artist") or info.get("artist", ""),
            "id": data.get("id") or info.get("id", ""),
            "audio": str(audio),
            "waveform_len": wf_len,
            "status": f"{len(parsed['notes'])} notes · {parsed['bpm']} BPM",
        }

    # mode == "draft" (new song blank chart OR existing autochart draft)
    audio_str = str(data.get("audio") or "").strip()
    if not audio_str:
        raise ValueError("Choose a local audio file first.")
    audio = Path(audio_str).expanduser().resolve(strict=True)
    if pack is not None and audio.is_relative_to(pack):
        raise ValueError("Choose a local audio file outside your pack.")
    _require_decodable_audio(audio)
    duration = round(1000 * core.probe_duration(audio))
    if duration <= 0:
        raise core.BuildError("The song contains no audio.")
    wf_len = preview.waveform(audio, duration, session / "waveform.bin") if session else 0
    video_str = str(data.get("video") or "").strip()
    has_video = bool(video_str and Path(video_str).expanduser().is_file())
    text = str(data.get("text") or "").strip()
    if text:
        parsed = preview.describe_editor_ultrastar(text, duration)
        notes = parsed["notes"]
        breaks = parsed["breaks"]
        bpm = parsed["bpm"]
        no_lyrics = bool(data.get("no_lyrics", parsed["no_lyrics"]))
        title = (data.get("title") or "").strip() or parsed.get("title", "")
        artist = (data.get("artist") or "").strip() or parsed.get("artist", "")
        status = f"{len(notes)} notes · {bpm} BPM"
    else:
        import autochart
        tags = autochart.audio_tags(audio)
        det_artist, det_title, _ = autochart.track_info(audio, data, tags)
        title = (data.get("title") or "").strip() or det_title or audio.stem
        artist = (data.get("artist") or "").strip() or det_artist or "Unknown artist"
        notes = []
        breaks = []
        bpm = 120
        no_lyrics = bool(data.get("no_lyrics", False))
        status = "Blank chart ready. Double-click or use Draw mode to place notes."
    return {
        "editor_notes": notes,
        "breaks": breaks,
        "bpm": bpm,
        "no_lyrics": no_lyrics,
        "duration": duration,
        "has_video": has_video,
        "title": title,
        "artist": artist,
        "id": (data.get("id") or "").strip(),
        "audio": str(audio),
        "waveform_len": wf_len,
        "status": status,
    }


def save_editor_chart(pack: Path, catalog: dict, data: dict, progress=None) -> None:
    """Atomically write exact-millisecond VXLA charts and musical BPM beats for a packaged song."""
    song_id = data["id"]
    song, audio = _pack_song_audio(pack, catalog["songs"], song_id)
    files = {sub: pack / "Songs" / sub / template.format(id=song_id)
             for sub, template in core.SONG_FILES.items()}
    catalog_file = core.catalog_path(pack)
    modified = catalog_file.stat().st_mtime_ns
    stage = pack / "_stage"
    if any(p.resolve() != p for p in (*files.values(), stage)):
        raise ValueError("Song files and staging must be inside this pack.")
    stage.mkdir(exist_ok=True)

    editor_notes = list(data.get("editor_notes") or [])
    breaks = [int(b) for b in (data.get("breaks") or [])]
    bpm = max(40, min(240, int(data.get("bpm") or 120)))
    no_lyrics = bool(data.get("no_lyrics", False))
    bonus = bool(data.get("bonus", True))
    duration = core.probe_duration(audio)
    language = _read_existing_language(files["vxla"])

    with tempfile.TemporaryDirectory(dir=stage) as folder:
        work = Path(folder)
        if progress:
            progress(0.30, "Building VXLA charts", song_id)
        solo_xml = preview.build_editor_vxla(
            editor_notes, breaks, duration,
            language=language, bonus_notes=bonus, feat=False, no_lyrics=no_lyrics,
        )
        feat_xml = preview.build_editor_vxla(
            editor_notes, breaks, duration,
            language=language, bonus_notes=bonus, feat=True, no_lyrics=no_lyrics,
        )
        solo_file = work / f"{song_id}.vxla"
        feat_file = work / f"{song_id}_feat.vxla"
        solo_file.write_bytes(solo_xml.encode("utf-8"))
        feat_file.write_bytes(feat_xml.encode("utf-8"))
        beats = core.build_beats(song_id, float(bpm), duration)
        beats_file = work / f"{song_id}.json"
        beats_file.write_text(json.dumps(beats, indent=1, ensure_ascii=False), encoding="utf-8")

        for key in ("title", "artist"):
            val = (data.get(key) or "").strip()
            if val:
                song[key] = val
        if any(int(n.get("player", 1)) == 2 for n in editor_notes):
            song["coopfriendly"] = "Coop"

        if core.catalog_path(pack) != catalog_file or catalog_file.stat().st_mtime_ns != modified:
            raise ValueError("The pack changed during conversion. Reopen it before saving.")
        project = pack / "Project.gp4"
        changes = {
            files["vxla"]: solo_file,
            files["vxla_feat"]: feat_file,
            files["beats"]: beats_file,
            catalog_file: None,
            project: shutil.copy2(project, work / project.name) if project.is_file() else None,
        }
        backup = Path(tempfile.mkdtemp(dir=stage))
        try:
            with contextlib.ExitStack() as undo:
                for i, (path, replacement) in enumerate(changes.items()):
                    if path.exists():
                        if not path.is_file():
                            raise ValueError(f"Expected a file at {path}.")
                        saved = path.replace(backup / f"{i}-{path.name}")
                        undo.callback(saved.replace, path)
                    else:
                        undo.callback(path.unlink, missing_ok=True)
                    if replacement:
                        path.parent.mkdir(exist_ok=True)
                        replacement.replace(path)
                if progress:
                    progress(0.85, "Updating Project.gp4", song_id)
                core.save_catalog(pack, catalog)
                run("gp4", pack)
                undo.pop_all()
        finally:
            shutil.rmtree(backup, ignore_errors=True)
    if progress:
        progress(1.0, "Chart saved", song_id)


def commit_editor_chart(pack: Path, songs: list[dict], data: dict, progress=None) -> dict:
    """Save editor chart as an UltraStar .txt beside audio, encode media, and write exact VXLA + beats."""
    audio_str = str(data.get("audio") or "").strip()
    if not audio_str:
        raise ValueError("Choose a local audio file outside your pack.")
    audio = Path(audio_str).expanduser().resolve(strict=True)
    if not audio.is_file() or audio.is_relative_to(pack):
        raise ValueError("Choose a local audio file outside your pack.")
    _require_decodable_audio(audio)
    duration = core.probe_duration(audio)
    duration_ms = round(1000 * duration)

    editor_notes = list(data.get("editor_notes") or [])
    breaks = [int(b) for b in (data.get("breaks") or [])]
    bpm = max(40, min(240, int(data.get("bpm") or 120)))
    no_lyrics = bool(data.get("no_lyrics", False))
    bonus = bool(data.get("bonus", True))
    title = (data.get("title") or "").strip() or audio.stem
    artist = (data.get("artist") or "").strip() or "Unknown artist"

    cover_str = str(data.get("cover") or "").strip()
    video_str = str(data.get("video") or "").strip()
    for src_val in (cover_str, video_str):
        if src_val:
            resolved = Path(src_val).expanduser().resolve()
            if not resolved.is_file() or resolved.is_relative_to(pack):
                raise ValueError("Move source files outside the pack. Its entire folder goes into Project.gp4.")

    try:
        derived_id = core.song_id_from_title(core.clean_title(title))
    except core.BuildError:
        derived_id = ""
    song_id = (data.get("id") or "").strip() or derived_id
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", song_id):
        raise ValueError("Use letters A–Z, numbers, underscores or hyphens for the song ID.")
    if any(s["id"].casefold() == song_id.casefold() for s in songs):
        raise ValueError(f"{song_id} is in use. Choose a different song ID.")
    if data.get("preview-start") not in ("", None):
        preview_start(data["preview-start"], audio)

    # Validate chart before creating files.
    txt_content = preview.editor_to_ultrastar(editor_notes, breaks, {
        "title": title, "artist": artist, "mp3": audio.name,
        "bpm": bpm, "no_lyrics": no_lyrics, "duration": duration_ms,
        "year": data.get("year", ""),
    })
    solo_xml = preview.build_editor_vxla(
        editor_notes, breaks, duration,
        language="english", bonus_notes=bonus, feat=False, no_lyrics=no_lyrics,
    )
    feat_xml = preview.build_editor_vxla(
        editor_notes, breaks, duration,
        language="english", bonus_notes=bonus, feat=True, no_lyrics=no_lyrics,
    )

    chart = _save_chart_file(audio, txt_content)
    is_duet = any(int(n.get("player", 1)) == 2 for n in editor_notes)
    song_data = dict(
        data,
        chart=str(chart),
        id=song_id,
        audio=str(audio),
        cover=str(Path(cover_str).expanduser().resolve()) if cover_str else "",
        video=str(Path(video_str).expanduser().resolve()) if video_str else "",
        transpose="0",
        coop=bool(data.get("coop", False)) or is_duet,
        **{"no-bonus-notes": not bonus, "no_lyrics": no_lyrics},
    )
    try:
        res = add_song(pack, songs, song_data, progress=progress, refresh_gp4=False)
        # Overwrite with exact millisecond VXLA and real musical BPM beats.
        (pack / "Songs" / "vxla" / f"{song_id}.vxla").write_bytes(solo_xml.encode("utf-8"))
        (pack / "Songs" / "vxla_feat" / f"{song_id}_feat.vxla").write_bytes(feat_xml.encode("utf-8"))
        beats = core.build_beats(song_id, float(bpm), duration)
        (pack / "Songs" / "beats" / f"{song_id}.json").write_text(
            json.dumps(beats, indent=1, ensure_ascii=False), encoding="utf-8",
        )
        if progress:
            progress(0.98, "Updating Project.gp4", song_id)
        run("gp4", pack)
        if progress:
            progress(1.0, "Song added", song_id)
        return res
    except Exception:
        chart.unlink(missing_ok=True)
        raise


def play_draft(data: dict, session: Path | None) -> dict:
    """Play a local audio file (and optional local video) from start_ms for draft/editor preview."""
    audio_str = str(data.get("audio") or "").strip()
    if not audio_str:
        raise ValueError("Choose a local audio file to preview.")
    audio = Path(audio_str).expanduser().resolve(strict=True)
    _require_decodable_audio(audio)
    duration = round(1000 * core.probe_duration(audio))
    if duration <= 0:
        raise core.BuildError("The song contains no audio.")
    start_ms = max(0, min(int(data.get("start_ms") or 0), max(0, duration - 50)))

    no_lyrics = bool(data.get("no_lyrics", False))
    if data.get("editor_notes") is not None:
        notes = preview.editor_to_preview_notes(
            data["editor_notes"], data.get("breaks") or [], duration, no_lyrics=no_lyrics,
        )
    elif (data.get("text") or "").strip():
        parsed = preview.describe_editor_ultrastar(data["text"], duration)
        notes = preview.editor_to_preview_notes(
            parsed["notes"], parsed["breaks"], duration,
            no_lyrics=no_lyrics or parsed["no_lyrics"],
        )
    else:
        notes = []

    result: dict = {"notes": notes, "duration": duration, "start_ms": start_ms, "frames": 0}
    preview.play(audio, start_ms=start_ms, session=session)
    video_str = str(data.get("video") or "").strip()
    if session and video_str:
        video = Path(video_str).expanduser().resolve()
        if video.is_file():
            try:
                frames_dir = session / "frames"
                frames_dir.mkdir(exist_ok=True)
                result["frames"] = preview.frames(video, frames_dir, duration, start_ms=start_ms)
            except (OSError, core.BuildError, subprocess.SubprocessError):
                result["status"] = "Video unavailable. Showing the chart over black."
    return result


def shift_song_timing(pack: Path, catalog: dict, data: dict, progress=None) -> dict:
    """Atomically shift a packaged song's VXLA lyric/note timing and refresh Project.gp4."""
    song_id = data["id"]
    try:
        offset_ms = int(data.get("offset_ms", 0))
    except (TypeError, ValueError):
        raise ValueError("Enter a valid timing offset in milliseconds.") from None
    if offset_ms == 0:
        raise ValueError("Choose a non-zero timing offset before saving.")
    _song, audio = _pack_song_audio(pack, catalog["songs"], song_id)
    duration = core.probe_duration(audio)
    duration_ms = round(1000 * duration)
    if duration_ms <= 0:
        raise core.BuildError("The song contains no audio.")
    if abs(offset_ms) >= duration_ms:
        raise ValueError("Timing offset exceeds the song duration.")

    vxla = pack / "Songs/vxla" / f"{song_id}.vxla"
    vxla_feat = pack / "Songs/vxla_feat" / f"{song_id}_feat.vxla"
    stage = pack / "_stage"
    if any(p.resolve() != p or not p.resolve().is_relative_to(pack) for p in (vxla, vxla_feat, stage)):
        raise ValueError("Chart files and staging must be inside this pack.")
    targets = [p for p in (vxla, vxla_feat) if p.is_file()]
    if not targets:
        raise ValueError("This song has no packaged chart files to adjust.")

    catalog_file = core.catalog_path(pack)
    modified = catalog_file.stat().st_mtime_ns
    stage.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory(dir=stage) as folder:
        work = Path(folder)
        if progress:
            progress(0.25, "Shifting chart timing", song_id)
        changes = {}
        offset_sec = offset_ms / 1000.0
        for target in targets:
            staged = work / target.name
            core.shift_vxla_file(target, staged, offset_sec, duration)
            changes[target] = staged

        if core.catalog_path(pack) != catalog_file or catalog_file.stat().st_mtime_ns != modified:
            raise ValueError("The pack changed during conversion. Reopen it before saving.")
        project = pack / "Project.gp4"
        changes[project] = shutil.copy2(project, work / project.name) if project.is_file() else None
        backup = Path(tempfile.mkdtemp(dir=stage))
        try:
            with contextlib.ExitStack() as undo:
                for i, (path, replacement) in enumerate(changes.items()):
                    if path.exists():
                        if not path.is_file():
                            raise ValueError(f"Expected a file at {path}.")
                        saved = path.replace(backup / f"{i}-{path.name}")
                        undo.callback(saved.replace, path)
                    else:
                        undo.callback(path.unlink, missing_ok=True)
                    if replacement:
                        path.parent.mkdir(exist_ok=True)
                        replacement.replace(path)
                if progress:
                    progress(0.80, "Updating Project.gp4", song_id)
                run("gp4", pack)
                undo.pop_all()
        finally:
            shutil.rmtree(backup, ignore_errors=True)

    if progress:
        progress(1.0, "Lyrics timing saved", song_id)
    result = preview.describe(pack, song_id, duration_ms)
    result["duration"] = duration_ms
    sign = "+" if offset_ms > 0 else "-"
    direction = "delayed" if offset_ms > 0 else "earlier"
    result["status"] = f"Lyrics timing saved ({sign}{abs(offset_ms) / 1000:.2f}s {direction}). Project.gp4 updated."
    return result


def reencode_song_video(pack: Path, catalog: dict, data: dict, progress=None) -> dict:
    """Re-encode a packaged song's Bink 2 video cleanly in safe single-pass mode."""
    song_id = data["id"]
    _song, audio = _pack_song_audio(pack, catalog["songs"], song_id)
    if not BINK:
        raise ValueError("Bink 2 is unavailable. Use the bundled FFmpeg.")

    video_dst = pack / "Songs/videos" / f"{song_id}.bk2"
    stage = pack / "_stage"
    if any(p.resolve() != p or not p.resolve().is_relative_to(pack) for p in (video_dst, stage)):
        raise ValueError("Video file and staging must be inside this pack.")

    raw_video = str(data.get("video") or "").strip()
    if raw_video:
        source = Path(raw_video).expanduser().resolve()
        if not source.is_file() or source.is_relative_to(pack):
            raise ValueError("Choose a local video file outside the pack.")
        salvage = False
        mode_label = "from video file"
    else:
        if not video_dst.is_file():
            raise ValueError("This song has no packaged video yet. Choose Re-encode video… to pick a file.")
        source = video_dst
        salvage = True
        mode_label = "in place"

    catalog_file = core.catalog_path(pack)
    modified = catalog_file.stat().st_mtime_ns
    duration = core.probe_duration(audio)
    stage.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory(dir=stage) as folder:
        work = Path(folder)
        staged_video = work / "Songs/videos/video.bk2"
        staged_video.parent.mkdir(parents=True)
        core.write_video(
            BINK, BINK, source, staged_video, duration,
            progress=(lambda v, st, det="": progress(0.92 * v, st, det)) if progress else None,
            safe=True, salvage=salvage,
        )
        if core.catalog_path(pack) != catalog_file or catalog_file.stat().st_mtime_ns != modified:
            raise ValueError("The pack changed during conversion. Reopen it before saving.")
        project = pack / "Project.gp4"
        changes = {
            video_dst: staged_video,
            project: shutil.copy2(project, work / project.name) if project.is_file() else None,
        }
        backup = Path(tempfile.mkdtemp(dir=stage))
        try:
            with contextlib.ExitStack() as undo:
                for i, (path, replacement) in enumerate(changes.items()):
                    if path.exists():
                        if not path.is_file():
                            raise ValueError(f"Expected a file at {path}.")
                        saved = path.replace(backup / f"{i}-{path.name}")
                        undo.callback(saved.replace, path)
                    else:
                        undo.callback(path.unlink, missing_ok=True)
                    if replacement:
                        path.parent.mkdir(exist_ok=True)
                        replacement.replace(path)
                if progress:
                    progress(0.96, "Updating Project.gp4", song_id)
                run("gp4", pack)
                undo.pop_all()
        finally:
            shutil.rmtree(backup, ignore_errors=True)

    if progress:
        progress(1.0, "Video re-encoded", song_id)
    return {
        "path": str(pack),
        "name": pack.name,
        "songs": catalog["songs"],
        "status": f"Video re-encoded {mode_label} (safe single-pass). Project.gp4 updated.",
    }


def change_song(pack, catalog, data, *, delete, progress=None):
    song_id = data["id"]
    matches = [s for s in catalog["songs"] if s["id"].casefold() == song_id.casefold()]
    if len(matches) != 1 or matches[0]["id"] != song_id:
        raise ValueError("Choose a song with a unique ID from this pack.")
    song = matches[0]
    files = {sub: pack / "Songs" / sub / template.format(id=song_id)
             for sub, template in core.SONG_FILES.items()}
    catalog_file = core.catalog_path(pack)
    modified = catalog_file.stat().st_mtime_ns
    stage = pack / "_stage"
    if any(p.resolve() != p for p in (*files.values(), stage)):
        raise ValueError("Song files and staging must be inside this pack.")
    stage.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage) as folder:
        if delete:
            if progress:
                progress(0.3, "Deleting song", song_id)
            catalog["songs"].remove(song)
            changes = dict.fromkeys(files.values())
        else:
            changes = edit_song(pack, song, data, files, Path(folder), progress=progress)

        project = pack / "Project.gp4"
        if core.catalog_path(pack) != catalog_file or catalog_file.stat().st_mtime_ns != modified:
            raise ValueError("The pack changed during conversion. Reopen it before saving.")
        changes[catalog_file] = None
        changes[project] = shutil.copy2(project, Path(folder) / project.name) if project.is_file() else None
        # Keep originals until both the catalog and Project.gp4 are saved.
        backup = Path(tempfile.mkdtemp(dir=stage))
        try:
            with contextlib.ExitStack() as undo:
                for i, (path, replacement) in enumerate(changes.items()):
                    if path.exists():
                        if not path.is_file():
                            raise ValueError(f"Expected a file at {path}.")
                        saved = path.replace(backup / f"{i}-{path.name}")
                        undo.callback(saved.replace, path)
                    else:
                        undo.callback(path.unlink, missing_ok=True)
                    if replacement:
                        path.parent.mkdir(exist_ok=True)
                        replacement.replace(path)
                core.save_catalog(pack, catalog)
                run("gp4", pack)
                undo.pop_all()
        except BaseException:
            if any(backup.iterdir()):
                raise core.BuildError(f"Could not restore all files. Originals are in {backup}.")
            backup.rmdir()
            raise
        shutil.rmtree(backup)


def dispatch(action, data, *, session=None, progress=None):
    if action == "info":
        return {"cwd": str(Path.home() if FROZEN else Path.cwd()), "home": str(Path.home()), "sep": os.sep,
                "ffmpeg": shutil.which("ffmpeg"),
                "bink": str(BINK) if BINK else None,
                "pkg": str(PKG) if PKG else None,
                "autochart": MODELS.is_dir() and importlib.util.find_spec("sherpa_onnx") is not None,
                "downloader": importlib.util.find_spec("yt_dlp") is not None and bool(shutil.which("ffprobe")),
                "genre": core.GENRES, "gender": core.GENDERS,
                "difficulty": core.DIFFICULTIES, "theme": core.THEMES}
    if action in ("browse", "browse-open"):
        return browse(Path(data["path"]), data["kind"],
                      fallback=action == "browse-open", show_all=bool(data.get("show_all", False)))
    if action == "probe-audio":
        return probe_audio(data)
    if action == "play-draft":
        return play_draft(data, session)
    if action == "editor-to-text":
        text = preview.editor_to_ultrastar(
            list(data.get("editor_notes") or []),
            [int(b) for b in (data.get("breaks") or [])],
            {
                "title": data.get("title", ""),
                "artist": data.get("artist", ""),
                "mp3": Path(data["audio"]).name if data.get("audio") else "",
                "bpm": data.get("bpm", 120),
                "no_lyrics": bool(data.get("no_lyrics", False)),
                "duration": int(data.get("duration") or 0),
                "year": data.get("year", ""),
            },
        )
        return {"lines": text.splitlines()}
    if action == "text-to-editor":
        duration = int(data.get("duration") or 0)
        parsed = preview.describe_editor_ultrastar(data["text"], duration)
        return {
            "editor_notes": parsed["notes"],
            "breaks": parsed["breaks"],
            "bpm": parsed["bpm"],
            "no_lyrics": parsed["no_lyrics"],
            "status": f"{len(parsed['notes'])} notes · {parsed['bpm']} BPM",
        }
    if action == "search":
        if progress:
            progress(0.0, f"Searching {'YouTube' if data['provider'] == 'youtube' else 'Internet Archive'}…",
                     data.get("query", ""), indeterminate=True)
        import downloader
        return downloader.search(data["query"], data["provider"])
    if action in ("autochart", "lyrics", "save-chart", "compare"):
        return auto_chart(action, data, progress=progress)
    if action == "inspect":
        return inspect_chart(Path(data["chart"]).expanduser().resolve(), data)
    if action == "library":
        folder = Path(data["path"]).expanduser().resolve()
        charts, skipped = [], []
        for child in sorted(folder.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and not child.is_symlink():
                files = sorted(f for f in child.iterdir() if f.suffix.lower() == ".txt" and f.is_file())
                if files:
                    charts.append(str(next((f for f in files if f.name.endswith("[MULTI].txt")), files[0])))
                else:
                    skipped.append(child.name)
        return {"charts": charts, "skipped": skipped}

    pack = Path(data["pack"]).expanduser().resolve()
    if action == "create":
        if pack.exists() and (not pack.is_dir() or any(pack.iterdir())):
            raise ValueError("That location is already in use. Choose a new name or open the pack.")
        run("init", pack)
    catalog = read_catalog(pack)
    songs = catalog["songs"]
    if action == "download":
        import downloader
        if data["provider"] == "url":
            return downloader.download_url(data["source"], pack, progress=progress)
        if data["provider"] != "archive":
            raise ValueError("Choose an Internet Archive recording or Direct URL to download.")
        return downloader.download(data["source"], pack, progress=progress)
    if action in ("create", "pack"):
        return {"path": str(pack), "name": pack.name, "songs": songs}
    if action == "covers":
        stage_pack_covers(pack, songs, session, ids=data.get("ids") or None)
        return {"path": str(pack), "name": pack.name, "songs": songs}
    if action == "load-editor":
        return load_editor(pack, songs, data, session=session)
    if action == "check":
        lines = run("check", pack).splitlines()
        report = {"summary": lines.pop(), "issues": [], "warnings": []}
        for line in lines:
            optional = re.fullmatch(r"([\w-]+): missing videos/\1\.bk2", line)
            report["warnings" if optional else "issues"].append(line)
        return report
    if action in ("preview", "play", "cover"):
        song_id = data["id"]
        if song_id not in {s["id"] for s in songs}:
            raise ValueError("Choose a song from this pack.")
        path = pack / "Songs" / (f"covers/{song_id}.png" if action == "cover" else f"audio/{song_id}.ogg")
        if not path.resolve().is_relative_to(pack):
            raise ValueError("The media must be inside this pack.")
        if action == "play":
            start_ms = max(0, int(data.get("start_ms") or 0))
            return play_song(pack, song_id, path, session, start_ms=start_ms)
        return path.read_bytes()
    if action in ("song-lyrics", "rescan-both", "rescan-vocals", "resync-lyrics"):
        return rescan_or_resync_song(pack, songs, action, data, progress=progress)
    if action in ("gp4", "add", "commit-draft", "commit-editor-chart", "batch-all", "edit", "delete",
                  "save-song-chart", "save-editor-chart", "shift-lyrics", "reencode-video", "build"):
        if any(p.is_symlink() for p in pack.rglob("*")):
            raise ValueError("Remove symbolic links from the pack before writing to it.")
        if action == "add":
            return add_song(pack, songs, data, progress=progress)
        if action == "commit-draft":
            return commit_draft(pack, songs, data, progress=progress)
        if action == "commit-editor-chart":
            return commit_editor_chart(pack, songs, data, progress=progress)
        if action == "batch-all":
            return batch_all(pack, songs, data, progress=progress)
        if action == "save-song-chart":
            save_song_chart(pack, catalog, data, progress=progress)
            return {"path": str(pack), "name": pack.name, "songs": songs}
        if action == "save-editor-chart":
            save_editor_chart(pack, catalog, data, progress=progress)
            return {"path": str(pack), "name": pack.name, "songs": songs}
        if action == "shift-lyrics":
            return shift_song_timing(pack, catalog, data, progress=progress)
        if action == "reencode-video":
            return reencode_song_video(pack, catalog, data, progress=progress)
        if action in ("edit", "delete"):
            change_song(pack, catalog, data, delete=action == "delete", progress=progress)
            return {"path": str(pack), "name": pack.name, "songs": songs}
        if action == "build":
            if not songs or dispatch("check", data)["issues"]:
                raise ValueError("Add songs and resolve missing files before packaging.")
            return package_pack.build(PKG, pack, run, progress=progress)
        return {"log": run("gp4", pack)}
    raise ValueError("Unknown operation.")


def play_song(pack, song_id, path, session, *, start_ms: int = 0):
    duration = round(1000 * core.probe_duration(path))
    if duration <= 0:
        raise core.BuildError("The song contains no audio.")
    start_ms = max(0, min(int(start_ms), max(0, duration - 50)))
    video = pack / "Songs/videos" / f"{song_id}.bk2"
    if not video.resolve().is_relative_to(pack):
        raise ValueError("The video must be inside this pack.")
    try:
        result = preview.describe(pack, song_id, duration)
    except (OSError, ValueError, core.BuildError):
        result = {"notes": [], "status": "Chart unavailable. Playing audio only."}
    result["duration"] = duration
    result["start_ms"] = start_ms
    if start_ms or session is not None:
        preview.play(path, start_ms=start_ms, session=session)
    else:
        preview.play(path)
    if session and video.is_file() and "status" not in result:
        try:
            frames = session / "frames"
            frames.mkdir(exist_ok=True)
            result["frames"] = preview.frames(video, frames, duration, start_ms=start_ms)
        except (OSError, core.BuildError, subprocess.SubprocessError):
            result["status"] = "Video unavailable. Showing the chart over black."
    if result["notes"] and not any(n["text"].strip(" ♪") for n in result["notes"]):
        result["status"] = "Pitch bars only (no on-screen lyrics)."
    return result


def desktop(action, data, *, session=None, progress=None):
    """Translate the native forms to the same operations as the converter."""
    if session:
        preview.stop()
        if (session / "frames").exists():
            shutil.rmtree(session / "frames")
    if action in ("clear", "stop"):
        if not session:
            preview.stop()
        return {}
    if action in ("credit-song", "credit-curator"):
        import webbrowser
        kind = action.removeprefix("credit-")
        key = data["credit"][kind]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key):
            raise ValueError("Invalid Unison credit.")
        if not webbrowser.open(f"https://unison.betterlyrics.org/{kind}/{key}"):
            raise ValueError("Could not open the link in your browser.")
        return {}
    if action in ("play", "play-draft", "load-editor", "editor-to-text", "text-to-editor", "covers"):
        res = dispatch(action, data, session=session, progress=progress)
        if action == "covers":
            for song_entry in res["songs"]:
                video = Path(res["path"]) / "Songs/videos" / (song_entry["id"] + ".bk2")
                song_entry["video"] = video.is_file()
        return res
    if action in ("create", "pack"):
        if not data["location"].strip():
            raise ValueError("Choose a pack folder.")
        data["pack"] = data["location"]
        if action == "create":
            name = data["id"].strip()
            if not name or name.startswith(".") or name.endswith(".") or re.search(r'[<>:"/\\|?*]', name):
                raise ValueError("Enter a valid pack name.")
            data["pack"] = str(Path(data["location"]) / name)
    if action == "library":
        if not data["location"].strip():
            raise ValueError("Choose a library folder.")
        return dispatch("library", {"path": data["location"]})
    if action in ("browse", "browse-open"):
        return dispatch(action, {"path": data["path"] or Path.home(), "kind": data["kind"],
                                 "show_all": bool(data.get("show_all", False))})
    if action == "batch":
        song = {"pack": data["pack"], "chart": data["chart"]}
        if not data["videos"]:
            song["video"] = ""
    elif action in ("add", "commit-draft", "commit-editor-chart"):
        song = dict(data, **{"preview-start": data.get("start", ""),
                             "no-bonus-notes": not data.get("bonus", True),
                             "no_lyrics": bool(data.get("no_lyrics", False))})
    if action in ("add", "batch", "commit-draft", "commit-editor-chart"):
        dispatch(action, song, progress=progress)
        if action == "batch":
            return {}
    if action == "batch-all":
        outcome = dispatch("batch-all", data, progress=progress)
        pack = dispatch("pack", data)
        for song_entry in pack["songs"]:
            video = Path(pack["path"]) / "Songs/videos" / (song_entry["id"] + ".bk2")
            song_entry["video"] = video.is_file()
        stage_pack_covers(Path(pack["path"]), pack["songs"], session)
        pack["issues"] = outcome["issues"]
        pack["batch"] = outcome["batch"]
        return pack
    if action in ("pack", "create", "add", "commit-draft", "commit-editor-chart", "refresh", "edit", "delete",
                  "save-song-chart", "save-editor-chart", "reencode-video"):
        pack = dispatch("pack" if action in ("add", "commit-draft", "commit-editor-chart", "refresh") else action,
                        data, progress=progress)
        for song_entry in pack["songs"]:
            video = Path(pack["path"]) / "Songs/videos" / (song_entry["id"] + ".bk2")
            song_entry["video"] = video.is_file()
        stage_pack_covers(Path(pack["path"]), pack["songs"], session)
        return pack
    if action == "inspect":
        return dispatch("inspect", {"chart": data["chart"]})
    if action == "probe-audio":
        return dispatch("probe-audio", {"audio": data["audio"]})
    if action == "save-chart":
        result = dispatch(action, data)
        return dict(result["song"], chart=result["chart"])
    if action in ("autochart", "rescan-both", "rescan-vocals", "resync-lyrics"):
        result = dispatch(action, data, progress=progress)
        audio_path = (Path(data["audio"]).expanduser().resolve() if action == "autochart"
                      else Path(data["pack"]).expanduser().resolve() / "Songs/audio" / f"{data['id']}.ogg")
        duration_ms = round(1000 * core.probe_duration(audio_path)) if audio_path.is_file() else 0
        parsed_ed = preview.describe_editor_ultrastar(result["chart"], duration_ms)
        wf_len = preview.waveform(audio_path, duration_ms, session / "waveform.bin") if (session and audio_path.is_file()) else 0
        return {"lines": result["chart"].splitlines(),
                "editor_notes": parsed_ed["notes"],
                "breaks": parsed_ed["breaks"],
                "bpm": parsed_ed["bpm"],
                "duration": duration_ms,
                "no_lyrics": bool(result.get("no_lyrics", parsed_ed["no_lyrics"])),
                "waveform_len": wf_len,
                "credit": result.get("credit", {}),
                "provider": result.get("provider", ""),
                "sync": result.get("sync", ""),
                "status": f'{result["notes"]} notes · {result["bpm"]} BPM · {result["words"]} words · {result["status"]}'}
    if action == "compare":
        result = dispatch(action, data)
        return {"status": f'{result["f1"]}% note F1 · {result["matched"]} matched · {result["detected"]} detected · {result["reference"]} reference notes'}
    if action == "gp4":
        dispatch(action, data)
        return {"status": "Project.gp4 updated."}
    if action == "build":
        result = dispatch(action, data, progress=progress)
        return {"path": result["path"], "status": f'{result["checks"]} checks passed · {result["size"]/1e6:.1f} MB'}
    return dispatch(action, data, progress=progress)


def make_progress(root: Path, seq: int):
    lock = threading.Lock()
    state = {"last_at": 0.0, "last_stage": "", "value": 0.0}
    target = root / f"progress-{seq}.json"
    part = root / f"progress-{seq}.tmp"

    def emit(value: float, stage: str = "", detail: str = "", *, indeterminate: bool = False):
        now = time.monotonic()
        clamped = max(0.0, min(1.0, float(value)))
        with lock:
            if not indeterminate:
                clamped = max(state["value"], clamped)
            stage_changed = stage != state["last_stage"]
            if not stage_changed and clamped < 1.0 and now - state["last_at"] < 0.08:
                return
            state["last_at"] = now
            state["last_stage"] = stage
            if not indeterminate:
                state["value"] = clamped
        payload = {"value": clamped, "indeterminate": bool(indeterminate),
                   "stage": stage, "detail": detail}
        with contextlib.suppress(OSError):
            part.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            part.replace(target)

    return emit


def _load_last_dir(path: Path) -> str:
    try:
        saved = path.read_text(encoding="utf-8").strip()
        if saved and Path(saved).is_dir():
            return saved
    except OSError:
        pass
    return ""


def _save_last_dir(path: Path, folder: str) -> None:
    if not folder:
        return
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(folder, encoding="utf-8")
        tmp.replace(path)


def main():
    ui = TOOLS / ("singpack-ui.exe" if os.name == "nt" else "singpack-ui")
    if not ui.is_file():
        sys.exit("Build the Blood interface first. See docs/DESKTOP.md.")
    config_dir = Path(os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CONFIG_HOME")
                      or Path.home() / ".config") / "SingPack"
    settings = config_dir / "recent.json"
    last_dir_file = config_dir / "last_dir.txt"
    try:
        recent = json.loads(settings.read_text(encoding="utf-8"))
        if not isinstance(recent, list) or not all(isinstance(p, str) for p in recent):
            recent = []
    except (OSError, ValueError):
        recent = []
    info = dispatch("info", {})
    initial = {"home": info["home"], "last_dir": _load_last_dir(last_dir_file), "recent": recent[:6],
               **{k: bool(info[k]) for k in ("autochart", "pkg", "bink", "ffmpeg", "downloader")}}
    # One private working directory per window. The UI polls progress and reply during a job.
    with tempfile.TemporaryDirectory(prefix="singpack-") as folder, contextlib.ExitStack() as cleanup:
        cleanup.callback(preview.stop)
        root = Path(folder)
        (root / "start.json").write_text(json.dumps(initial), encoding="utf-8")
        with subprocess.Popen([ui], cwd=root, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL) as child:
            last = None
            last_prog = None
            for line in child.stdout:
                if not line.startswith(b"{"):
                    continue
                request = json.loads(line)
                seq = int(request["seq"])
                action = request["action"]
                if last:
                    last.unlink(missing_ok=True)
                if last_prog:
                    last_prog.unlink(missing_ok=True)
                prog_path = root / f"progress-{seq}.json"
                emit = make_progress(root, seq)
                try:
                    result = desktop(action, request["form"], session=root, progress=emit)
                    if action in ("browse", "browse-open") and result.get("path"):
                        _save_last_dir(last_dir_file, result["path"])
                    if action in ("create", "pack", "clear"):
                        if action == "clear":
                            recent = []
                        else:
                            recent = [result["path"]] + [p for p in recent if p != result["path"]][:5]
                        result["recent"] = recent
                        with contextlib.suppress(OSError):
                            settings.parent.mkdir(parents=True, exist_ok=True)
                            settings.write_text(json.dumps(recent), encoding="utf-8")
                except (core.BuildError, OSError, ValueError, TypeError, KeyError, RuntimeError,
                        subprocess.SubprocessError, ImportError) as exc:
                    result = {"error": str(exc)}
                part = root / "reply.tmp"
                part.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
                last = root / f"reply-{seq}.json"
                last_prog = prog_path
                part.replace(last)
            return child.wait()


if __name__ == "__main__":
    sys.exit(main())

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
from pathlib import Path

import letssing as core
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
MEDIA = {"chart": ".txt", "audio": ".mp3 .ogg .flac .wav .aac .m4a .opus .wma .mp4",
         "video": ".mp4 .m4v .mov .mkv .webm",
         "cover": ".jpg .jpeg .png .bmp .webp .avif"}



def run(*args):
    """Use the same parser, defaults and diagnostics as the command line."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            result = core.main([str(arg) for arg in args])
        except SystemExit as exc:
            raise ValueError(stderr.getvalue().strip().splitlines()[-1]) from exc
    output = stdout.getvalue().strip()
    if result and not (args[0] == "check" and output.endswith("problem(s)")):
        raise core.BuildError(stderr.getvalue().strip().removeprefix("error: ") or "Command failed.")
    return output


def auto_chart(action, data):
    audio = Path(data["audio"]).expanduser().resolve(strict=True)
    if not audio.is_file() or audio.is_relative_to(Path(data["pack"]).expanduser().resolve()):
        raise ValueError("Choose a local audio file outside your pack.")
    if action == "lyrics":
        import autochart
        return autochart.lookup(audio, data)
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
    if action == "autochart":
        try:
            import autochart
            import sherpa_onnx
        except ImportError as exc:
            raise ValueError("Auto chart needs the desktop build or the optional chart dependencies.") from exc
        if data.get("isolate", True) and not all((MODELS / f).is_file() for f in autochart.MODELS[:2]):
            raise ValueError("Missing chart models. Run scripts/models.py or use the desktop build.")
        return autochart.generate(audio, MODELS, data)
    if audio.suffix.lower() not in (".mp3", ".wav", ".flac", ".m4a", ".ogg"):
        raise ValueError("Invalid source audio file.")
    chart = audio.with_name(audio.stem + " [Auto].txt")
    for number in range(2, 1000):
        if not chart.exists():
            break
        chart = audio.with_name(f"{audio.stem} [Auto {number}].txt")
    with chart.open("x", encoding="utf-8") as handle:
        handle.write(data["text"])
    try:
        info = inspect_chart(chart, {})
        if info["audio"] != str(audio):
            raise ValueError("Keep the original #MP3 filename in your draft.")
    except Exception:
        chart.unlink()
        raise
    return {"chart": str(chart), "song": info}


def browse(folder, kind):
    folder = folder.expanduser().resolve(strict=True)
    entries = []
    for file in folder.iterdir():
        if file.name.startswith("."):
            continue
        directory = file.is_dir()
        if directory or (file.suffix.lower() in MEDIA.get(kind, "").split() and file.is_file()):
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


def add_song(pack, songs, data):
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
    try:
        log = run(*args)
    except core.BuildError as exc:
        raise core.BuildError(f"{exc}\nCheck the pack for partial files before packaging.") from exc
    try:
        project = run("gp4", pack)
    except (OSError, core.BuildError) as exc:
        raise core.BuildError(f"Song saved. Refresh Project.gp4 before packaging.\n{exc}") from exc
    return {"log": log + "\n" + project, "id": song_id, "video": info["video"]}


def edit_song(pack, song, data, files, work):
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
        core.write_video(BINK, BINK, sources["video"], video, core.probe_duration(audio))
        changes[files["videos"]] = video
    elif data.get("remove_video"):
        changes[files["videos"]] = None
    cover = work / "cover.png"
    auto = data.get("auto_cover") or not files["covers"].is_file()
    if "video" in sources and "cover" not in sources and not auto:
        # Replace only an exact match for the default placeholder on older imports.
        core.placeholder_cover(BINK, cover)
        auto = filecmp.cmp(cover, files["covers"], shallow=False)
    if "cover" in sources:
        core.encode_cover(core.require_ffmpeg(), sources["cover"], cover)
        changes[files["covers"]] = cover
    elif auto:
        source = sources.get("video", files["videos"])
        if data.get("remove_video") or not source.is_file():
            source = None
        found = core.auto_cover(core.require_ffmpeg(), audio, source, cover)
        if not found and data.get("auto_cover"):
            raise ValueError("Could not extract artwork. Choose a cover image instead.")
        changes[files["covers"]] = cover
    return changes


def change_song(pack, catalog, data, *, delete):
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
            catalog["songs"].remove(song)
            changes = dict.fromkeys(files.values())
        else:
            changes = edit_song(pack, song, data, files, Path(folder))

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


def dispatch(action, data, *, session=None):
    if action == "info":
        return {"cwd": str(Path.home() if FROZEN else Path.cwd()), "home": str(Path.home()), "sep": os.sep,
                "ffmpeg": shutil.which("ffmpeg"),
                "bink": str(BINK) if BINK else None,
                "pkg": str(PKG) if PKG else None,
                "autochart": MODELS.is_dir() and importlib.util.find_spec("sherpa_onnx") is not None,
                "genre": core.GENRES, "gender": core.GENDERS,
                "difficulty": core.DIFFICULTIES, "theme": core.THEMES}
    if action == "browse":
        return browse(Path(data["path"]), data["kind"])
    if action in ("autochart", "lyrics", "save-chart", "compare"):
        return auto_chart(action, data)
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
    if action in ("create", "pack"):
        return {"path": str(pack), "name": pack.name, "songs": songs}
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
            return play_song(pack, song_id, path, session)
        return path.read_bytes()
    if action in ("gp4", "add", "edit", "delete", "build"):
        if any(p.is_symlink() for p in pack.rglob("*")):
            raise ValueError("Remove symbolic links from the pack before writing to it.")
        if action == "add":
            return add_song(pack, songs, data)
        if action in ("edit", "delete"):
            change_song(pack, catalog, data, delete=action == "delete")
            return {"path": str(pack), "name": pack.name, "songs": songs}
        if action == "build":
            if not songs or dispatch("check", data)["issues"]:
                raise ValueError("Add songs and resolve missing files before packaging.")
            return package_pack.build(PKG, pack, run)
        return {"log": run("gp4", pack)}
    raise ValueError("Unknown operation.")


def play_song(pack, song_id, path, session):
    duration = round(1000 * core.probe_duration(path))
    if duration <= 0:
        raise core.BuildError("The song contains no audio.")
    video = pack / "Songs/videos" / f"{song_id}.bk2"
    if not video.resolve().is_relative_to(pack):
        raise ValueError("The video must be inside this pack.")
    try:
        result = preview.describe(pack, song_id, duration)
    except (OSError, ValueError, core.BuildError):
        result = {"notes": [], "status": "Chart unavailable. Playing audio only."}
    result["duration"] = duration
    preview.play(path)
    if session and video.is_file() and "status" not in result:
        try:
            frames = session / "frames"
            frames.mkdir()
            result["frames"] = preview.frames(video, frames, duration)
        except (OSError, core.BuildError, subprocess.SubprocessError):
            result["status"] = "Video unavailable. Showing the chart over black."
    if result["notes"] and not any(n["text"].strip(" ♪") for n in result["notes"]):
        result["status"] = "This chart has no lyrics. Import a chart with words to see them here."
    return result


def desktop(action, data, *, session=None):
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
    if action == "play":
        return dispatch(action, data, session=session)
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
    if action == "browse":
        return dispatch("browse", {"path": data["path"] or Path.home(), "kind": data["kind"]})
    if action == "batch":
        song = {"pack": data["pack"], "chart": data["chart"]}
        if not data["videos"]:
            song["video"] = ""
    elif action == "add":
        song = dict(data, **{"preview-start": data["start"], "no-bonus-notes": not data["bonus"]})
    if action in ("add", "batch"):
        dispatch("add", song)
        if action == "batch":
            return {}
    if action in ("pack", "create", "add", "refresh", "edit", "delete"):
        pack = dispatch("pack" if action in ("add", "refresh") else action, data)
        for song in pack["songs"]:
            video = Path(pack["path"]) / "Songs/videos" / (song["id"] + ".bk2")
            song["video"] = video.is_file()
        return pack
    if action == "inspect":
        return dispatch("inspect", {"chart": data["chart"]})
    if action == "save-chart":
        result = dispatch(action, data)
        return dict(result["song"], chart=result["chart"])
    if action == "autochart":
        result = dispatch(action, data)
        return {"lines": result["chart"].splitlines(), "credit": result.get("credit", {}),
                "status": f'{result["notes"]} notes · {result["bpm"]} BPM · {result["words"]} words · {result["status"]}'}
    if action == "compare":
        result = dispatch(action, data)
        return {"status": f'{result["f1"]}% note F1 · {result["matched"]} matched · {result["detected"]} detected · {result["reference"]} reference notes'}
    if action == "gp4":
        dispatch(action, data)
        return {"status": "Project.gp4 updated."}
    if action == "build":
        result = dispatch(action, data)
        return {"path": result["path"], "status": f'{result["checks"]} checks passed · {result["size"]/1e6:.1f} MB'}
    return dispatch(action, data)


def main():
    ui = TOOLS / ("singpack-ui.exe" if os.name == "nt" else "singpack-ui")
    if not ui.is_file():
        sys.exit("Build the Blood interface first. See docs/DESKTOP.md.")
    settings = Path(os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CONFIG_HOME")
                    or Path.home() / ".config") / "SingPack" / "recent.json"
    try:
        recent = json.loads(settings.read_text(encoding="utf-8"))
        if not isinstance(recent, list) or not all(isinstance(p, str) for p in recent):
            recent = []
    except (OSError, ValueError):
        recent = []
    info = dispatch("info", {})
    initial = {"home": info["home"], "recent": recent[:6],
               **{k: bool(info[k]) for k in ("autochart", "pkg", "bink", "ffmpeg")}}
    # One private working directory per window. The UI polls only during a job.
    with tempfile.TemporaryDirectory(prefix="singpack-") as folder, contextlib.ExitStack() as cleanup:
        cleanup.callback(preview.stop)
        root = Path(folder)
        (root / "start.json").write_text(json.dumps(initial), encoding="utf-8")
        with subprocess.Popen([ui], cwd=root, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL) as child:
            last = None
            for line in child.stdout:
                if not line.startswith(b"{"):
                    continue
                request = json.loads(line)
                seq = int(request["seq"])
                action = request["action"]
                if last:
                    last.unlink(missing_ok=True)
                try:
                    result = desktop(action, request["form"], session=root)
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
                part.replace(last)
            return child.wait()


if __name__ == "__main__":
    sys.exit(main())

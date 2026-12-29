#!/usr/bin/env python3
"""Native SingPack launcher and local conversion worker."""

import contextlib
import hashlib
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
if os.name != "nt" and (TOOLS / "wine/bin/wine").is_file():
    # Keep Wine's generated files out of the user's default prefix and the pack.
    prefix = (ROOT if FROZEN else TOOLS.parent.parent) / "video-prefix"
    os.environ.update(PATH=str(TOOLS / "wine/bin") + os.pathsep + os.environ["PATH"],
                      WINEPREFIX=str(prefix), WINEARCH="win64", WINEDEBUG="-all",
                      WINEDLLOVERRIDES="mscoree,mshtml,winemenubuilder.exe=")
BINK = TOOLS / "radvideo64.exe"
if not BINK.is_file():
    BINK = shutil.which("radvideo64.exe")
if os.name != "nt" and not (shutil.which("wine") and shutil.which("winepath")):
    BINK = None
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
        # Clearing the prefilled field explicitly opts out of a chart's video.
        if name == "video" and data.get(name) == "":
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


def read_pack(pack):
    if not (pack / "name.txt").is_file() or not (pack / "Songs").is_dir():
        raise ValueError("Choose a pack folder containing name.txt and Songs.")
    catalog = core.catalog_path(pack)
    if catalog.parent != pack or catalog.is_symlink():
        raise ValueError("The catalog must be inside the pack folder.")
    songs = core.load_catalog(pack)["songs"]
    if not isinstance(songs, list) or any(not isinstance(s, dict) or
            not re.fullmatch(r"[\w-]+", s.get("id", "")) for s in songs):
        raise ValueError("Invalid song list or unsafe ID in the catalog.")
    return {"path": str(pack), "name": pack.name, "songs": songs}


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
        if not 0 <= float(data["preview-start"]) < core.probe_duration(Path(info["audio"])):
            raise ValueError("Choose a preview start within the audio duration.")
    args = ["add", chart, "--pack", pack, f"--id={song_id}"]
    if info["video"]:
        if not BINK:
            raise ValueError("Bink 2 is unavailable. Use a video-enabled build or clear the video field.")
        args.extend(["--video", info["video"], "--bink-exe", BINK])
    else:
        args.append("--no-video")
    for key in ("genre", "gender", "theme", "difficulty", "transpose", "preview-start"):
        if data.get(key) not in ("", None):
            args.append(f"--{key}={data[key]}")
    for key in ("audio", "cover"):
        if info[key]:
            args.extend([f"--{key}", info[key]])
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


def dispatch(action, data, *, config=None, session=None):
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
    current = read_pack(pack)
    if action in ("create", "pack"):
        return current
    if action == "check":
        lines = run("check", pack).splitlines()
        report = {"summary": lines.pop(), "issues": [], "warnings": []}
        for line in lines:
            optional = re.fullmatch(r"([\w-]+): missing videos/\1\.bk2", line)
            report["warnings" if optional else "issues"].append(line)
        return report
    if action in ("preview", "play", "cover"):
        song_id = data["id"]
        if song_id not in {s["id"] for s in current["songs"]}:
            raise ValueError("Choose a song from this pack.")
        path = pack / "Songs" / (f"audio_preview/{song_id}_preview.ogg" if action != "cover"
                                 else f"covers/{song_id}.png")
        if not path.resolve().is_relative_to(pack):
            raise ValueError("The media must be inside this pack.")
        if action == "play":
            return play_song(pack, song_id, path, config, session)
        return path.read_bytes()
    if action in ("gp4", "add", "build"):
        if any(p.is_symlink() for p in pack.rglob("*")):
            raise ValueError("Remove symbolic links from the pack before writing to it.")
        if action == "add":
            return add_song(pack, current["songs"], data)
        if action == "build":
            if not current["songs"] or dispatch("check", data)["issues"]:
                raise ValueError("Add songs and resolve missing files before packaging.")
            return package_pack.build(PKG, pack, run)
        return {"log": run("gp4", pack)}
    raise ValueError("Unknown operation.")


def preview_config(config, pack, song_id):
    # Never put local source paths into the GP4 or the song catalog.
    key = hashlib.sha256(os.fsencode(pack / song_id)).hexdigest()
    return config / "previews" / (key + ".json")


def play_song(pack, song_id, path, config, session):
    prefs = {}
    if config:
        with contextlib.suppress(OSError, ValueError):
            item = json.loads(preview_config(config, pack, song_id).read_text(encoding="utf-8"))
            if isinstance(item, dict) and item.get("clip") == path.stat().st_mtime_ns:
                prefs = item
    try:
        result = preview.describe(pack, song_id, prefs.get("start"))
    except (OSError, ValueError, core.BuildError):
        result = {"offset": 0, "notes": [], "status": "Chart unavailable. Playing audio only."}
    if session and (pack / "Songs/videos" / (song_id + ".bk2")).is_file() and "status" not in result:
        source = Path(prefs.get("video") or "")
        try:
            if not source.is_file():
                raise FileNotFoundError
            frames = session / "frames"
            frames.mkdir()
            result["frames"] = preview.frames(source, frames, result["offset"])
            result["status"] = "Video from the original source · Audio and notes from the pack"
        except (OSError, core.BuildError, subprocess.SubprocessError):
            result["status"] = "Source video unavailable. Showing the chart over black."
    result["duration"] = round(1000 * preview.play(path))
    return result


def desktop(action, data, *, config=None, session=None):
    """Translate the native forms to the same operations as the converter."""
    if session:
        preview.stop()
        if (session / "frames").exists():
            shutil.rmtree(session / "frames")
    if action in ("clear", "stop"):
        if not session:
            preview.stop()
        return {}
    if action == "play":
        return dispatch(action, data, config=config, session=session)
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
        added = dispatch("add", song)
        if config:
            pack = Path(data["pack"]).expanduser().resolve()
            dest = preview_config(config, pack, added["id"])
            clip = pack / "Songs/audio_preview" / (added["id"] + "_preview.ogg")
            with contextlib.suppress(OSError):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(json.dumps({"video": added["video"], "start": song.get("preview-start") or None,
                                            "clip": clip.stat().st_mtime_ns}), encoding="utf-8")
        if action == "batch":
            return {}
    if action in ("pack", "create", "add", "refresh"):
        pack = dispatch(action if action in ("create", "pack") else "pack", data)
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
        return {"lines": result["chart"].splitlines(), "status": f'{result["notes"]} notes · {result["bpm"]} BPM · {result["words"]} words · {result["status"]}'}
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
    with tempfile.TemporaryDirectory(prefix="singpack-") as folder:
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
                    result = desktop(action, request["form"], config=settings.parent, session=root)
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

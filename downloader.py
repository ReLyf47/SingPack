"""Search for recordings and import public-domain Internet Archive media for Auto chart."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import ExitStack
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

from yt_dlp import YoutubeDL
from yt_dlp.extractor.youtube import YoutubeSearchIE
from yt_dlp.utils import YoutubeDLError, parse_duration

import letssing as core
import media_formats


os.environ["YTDLP_NO_PLUGINS"] = "1"
ARCHIVE = "https://archive.org"
HEADERS = {"User-Agent": "SingPack/1.1.0 (+https://github.com/ReLyf47/SingPack)"}
LICENSES = {f"{scheme}://creativecommons.org/publicdomain/{kind}/1.0/": label
            for scheme in ("http", "https") for kind, label in (("zero", "CC0"), ("mark", "Public domain"))}
ITEM = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
VIDEO = media_formats.ARCHIVE_VIDEO_PRIORITY
AUDIO = media_formats.ARCHIVE_AUDIO_PRIORITY
DIRECT_VIDEO = media_formats.VIDEO_EXTENSIONS
DIRECT_AUDIO = media_formats.AUDIO_EXTENSIONS
CONTENT_TYPE_EXT = media_formats.CONTENT_TYPE_EXT
BLOCKED_HOSTS = ("youtube.com", "youtu.be", "googlevideo.com")
MAX_BYTES = 512 * 1024 * 1024


def read_page(url, service):
    try:
        with urlopen(Request(url, headers=HEADERS), timeout=12) as response:
            raw = response.read(4_000_001)
    except (OSError, HTTPException) as exc:
        raise ValueError(f"Could not reach {service}. Try again later. {exc}") from exc
    if len(raw) > 4_000_000:
        raise ValueError(f"{service} returned too much data. Try another search.")
    return raw


def catalog(path):
    raw = read_page(ARCHIVE + path, "Internet Archive")
    try:
        record = json.loads(raw)
        if isinstance(record, dict) and "error" not in record:
            return record
    except (ValueError, RecursionError):
        pass
    raise ValueError("Internet Archive returned an unreadable listing. Try another search.")


def text(value):
    if isinstance(value, list):
        value = ", ".join(v for v in value if isinstance(v, str))
    if not isinstance(value, str):
        return ""
    return " ".join(re.sub(r"[\x00-\x1f\ud800-\udfff]", " ", value).split())[:200]


def youtube_search(query):
    # Parse the public results page only. No player requests or playlist continuations.
    params = urlencode({"search_query": query, "hl": "en"})
    page = read_page("https://www.youtube.com/results?" + params, "YouTube")
    try:
        with YoutubeDL({"quiet": True, "skip_download": True}, auto_init=False) as ydl:
            search = YoutubeSearchIE(ydl)
            data = search.extract_yt_initial_data("search", page.decode())
            section = data["contents"]["twoColumnSearchResultsRenderer"]["primaryContents"]["sectionListRenderer"]
            entries = list(search._extract_entries(section, []))
    except (YoutubeDLError, KeyError, ValueError, TypeError, AttributeError, IndexError, RecursionError) as exc:
        raise ValueError("Could not read YouTube results. Try again later.") from exc
    results = []
    for entry in entries:
        if not entry or entry.get("ie_key") != "Youtube" or entry.get("live_status") in ("is_live", "is_upcoming"):
            continue
        title = text(entry.get("title"))
        channel = text(entry.get("channel") or entry.get("uploader"))
        duration = entry.get("duration")
        if not title or not isinstance(duration, (int, float)) or not 0 < duration <= 1200:
            continue
        parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
        artist = parts[0] if len(parts) == 2 else channel.removesuffix(" - Topic")
        track = re.sub(r"\s*[\[(]official (?:music )?(?:video|audio)[\])]$", "", parts[-1], flags=re.I)
        mins, secs = divmod(round(duration), 60)
        video_id = entry.get("id")
        if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id):
            continue
        results.append({"source": f"https://www.youtube.com/watch?v={video_id}",
                        "title": title, "track": track or title, "artist": artist,
                        "details": f"Channel · {channel or 'Unknown'}  ·  {mins}:{secs:02}"})
    return {"results": results}


def search(query, provider):
    query = " ".join(query.split())
    if not query or len(query) > 150:
        raise ValueError("Enter a song title or artist up to 150 characters long.")
    if provider == "youtube":
        return youtube_search(query)
    if provider != "archive":
        raise ValueError("Choose a search provider.")
    words = re.sub(r'["\\]', " ", query).split()
    if not words:
        raise ValueError("Enter a song title or artist.")
    terms = " AND ".join(f'(title:"{w}" OR creator:"{w}")' for w in words)
    licenses = " OR ".join(f'licenseurl:"{url}"' for url in LICENSES)
    params = {"q": f"({licenses}) AND mediatype:(audio OR movies) AND {terms}", "rows": 15, "output": "json",
              "fl[]": "identifier,title,creator,mediatype,licenseurl"}
    response = catalog("/advancedsearch.php?" + urlencode(params)).get("response")
    if not isinstance(response, dict) or not isinstance(response.get("docs"), list):
        raise ValueError("Internet Archive search is unavailable. Try again later.")
    results = []
    for item in response["docs"]:
        if not isinstance(item, dict):
            continue
        source = item.get("identifier")
        if str(item.get("licenseurl")) not in LICENSES or not isinstance(source, str) or not ITEM.fullmatch(source):
            continue
        kind = {"audio": "Audio", "movies": "Video"}.get(str(item.get("mediatype")))
        if kind:
            artist = text(item.get("creator"))
            results.append({"source": source, "title": text(item.get("title")) or source,
                            "details": f"{artist or source}  ·  {kind}  ·  {LICENSES[item['licenseurl']]}"})
    return {"results": results}


def valid_name(name):
    return (isinstance(name, str) and 0 < len(name) <= 1024 and not re.search(r"[\\\x00-\x1f\ud800-\udfff]", name)
            and all(p not in ("", ".", "..") for p in name.split("/")))


def tracks(identifier):
    if not ITEM.fullmatch(identifier):
        raise ValueError("Choose a recording from the search results.")
    record = catalog("/metadata/" + identifier)
    meta, files = record.get("metadata"), record.get("files")
    if not isinstance(meta, dict) or meta.get("identifier") != identifier or not isinstance(files, list):
        raise ValueError("This recording is no longer available.")
    if (str(meta.get("licenseurl")) not in LICENSES or meta.get("mediatype") not in ("audio", "movies")
            or meta.get("access-restricted-item") or record.get("is_dark")):
        raise ValueError("Only public recordings marked CC0 or public domain can be downloaded.")

    groups, covers, lyrics = {}, [], {}
    for file in files:
        if not isinstance(file, dict) or file.get("private"):
            continue
        name = file.get("name")
        if not valid_name(name):
            continue
        size = str(file.get("size", ""))
        if not re.fullmatch(r"[0-9]{1,10}", size) or not 0 < int(size) <= MAX_BYTES:
            continue
        path = Path(name)
        ext = path.suffix.lower()
        if ext in AUDIO + VIDEO:
            length = parse_duration(str(file.get("length", "")))
            if length is not None and not 0 < length <= 1200:
                continue
            # Archive derivatives share an original, including differently named .ia.mp4 copies.
            original = file.get("original") or name
            if valid_name(original):
                groups.setdefault(original, []).append(file)
        elif ext == ".lrc" and int(size) <= 2_000_000:
            lyrics[str(path.with_suffix(""))] = file
        elif (ext in media_formats.COVER_EXT_SET and file.get("source") == "original"
              and name != "__ia_thumb.jpg" and int(size) <= 10_000_000):
            covers.append(file)
    if not groups:
        raise ValueError("No supported recording up to 20 minutes and 512 MB was found in this item.")
    return meta, groups, covers, lyrics


def fetch(ydl, identifier, file, target):
    url = f"{ARCHIVE}/download/{identifier}/" + quote(file["name"])
    size = int(file["size"])
    ydl.params["max_filesize"] = size
    try:
        ok, _ = ydl.dl(str(target), {"url": url, "protocol": "https", "http_headers": HEADERS, "filesize": size})
    except YoutubeDLError as exc:
        raise ValueError(f"Download failed. {exc}") from exc
    if not ok or not target.is_file() or target.stat().st_size != size:
        raise ValueError("Incomplete download. Check your connection and try again.")


def probe(media, formats=None):
    # Only open self-contained formats. An untrusted playlist could reference other files.
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = media_formats.find_ffprobe(ffmpeg) or "ffprobe"
    whitelist = formats or media_formats.safe_download_format_whitelist(ffprobe)
    result = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file",
                             "-format_whitelist", whitelist,
                             "-show_entries", "format=format_name,duration:format_tags:stream=codec_type,codec_name,duration:stream_tags:stream_disposition=attached_pic",
                             "-of", "json", str(media)], stdin=subprocess.DEVNULL, capture_output=True)
    if result.returncode:
        raise ValueError(f"Unsupported or damaged download ({media.name}).")
    return json.loads(result.stdout)


def recording(ydl, identifier, file, folder, progress=None):
    ext = Path(file["name"]).suffix.lower()
    media = folder / ("recording" + ext)
    fetch(ydl, identifier, file, media)
    if progress:
        progress(0.80, "Inspecting downloaded media", file["name"])
    ffmpeg = core.require_ffmpeg()
    try:
        info = probe(media)
    except ValueError:
        # Handle non-FFmpeg self-contained audio formats (trackers, MIDI, game audio, etc.).
        wav = folder / "recording.wav"
        if media_formats.transcode_fallback_audio(media, wav, ffmpeg, max_seconds=1200):
            dur = core.probe_duration(wav)
            if not 0 < dur <= 1200:
                raise ValueError("Choose a single recording up to 20 minutes long.")
            return wav, None
        raise
    streams = info.get("streams", [])
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise ValueError("No supported audio found in this recording.")
    duration = media_formats.extract_duration_from_probe(info, "audio") or 0.0
    if duration <= 0:
        duration = core.probe_duration(media)
    if not 0 < duration <= 1200:
        raise ValueError("Choose a single recording up to 20 minutes long.")
    has_video = any(
        s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        for s in streams
    )
    if not has_video and ext not in VIDEO:
        if not media_formats.can_ffmpeg_decode_stream(ffmpeg, media, "audio"):
            wav = folder / "recording.wav"
            if media_formats.transcode_fallback_audio(media, wav, ffmpeg, max_seconds=1200):
                return wav, None
        return media, None
    if progress:
        progress(0.85, "Extracting audio track", file["name"])
    audio = folder / "recording.wav"
    with media_formats.staged_audio(media, ffmpeg) as ready:
        core.run([ffmpeg, "-protocol_whitelist", "file", "-i", str(ready), "-map", "0:a:0",
                  "-t", "1200", "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(audio)])
    if not has_video or not media_formats.can_decode_video_any(media, ffmpeg):
        return audio, None
    return audio, media


def check_size(progress):
    limit = progress.get("info_dict", {}).get("filesize") or MAX_BYTES
    if (progress.get("downloaded_bytes") or 0) > limit:
        raise ValueError("Download exceeded the allowed file size.")


def _blocked_host(host: str) -> bool:
    low = host.lower().rstrip(".")
    return any(low == h or low.endswith("." + h) for h in BLOCKED_HOSTS)


def _archive_identifier(parsed) -> str | None:
    host = (parsed.hostname or "").lower().rstrip(".")
    if host not in ("archive.org", "www.archive.org"):
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0] in ("details", "download") and ITEM.fullmatch(parts[1]):
        return parts[1]
    return None


def _disposition_name(header: str) -> str:
    if not header:
        return ""
    match = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;]+)", header)
    if match:
        raw = unquote(match.group(1).strip().strip('"'))
    else:
        match = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\s]+)', header, re.I)
        if not match:
            return ""
        raw = (match.group(1) or match.group(2) or "").strip()
    name = Path(raw.replace("\\", "/")).name
    return text(name) if valid_name(name) else ""


def _safe_url_label(parsed) -> str:
    host = parsed.hostname or "server"
    port = f":{parsed.port}" if parsed.port else ""
    path = unquote(parsed.path or "")
    name = Path(path).name or host
    return text(f"{host}{port}/{name}" if name != host else f"{host}{port}")


def _ext_from_probe(info: dict, has_video: bool) -> str:
    return media_formats.ext_from_probe(info, has_video)


def _prepare_downloads_root(pack: Path) -> Path:
    root = pack.parent / "SingPack Downloads"
    if root.resolve() != root or root == pack or (root / "name.txt").exists():
        raise ValueError("SingPack Downloads beside your pack must be a separate source folder.")
    root.mkdir(exist_ok=True)
    return root


def _inspect_direct_url(ydl, url: str) -> tuple[str, str, int]:
    """Optional HEAD check via yt-dlp to detect HTML pages, size limits and filename."""
    try:
        from yt_dlp.networking import Request as YdlRequest
        resp = ydl.urlopen(YdlRequest(url, method="HEAD", headers=HEADERS))
    except Exception:
        return "", "", 0
    try:
        ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        disp = resp.headers.get("Content-Disposition") or ""
        clen_raw = (resp.headers.get("Content-Length") or "").strip()
    finally:
        if hasattr(resp, "close"):
            resp.close()
    if ctype in ("text/html", "application/xhtml+xml"):
        raise ValueError(
            "This URL returned a web page, not a direct audio or video file. "
            "Paste a direct media file URL (for example from your NAS) or a public-domain Internet Archive URL."
        )
    size = int(clen_raw) if clen_raw.isdigit() else 0
    if size > MAX_BYTES:
        raise ValueError("File exceeds the 512 MB download limit.")
    return _disposition_name(disp), CONTENT_TYPE_EXT.get(ctype, ""), size


def download_url(url, pack, progress=None):
    """Download a direct HTTP/HTTPS audio or video file (e.g. from a personal NAS) via yt-dlp."""
    raw = (url or "").strip()
    if not raw or len(raw) > 2048 or re.search(r"[\x00-\x1f\r\n\t]", raw):
        raise ValueError("Enter a valid http:// or https:// media URL.")
    raw = raw.replace(" ", "%20")
    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Enter an http:// or https:// URL pointing directly to an audio or video file.")
    archive_id = _archive_identifier(parsed)
    if archive_id:
        return download(archive_id, pack, progress=progress)
    if _blocked_host(parsed.hostname):
        raise ValueError(
            "YouTube downloads are not supported. "
            "Enter a direct audio/video file URL (for example from your NAS) or a public-domain Internet Archive URL."
        )

    root = _prepare_downloads_root(pack)
    url_name = text(Path(unquote(parsed.path)).name)
    label = _safe_url_label(parsed)
    if progress:
        progress(0.03, "Checking direct URL", label)

    def on_dl_progress(d):
        check_size(d)
        if not progress or d.get("status") != "downloading":
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        got = d.get("downloaded_bytes") or 0
        speed = d.get("speed") or 0
        if total > 0:
            frac = 0.08 + 0.70 * min(1.0, got / total)
            detail = f"{got / 1e6:.1f} / {total / 1e6:.1f} MB"
            if speed > 0:
                detail += f" · {speed / 1e6:.1f} MB/s"
            progress(frac, "Downloading from URL", detail)
        else:
            detail = f"{got / 1e6:.1f} MB"
            if speed > 0:
                detail += f" · {speed / 1e6:.1f} MB/s"
            progress(0.25, "Downloading from URL", detail, indeterminate=True)

    options = {"quiet": True, "noprogress": True, "socket_timeout": 20, "retries": 2,
               "max_filesize": MAX_BYTES, "progress_hooks": [on_dl_progress], "overwrites": False}
    with ExitStack() as cleanup, YoutubeDL(options, auto_init=False) as ydl:
        disp_name, ctype_ext, expected_size = _inspect_direct_url(ydl, raw)
        filename = disp_name or url_name or "recording"
        ext = Path(filename).suffix.lower()
        if ext not in DIRECT_AUDIO + DIRECT_VIDEO:
            ext = ctype_ext or ".bin"
        stem = re.sub(r"[^\w .-]", "_", Path(filename).stem)[:48].strip(" .") or "Song"
        folder = Path(tempfile.mkdtemp(prefix=stem + " - ", dir=root))
        cleanup.callback(shutil.rmtree, folder)
        media = folder / ("recording" + ext)
        info_dict = {"url": raw, "protocol": scheme, "http_headers": HEADERS}
        if expected_size > 0:
            info_dict["filesize"] = expected_size
        try:
            ok, _ = ydl.dl(str(media), info_dict)
        except YoutubeDLError as exc:
            raise ValueError(f"Download failed. {exc}") from exc
        if not ok or not media.is_file() or media.stat().st_size <= 0:
            raise ValueError("Download failed or returned an empty file. Check the URL and try again.")
        if media.stat().st_size > MAX_BYTES:
            raise ValueError("File exceeds the 512 MB download limit.")
        head = media.read_bytes()[:256].lstrip().lower()
        if head.startswith((b"<!doctype html", b"<html")):
            raise ValueError(
                "This URL returned a web page, not a direct audio or video file. "
                "Paste a direct media file URL (for example from your NAS) or a public-domain Internet Archive URL."
            )

        if progress:
            progress(0.80, "Inspecting downloaded media", filename)
        ffmpeg = core.require_ffmpeg()
        status = f"Saved in {folder}."
        video = None
        fallback_audio = None
        try:
            info = probe(media)
        except ValueError:
            wav = folder / "recording.wav"
            if media_formats.transcode_fallback_audio(media, wav, ffmpeg, max_seconds=1200):
                dur = core.probe_duration(wav)
                if not 0 < dur <= 1200:
                    raise ValueError("Choose a single recording up to 20 minutes long.")
                fallback_audio = wav
                info = None
            else:
                raise

        if fallback_audio is not None:
            audio = fallback_audio
        else:
            streams = info.get("streams", [])
            if not any(s.get("codec_type") == "audio" for s in streams):
                raise ValueError("No supported audio stream found at this URL.")
            duration = media_formats.extract_duration_from_probe(info, "audio") or 0.0
            if duration <= 0:
                duration = core.probe_duration(media)
            if not 0 < duration <= 1200:
                raise ValueError("Choose a single recording up to 20 minutes long.")
            has_video = any(
                s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
                for s in streams
            )
            if media.suffix.lower() not in DIRECT_AUDIO + DIRECT_VIDEO:
                new_ext = _ext_from_probe(info, has_video)
                if new_ext != ".bin":
                    renamed = media.with_suffix(new_ext)
                    media.replace(renamed)
                    media = renamed

            if has_video:
                if progress:
                    progress(0.86, "Extracting audio track", filename)
                audio = folder / "recording.wav"
                with media_formats.staged_audio(media, ffmpeg) as ready:
                    core.run([ffmpeg, "-protocol_whitelist", "file", "-i", str(ready), "-map", "0:a:0",
                              "-t", "1200", "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(audio)])
                if media_formats.can_decode_video_any(media, ffmpeg):
                    video = media
                else:
                    status += " Video codec unavailable. Using audio only."
            elif media.suffix.lower() in DIRECT_AUDIO and media_formats.can_ffmpeg_decode_stream(ffmpeg, media, "audio"):
                audio = media
            else:
                if progress:
                    progress(0.86, "Extracting audio track", filename)
                audio = folder / "recording.wav"
                with media_formats.staged_audio(media, ffmpeg) as ready:
                    core.run([ffmpeg, "-protocol_whitelist", "file", "-i", str(ready), "-map", "0:a:0",
                              "-t", "1200", "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(audio)])

        if progress:
            progress(0.93, "Reading track metadata & cover art", filename)
        import autochart
        tags = autochart.audio_tags(media)
        if not tags and audio != media:
            tags = autochart.audio_tags(audio)
        name_stem = Path(filename).stem if filename != "recording" else ""
        file_artist, _, file_title = name_stem.rpartition(" - ")
        artist = text(tags.get("artist") or file_artist)
        title = text(tags.get("title") or file_title or stem)

        cover = folder / "cover.png"
        core.auto_cover(core.require_ffmpeg(), media, video, cover)
        cleanup.pop_all()

    if progress:
        progress(1.0, "Download complete", folder.name)
    return {"title": title, "artist": artist, "audio": str(audio), "video": str(video or ""),
            "cover": str(cover), "status": status}


def download(source, pack, progress=None):
    identifier, _, selected = source.partition("/")
    if progress:
        progress(0.05, "Fetching item metadata", identifier)
    meta, groups, covers, lyrics = tracks(identifier)
    artist = text(meta.get("creator"))
    for original, files in groups.items():
        files.sort(key=lambda f: f["name"] != original)
    if not selected and len(groups) > 1:
        return {"status": "This item contains several recordings. Choose a track to download.",
                "results": [{"source": f"{identifier}/{original}",
                             "title": text(files[0].get("title")) or text(Path(original).stem),
                             "details": text(files[0].get("artist") or files[0].get("creator")) or artist or identifier}
                            for original, files in groups.items()]}
    original = selected or next(iter(groups))
    if original not in groups:
        raise ValueError("This track is no longer available. Search again.")
    formats = VIDEO + AUDIO
    files = groups[original]
    file = min(files, key=lambda f: (formats.index(Path(f["name"]).suffix.lower()),
                                     f.get("format") not in ("h.264 IA", "h.264")))
    title = text(files[0].get("title")) or (text(meta.get("title")) if len(groups) == 1 else "") or text(Path(original).stem)
    artist = text(files[0].get("artist") or files[0].get("creator")) or artist
    root = pack.parent / "SingPack Downloads"
    if root.resolve() != root or root == pack or (root / "name.txt").exists():
        raise ValueError("SingPack Downloads beside your pack must be a separate source folder.")
    root.mkdir(exist_ok=True)

    def on_dl_progress(d):
        check_size(d)
        if not progress or d.get("status") != "downloading":
            return
        total = d.get("total_bytes") or d.get("info_dict", {}).get("filesize") or 0
        got = d.get("downloaded_bytes") or 0
        speed = d.get("speed") or 0
        if total > 0:
            frac = 0.08 + 0.70 * min(1.0, got / total)
            detail = f"{got / 1e6:.1f} / {total / 1e6:.1f} MB"
            if speed > 0:
                detail += f" · {speed / 1e6:.1f} MB/s"
            progress(frac, "Downloading recording", detail)

    options = {"quiet": True, "noprogress": True, "socket_timeout": 20, "retries": 1,
               "progress_hooks": [on_dl_progress], "overwrites": False}
    with ExitStack() as cleanup, YoutubeDL(options, auto_init=False) as ydl:
        prefix = re.sub(r"[^\w .-]", "_", title)[:48].strip(" .") or "Song"
        folder = Path(tempfile.mkdtemp(prefix=prefix + " - ", dir=root))
        cleanup.callback(shutil.rmtree, folder)
        audio, video = recording(ydl, identifier, file, folder, progress=progress)
        status = f"Saved in {folder}."
        if not video and Path(file["name"]).suffix.lower() in VIDEO:
            status += " Video codec unavailable. Using audio only."
        cover = folder / "cover.png"
        stem = str(Path(original).with_suffix(""))
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            if covers:
                if progress:
                    progress(0.90, "Fetching cover art", "")
                image = min(covers, key=lambda f: Path(f["name"]).stem.lower() not in (Path(stem).name.lower(), "cover", "front"))
                try:
                    picture = Path(tmp) / ("image" + Path(image["name"]).suffix.lower())
                    fetch(ydl, identifier, image, picture)
                    probe(picture)
                    core.encode_cover(core.require_ffmpeg(), picture, cover)
                except (ValueError, OSError, core.BuildError):
                    status += " Cover download failed."
                    cover.unlink(missing_ok=True)
            if stem in lyrics:
                try:
                    lrc = Path(tmp) / "lyrics.lrc"
                    fetch(ydl, identifier, lyrics[stem], lrc)
                    lrc.replace(audio.with_suffix(".lrc"))
                except (ValueError, OSError):
                    status += " Timed lyrics unavailable."
        if not cover.exists():
            if progress:
                progress(0.95, "Extracting cover art", "")
            core.auto_cover(core.require_ffmpeg(), audio, video, cover)
        cleanup.pop_all()
    if progress:
        progress(1.0, "Download complete", folder.name)
    return {"title": title, "artist": artist, "audio": str(audio), "video": str(video or ""),
            "cover": str(cover), "status": status}

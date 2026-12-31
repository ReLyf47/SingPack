"""Universal audio, video and image format registry, probing and fallback decoding.

Designed so SingPack works with standard-library Python only (using NumPy when
available for faster MIDI synthesis) and accepts every audio and video format:
free, proprietary, open-source and abandoned.

Decoding tiers:
  1. Bundled Mobipeg FFmpeg/FFprobe (all native demuxers, decoders, parsers &
     BSFs plus libdav1d, bzlib, lzma, liblc3, libcodec2, libuavs3d, libxevd).
  2. Bundled xmp-decode (60+ tracker/module formats via libxmp) and built-in
     MIDI/KAR/RMI synthesizer (auto-upgraded to FluidSynth/TiMidity if present).
  3. Automatic system fallback decoders if present on the host: system FFmpeg
     (distinct from bundled), vgmstream-cli, openmpt123, xmp, mikmod, SoX,
     sidplayfp, adplay, OptimFROG/LPAC/LA CLI tools, mpv, VLC, GStreamer,
     MPlayer, HandBrakeCLI and ImageMagick.
"""

from __future__ import annotations

import array
import contextlib
import functools
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

# --------------------------------------------------------- format registries

# Comprehensive registry of audio-only extensions (free, proprietary, open-source,
# lossless, hi-res, telecom, broadcast, game audio, tracker/module, MIDI, chiptune
# and abandoned formats). Pure video containers (e.g. .mp4, .mkv, .avi, .mov, .webm)
# stay in VIDEO_EXTENSIONS so the default audio file picker stays focused on audio,
# while probing/decoding still accepts audio tracks from ANY file or video container.
AUDIO_EXTENSIONS: tuple[str, ...] = (
    # Mainstream & modern lossy / container audio
    ".mp3", ".mp2", ".mp1", ".mpa", ".mpga", ".m2a",
    ".aac", ".adts", ".adif", ".loas", ".latm",
    ".m4a", ".m4b", ".m4p", ".m4r", ".f4a", ".f4b", ".isma", ".3ga",
    ".ogg", ".oga", ".opus", ".spx", ".weba", ".mka",
    ".wma", ".mpc", ".mp+", ".mpp",
    ".ac3", ".eac3", ".ec3", ".ac4", ".dts", ".dtshd", ".dtsma",
    ".mhas", ".iamf", ".lc3",
    # Lossless, hi-res, studio & uncompressed PCM
    ".flac", ".fla", ".alac",
    ".wav", ".wave", ".bwf", ".rf64", ".w64", ".amb",
    ".aif", ".aiff", ".aifc", ".caf",
    ".ape", ".mac", ".wv", ".wvc", ".tta", ".tak", ".shn",
    ".ofr", ".ofs", ".la", ".lpac", ".als",
    ".mlp", ".thd", ".truehd",
    ".dsf", ".dff", ".dst", ".wsd", ".mqa", ".sacd",
    ".au", ".snd", ".voc", ".svx", ".8svx", ".16svx", ".iff", ".maud",
    ".sd2", ".sf", ".ircam", ".nist", ".sph", ".paf", ".fap", ".pvf",
    ".avr", ".sox", ".sds", ".sdx", ".htk", ".mat", ".mat4", ".mat5",
    ".xi", ".wve", ".bonk", ".osq", ".rka", ".wa", ".qoa", ".dfpwm",
    ".pcm", ".raw", ".l16", ".s8", ".u8", ".s16", ".u16", ".s24", ".s32",
    ".f32", ".f64", ".alaw", ".ulaw", ".al", ".ul", ".lu", ".mu",
    ".cdr", ".cdda",
    # Proprietary, legacy, abandoned, telecom, dictation & Bluetooth audio
    ".ra", ".ram", ".rmj", ".vqf", ".vql", ".vqe", ".twq",
    ".amr", ".awb", ".gsm", ".qcp", ".evr", ".evrc",
    ".dss", ".ds2", ".dvf", ".msv", ".act", ".vox",
    ".lbc", ".ilbc", ".c2", ".codec2",
    ".g721", ".g722", ".722", ".g723", ".g723_1", ".g726", ".g728", ".g729",
    ".sln", ".sbc", ".msbc", ".aptx", ".aptxhd", ".cvsd", ".vms",
    ".mmf", ".aa", ".aax", ".aea", ".oma", ".omg", ".aa3", ".at3", ".at9", ".atrac",
    ".bit", ".dra", ".rso", ".smp", ".sou", ".txw", ".sbg",
    # MIDI & Karaoke MIDI
    ".mid", ".midi", ".kar", ".rmi", ".smf", ".xmi", ".hmp", ".hmi",
    # Tracker & module music (60+ formats)
    ".mod", ".xm", ".it", ".s3m", ".mptm",
    ".med", ".mmd0", ".mmd1", ".mmd2", ".mmd3",
    ".stm", ".669", ".mtm", ".far", ".ult", ".okt", ".ptm", ".psm",
    ".imf", ".gdm", ".dmf", ".amf", ".ams", ".dbm", ".digi", ".dsm",
    ".j2b", ".mdl", ".mt2", ".plm", ".umx", ".mo3",
    ".sfx", ".sfx2", ".stk", ".wow", ".nst", ".m15", ".ice", ".st26", ".stp",
    ".pt36", ".dtm", ".rtm", ".c67", ".fmt", ".gt2", ".symmod",
    ".xpk", ".mmcmp", ".fnk", ".liq", ".mgt", ".mfp", ".abk", ".emod",
    ".ims", ".kris", ".ksm", ".masi", ".nt", ".p40", ".p61", ".pha",
    ".pm", ".pp", ".pru", ".skyt", ".unic", ".zen", ".dsym", ".mms",
    # Video game audio & console chiptunes
    ".adx", ".ahx", ".hca",
    ".brstm", ".bcstm", ".bfstm", ".bcwav", ".bfwav", ".brwav",
    ".cwav", ".fwav", ".rwav", ".bwav",
    ".ast", ".afc", ".aix", ".vag", ".xvag", ".svag", ".msf", ".scd", ".sxd",
    ".fsb", ".wem", ".bnk", ".pck", ".acb", ".xwb", ".sab", ".mab",
    ".nus3audio", ".nus3bank", ".ktss", ".lopus",
    ".dsp", ".hps", ".idsp", ".genh", ".rsd", ".rwsd", ".rwar", ".swav", ".sseq", ".strm",
    ".xa", ".xwma", ".xma", ".binka", ".ads", ".adf", ".adp", ".acm", ".apc", ".apm",
    ".bns", ".boa", ".btsnd", ".cdata", ".cvg", ".dcstr", ".derf", ".dtk",
    ".fwse", ".hcom", ".iss", ".kvag", ".laf", ".mca", ".mtaf", ".musx",
    ".sad", ".sadl", ".sdns", ".sga", ".sol", ".ss2", ".svs", ".vpk",
    ".wady", ".wsaud", ".xmd",
    ".nsf", ".nsfe", ".spc", ".gbs", ".vgm", ".vgz", ".gym", ".hes", ".kss", ".ay", ".sap",
    ".sid", ".psid", ".rsid",
    ".psf", ".psf2", ".usf", ".gsf", ".ssf", ".qsf", ".snsf", ".2sf", ".ncsf",
    ".ym", ".vtx", ".sc68", ".sndh", ".hvl", ".fc", ".fc13", ".fc14",
    ".rad", ".dro", ".cmf", ".rol", ".laa", ".d00", ".adl", ".a2m", ".lds",
    ".rix", ".sng", ".hsc", ".amd", ".msc", ".xms",
)

VIDEO_EXTENSIONS: tuple[str, ...] = (
    # Mainstream & modern containers
    ".mp4", ".m4v", ".mov", ".qt", ".mkv", ".mk3d", ".webm", ".avi",
    ".wmv", ".asf", ".flv", ".f4v", ".f4p", ".ogv", ".ogm", ".ogx",
    ".mpg", ".mpeg", ".mpe", ".m1v", ".m2v", ".mpv", ".m2p",
    ".vob", ".evo", ".vro", ".ts", ".m2ts", ".mts", ".m2t", ".tp", ".trp", ".tod",
    ".wtv", ".dvr-ms", ".dvr", ".3gp", ".3g2", ".3gpp", ".3gp2",
    ".divx", ".xvid", ".ismv", ".ism",
    # RealMedia, Flash, legacy & mobile video
    ".rm", ".rmvb", ".rv", ".ivr", ".swf", ".mqv", ".skm", ".k3g", ".amc",
    ".viv", ".vivo", ".nsv", ".nuv", ".amv", ".mtv", ".dpg", ".kux", ".lvf", ".ifv",
    # Broadcast, cinema, raw & mezzanine video
    ".mxf", ".gxf", ".lxf", ".dv", ".dif", ".nut",
    ".y4m", ".yuv", ".yuv10", ".v210", ".r3d", ".braw", ".cine", ".mv", ".mlv",
    ".flm", ".film", ".mj2", ".mjpeg", ".mjpg", ".mjp", ".mpjpeg", ".mxg",
    ".dnxhd", ".dnxhr", ".apv", ".drc", ".vc2", ".jxs", ".lcevc", ".ser",
    # Raw elementary video bitstreams
    ".h261", ".h263", ".263", ".h264", ".264", ".avc", ".26l",
    ".h265", ".265", ".hevc", ".h266", ".266", ".vvc",
    ".av1", ".obu", ".ivf", ".mivf", ".vp8", ".vp9", ".evc",
    ".avs", ".avs2", ".avs3", ".cavs", ".vc1", ".rcv", ".h26x",
    # Surveillance & screen capture formats
    ".dav", ".sec", ".arf", ".wrf", ".camrec", ".trec", ".rec", ".sdr2", ".hxvs",
    # Game FMV, console & abandoned animation/video
    ".bik", ".bk2", ".smk", ".roq", ".mve", ".fli", ".flc", ".flx", ".flic",
    ".thp", ".str", ".cpk", ".cak", ".vmd", ".san", ".seq", ".pmp", ".rl2", ".rpl",
    ".vb", ".vqa", ".wsvqa", ".xmv", ".yop", ".anm", ".bfi", ".c93", ".cin",
    ".dfa", ".dxa", ".ea", ".hnm", ".idcin", ".jv", ".lmlm4", ".mm",
    ".moflex", ".mods", ".usm", ".vx", ".hvqm4", ".h4m", ".rvid",
    ".agv", ".bmv", ".cdg", ".cdxl", ".frm", ".fv", ".gbav", ".gbm", ".gdv",
    ".gv3", ".imx", ".ipu", ".iv8", ".kwz", ".mvi", ".mvr", ".nc", ".pdv",
    ".pva", ".siff", ".smjpeg", ".tmv", ".txd", ".ty", ".ty+", ".vid", ".wc3", ".xl",
    # Animated image / motion formats
    ".gif", ".apng", ".webp", ".mng", ".avif", ".jxl",
)

COVER_EXTENSIONS: tuple[str, ...] = (
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".apng", ".bmp", ".dib",
    ".webp", ".avif", ".heic", ".heif", ".jxl", ".gif", ".tif", ".tiff",
    ".tga", ".psd", ".exr", ".hdr", ".dds", ".ktx", ".qoi",
    ".jp2", ".j2k", ".j2c", ".jls", ".pcx",
    ".ppm", ".pgm", ".pbm", ".pnm", ".pam", ".pfm", ".phm",
    ".sgi", ".rgb", ".ras", ".ico", ".svg", ".dpx", ".fits",
    ".xbm", ".xpm", ".xwd", ".astc", ".cri", ".mpo", ".pcd", ".pct", ".pict", ".vbn",
)

AUDIO_EXT_SET = frozenset(AUDIO_EXTENSIONS)
VIDEO_EXT_SET = frozenset(VIDEO_EXTENSIONS)
COVER_EXT_SET = frozenset(COVER_EXTENSIONS)
ALL_MEDIA_EXT_SET = AUDIO_EXT_SET | VIDEO_EXT_SET

MIDI_EXT_SET = frozenset({".mid", ".midi", ".kar", ".rmi", ".smf"})

TRACKER_EXT_SET = frozenset({
    ".mod", ".xm", ".it", ".s3m", ".mptm",
    ".med", ".mmd0", ".mmd1", ".mmd2", ".mmd3",
    ".stm", ".669", ".mtm", ".far", ".ult", ".okt", ".ptm", ".psm",
    ".imf", ".gdm", ".dmf", ".amf", ".ams", ".dbm", ".digi", ".dsm",
    ".j2b", ".mdl", ".mt2", ".plm", ".umx", ".mo3",
    ".sfx", ".sfx2", ".stk", ".wow", ".nst", ".m15", ".ice", ".st26", ".stp",
    ".pt36", ".dtm", ".rtm", ".c67", ".fmt", ".gt2", ".symmod",
    ".xpk", ".mmcmp", ".fnk", ".liq", ".mgt", ".mfp", ".abk", ".emod",
    ".ims", ".kris", ".ksm", ".masi", ".nt", ".p40", ".p61", ".pha",
    ".pm", ".pp", ".pru", ".skyt", ".unic", ".zen", ".dsym", ".mms",
})

# Priority ordering for Internet Archive derivatives (prefer crisp modern formats
# when multiple derivatives exist, while still supporting every single format).
ARCHIVE_VIDEO_PRIORITY: tuple[str, ...] = (
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".ogv", ".avi", ".mpg", ".mpeg",
    ".ts", ".m2ts", ".flv", ".wmv", ".asf", ".3gp", ".rmvb", ".rm", ".vob",
) + tuple(e for e in VIDEO_EXTENSIONS if e not in {
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".ogv", ".avi", ".mpg", ".mpeg",
    ".ts", ".m2ts", ".flv", ".wmv", ".asf", ".3gp", ".rmvb", ".rm", ".vob",
})

ARCHIVE_AUDIO_PRIORITY: tuple[str, ...] = (
    ".flac", ".wav", ".aiff", ".aif", ".wv", ".ape", ".alac", ".m4a",
    ".opus", ".ogg", ".oga", ".mp3", ".aac", ".wma", ".shn", ".mpc",
    ".tta", ".tak", ".ac3", ".dts", ".amr", ".spx", ".au", ".voc", ".ra",
) + tuple(e for e in AUDIO_EXTENSIONS if e not in {
    ".flac", ".wav", ".aiff", ".aif", ".wv", ".ape", ".alac", ".m4a",
    ".opus", ".ogg", ".oga", ".mp3", ".aac", ".wma", ".shn", ".mpc",
    ".tta", ".tak", ".ac3", ".dts", ".amr", ".spx", ".au", ".voc", ".ra",
})

# MIME Content-Type -> canonical extension map for direct URL downloads.
CONTENT_TYPE_EXT: dict[str, str] = {
    # Audio
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/x-mpeg": ".mp3",
    "audio/mp2": ".mp2", "audio/mpeg2": ".mp2",
    "audio/flac": ".flac", "audio/x-flac": ".flac",
    "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav", "audio/vnd.wave": ".wav",
    "audio/aiff": ".aiff", "audio/x-aiff": ".aiff",
    "audio/x-caf": ".caf", "audio/caf": ".caf",
    "audio/ogg": ".ogg", "application/ogg": ".ogg", "audio/vorbis": ".ogg",
    "audio/opus": ".opus", "audio/speex": ".spx",
    "audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "audio/m4a": ".m4a",
    "audio/aac": ".aac", "audio/aacp": ".aac", "audio/x-aac": ".aac",
    "audio/x-ms-wma": ".wma", "audio/wma": ".wma",
    "audio/x-ape": ".ape", "audio/ape": ".ape", "audio/x-monkeys-audio": ".ape",
    "audio/x-wavpack": ".wv", "audio/wavpack": ".wv",
    "audio/x-musepack": ".mpc", "audio/musepack": ".mpc",
    "audio/x-tta": ".tta", "audio/x-tak": ".tak", "audio/x-shorten": ".shn",
    "audio/ac3": ".ac3", "audio/eac3": ".eac3", "audio/vnd.dolby.dd-raw": ".ac3",
    "audio/vnd.dts": ".dts", "audio/vnd.dts.hd": ".dtshd",
    "audio/amr": ".amr", "audio/amr-wb": ".awb", "audio/3gpp": ".3ga",
    "audio/basic": ".au", "audio/x-au": ".au",
    "audio/x-pn-realaudio": ".ra", "audio/vnd.rn-realaudio": ".ra",
    "audio/midi": ".mid", "audio/x-midi": ".mid", "audio/mid": ".mid",
    "audio/sp-midi": ".mid", "audio/x-karaoke": ".kar",
    "audio/x-mod": ".mod", "audio/mod": ".mod", "audio/x-xm": ".xm",
    "audio/x-it": ".it", "audio/x-s3m": ".s3m",
    "audio/x-dsf": ".dsf", "audio/dsd": ".dsf", "audio/x-dff": ".dff",
    "audio/webm": ".weba", "audio/x-matroska": ".mka",
    "audio/vnd.audible.aax": ".aax", "audio/audible": ".aa",
    "audio/x-gsm": ".gsm", "audio/qcelp": ".qcp",
    # Video
    "video/mp4": ".mp4", "video/x-m4v": ".m4v",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv", "video/matroska": ".mkv",
    "video/webm": ".webm",
    "video/x-msvideo": ".avi", "video/avi": ".avi", "video/msvideo": ".avi",
    "video/x-ms-wmv": ".wmv", "video/x-ms-asf": ".asf",
    "video/x-flv": ".flv", "video/flv": ".flv", "video/x-f4v": ".f4v",
    "video/ogg": ".ogv", "video/theora": ".ogv",
    "video/mpeg": ".mpg", "video/mp2p": ".mpg", "video/mp2t": ".ts", "video/vnd.dlna.mpeg-tts": ".ts",
    "video/3gpp": ".3gp", "video/3gpp2": ".3g2",
    "video/vnd.rn-realvideo": ".rmvb", "application/vnd.rn-realmedia": ".rm",
    "application/vnd.rn-realmedia-vbr": ".rmvb",
    "video/x-dv": ".dv", "video/dv": ".dv",
    "application/mxf": ".mxf", "video/mxf": ".mxf",
    "video/h264": ".h264", "video/h265": ".hevc", "video/hevc": ".hevc",
    "video/av1": ".av1", "video/vp8": ".ivf", "video/vp9": ".ivf",
    "video/x-mjpeg": ".mjpeg", "video/mj2": ".mj2",
    "video/x-sgi-movie": ".mv", "video/x-flic": ".fli",
    "video/x-ms-wtv": ".wtv", "video/x-ms-dvr": ".dvr-ms",
    "application/x-shockwave-flash": ".swf",
    "image/gif": ".gif", "image/webp": ".webp", "image/apng": ".apng", "image/avif": ".avif",
}

# FFmpeg demuxers that can read external/arbitrary file paths or playlists, or
# misinterpret arbitrary text/bytes. Excluded when probing untrusted downloads.
UNSAFE_DOWNLOAD_DEMUXERS = frozenset({
    "concat", "hls", "applehttp", "dash", "imf", "sbg", "sdp", "rtp", "rtsp",
    "sap", "avisynth", "vapoursynth", "webm_dash_manifest", "dvdvideo",
    "tty", "ffmetadata", "data", "bin", "image2", "image2pipe",
    "srt", "ass", "webvtt", "lrc", "jacosub", "microdvd", "mpl2", "mpsub",
    "pjs", "realtext", "sami", "stl", "subviewer", "subviewer1", "vplayer",
    "aqtitle", "scc", "mcc", "rcwt", "tedcaptions", "dvbsub", "dvbtxt", "vobsub",
    "sup", "bintext", "xbin", "idf",
})

# Format names that ffprobe can return -> canonical extension.
FORMAT_NAME_TO_EXT: dict[str, str] = {
    "matroska": ".mkv", "webm": ".webm", "mov": ".mp4", "mp4": ".mp4",
    "avi": ".avi", "asf": ".wmv", "asf_o": ".wmv", "flv": ".flv", "live_flv": ".flv",
    "mpeg": ".mpg", "mpegps": ".mpg", "mpegts": ".ts", "mpegtsraw": ".ts",
    "rm": ".rmvb", "mxf": ".mxf", "gxf": ".gxf", "lxf": ".lxf", "nut": ".nut",
    "dv": ".dv", "wtv": ".wtv", "swf": ".swf", "bink": ".bk2", "smacker": ".smk",
    "roq": ".roq", "flic": ".fli", "ivf": ".ivf", "obu": ".obu", "av1": ".av1",
    "hevc": ".hevc", "h264": ".h264", "vvc": ".vvc", "mjpeg": ".mjpeg",
    "yuv4mpegpipe": ".y4m", "gif": ".gif", "apng": ".apng", "webp_anim": ".webp",
    "flac": ".flac", "mp3": ".mp3", "wav": ".wav", "w64": ".w64", "aiff": ".aiff",
    "caf": ".caf", "ogg": ".ogg", "aac": ".aac", "loas": ".loas",
    "ape": ".ape", "wv": ".wv", "tta": ".tta", "tak": ".tak", "shn": ".shn",
    "mpc": ".mpc", "mpc8": ".mpc", "ac3": ".ac3", "eac3": ".eac3", "ac4": ".ac4",
    "dts": ".dts", "dtshd": ".dtshd", "mlp": ".mlp", "truehd": ".thd",
    "dsf": ".dsf", "iff": ".iff", "au": ".au", "voc": ".voc",
    "amr": ".amr", "amrnb": ".amr", "amrwb": ".awb", "gsm": ".gsm", "qcp": ".qcp",
    "dss": ".dss", "ds2": ".ds2", "act": ".act", "aa": ".aa", "aax": ".aax",
    "oma": ".oma", "aea": ".aea", "vqf": ".vqf", "adx": ".adx", "hca": ".hca",
    "brstm": ".brstm", "bfstm": ".bfstm", "fsb": ".fsb", "vag": ".vag", "xa": ".xa",
    "xwma": ".xwma", "sbc": ".sbc", "aptx": ".aptx", "aptx_hd": ".aptxhd",
    "lc3": ".lc3", "codec2": ".c2", "ilbc": ".lbc", "bonk": ".bonk",
    "osq": ".osq", "rka": ".rka", "qoa": ".qoa", "dfpwm": ".dfpwm", "wavarc": ".wa",
    "nistsphere": ".sph", "ircam": ".sf", "paf": ".paf", "pvf": ".pvf", "avr": ".avr",
    "sox": ".sox", "sds": ".sds", "mmf": ".mmf", "wsd": ".wsd", "sacd": ".sacd",
}


# ------------------------------------------------------- tool discovery

def _resolve_sibling(ffmpeg: str | None, name: str) -> str | None:
    if ffmpeg:
        ffp = Path(ffmpeg)
        cand = ffp.with_name(name + ffp.suffix)
        if cand.is_file():
            return str(cand)
    return shutil.which(name)


def find_ffprobe(ffmpeg: str | None = None) -> str | None:
    return _resolve_sibling(ffmpeg, "ffprobe")


def find_xmp_decode(ffmpeg: str | None = None) -> str | None:
    return _resolve_sibling(ffmpeg, "xmp-decode")


def find_system_ffmpeg(exclude: str | None = None) -> str | None:
    """Locate an alternative FFmpeg binary on PATH / standard dirs distinct from `exclude`."""
    excl = Path(exclude).resolve() if exclude else None
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    candidates: list[Path] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry:
            candidates.append(Path(entry) / exe_name)
    if os.name != "nt":
        for d in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
            candidates.append(Path(d) / exe_name)
    seen: set[Path] = set()
    for cand in candidates:
        try:
            if not cand.is_file() or not os.access(cand, os.X_OK):
                continue
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved == excl or resolved in seen:
            continue
        seen.add(resolved)
        return str(cand)
    return None


@functools.lru_cache(maxsize=8)
def supported_decoders(ffmpeg: str) -> frozenset[str]:
    """Return the set of codec/decoder names supported by a given FFmpeg binary."""
    out = subprocess.run(
        [ffmpeg, "-hide_banner", "-decoders"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    if out.returncode != 0:
        return frozenset()
    names: set[str] = set()
    for line in out.stdout.decode("utf-8", "replace").splitlines():
        m = re.match(r"^\s*[VAS][A-Z.]{5}\s+([A-Za-z0-9_]+)\s+(.*)$", line)
        if not m:
            continue
        dec = m.group(1)
        desc = m.group(2)
        names.add(dec)
        # Map external wrapper decoders to their canonical codec names too, e.g.
        # "libdav1d ... (codec av1)" -> adds both "libdav1d" and "av1".
        cm = re.search(r"\(codec\s+([A-Za-z0-9_]+)\)", desc)
        if cm:
            names.add(cm.group(1))
    # FFmpeg's built-in "av1" decoder is hwaccel-only; only consider "av1" software-
    # decodable when libdav1d or libaom-av1 is present.
    if "av1" in names and not ({"libdav1d", "libaom-av1"} & names):
        names.discard("av1")
    return frozenset(names)


@functools.lru_cache(maxsize=8)
def safe_download_format_whitelist(ffprobe: str) -> str:
    """Build a self-contained demuxer whitelist from ffprobe, excluding playlists/scripts."""
    out = subprocess.run(
        [ffprobe, "-hide_banner", "-demuxers"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    if out.returncode != 0:
        return "mov,matroska,mp3,ogg,flac,wav,aac,asf,avi,mpegps,mpegts,flv,rm,aiff,caf,w64,ape,wv,tta,tak,mpc,mpc8,ac3,eac3,dts,truehd,mlp,amr,gsm,au,voc,dsf,mxf,nut"
    allowed: list[str] = []
    for line in out.stdout.decode("utf-8", "replace").splitlines():
        m = re.match(r"^\s*D\s+([A-Za-z0-9_,+-]+)\s+", line)
        if not m:
            continue
        parts = [p.strip() for p in m.group(1).split(",") if p.strip()]
        if any(p in UNSAFE_DOWNLOAD_DEMUXERS for p in parts):
            continue
        for p in parts:
            if p not in allowed:
                allowed.append(p)
    return ",".join(allowed)


# ------------------------------------------------------- probing helpers

def _ffprobe_json(ffprobe: str, path: Path, *, format_whitelist: str | None = None,
                  extra_args: list[str] | None = None) -> dict | None:
    cmd = [ffprobe, "-v", "error", "-protocol_whitelist", "file"]
    if format_whitelist:
        cmd.extend(["-format_whitelist", format_whitelist])
    if extra_args:
        cmd.extend(extra_args)
    cmd.extend([
        "-show_entries",
        "format=format_name,duration:format_tags:stream=index,codec_type,codec_name,duration,sample_rate,channels,width,height:stream_tags:stream_disposition=attached_pic",
        "-of", "json", str(path),
    ])
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    if res.returncode != 0 or not res.stdout:
        return None
    try:
        data = json.loads(res.stdout)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def _parse_tag_duration(tags: dict | None) -> float | None:
    if not isinstance(tags, dict):
        return None
    for k, v in tags.items():
        if k.lower().startswith("duration") and isinstance(v, str):
            m = re.match(r"^\s*(\d+):(\d+):(\d+(?:\.\d+)?)\s*$", v)
            if m:
                val = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
                if val > 0 and math.isfinite(val):
                    return val
    return None


def extract_duration_from_probe(info: dict | None, stream_type: str | None = None) -> float | None:
    if not info:
        return None
    fmt = info.get("format") or {}
    streams = info.get("streams") or []
    candidates: list[float] = []
    if stream_type:
        for s in streams:
            if s.get("codec_type") != stream_type:
                continue
            if stream_type == "video" and s.get("disposition", {}).get("attached_pic"):
                continue
            for raw in (s.get("duration"),):
                try:
                    v = float(raw)
                    if v > 0 and math.isfinite(v):
                        candidates.append(v)
                except (TypeError, ValueError):
                    pass
            td = _parse_tag_duration(s.get("tags"))
            if td:
                candidates.append(td)
    try:
        v = float(fmt.get("duration", 0))
        if v > 0 and math.isfinite(v):
            candidates.append(v)
    except (TypeError, ValueError):
        pass
    td = _parse_tag_duration(fmt.get("tags"))
    if td:
        candidates.append(td)
    if not stream_type:
        for s in streams:
            try:
                v = float(s.get("duration", 0))
                if v > 0 and math.isfinite(v):
                    candidates.append(v)
            except (TypeError, ValueError):
                pass
            td = _parse_tag_duration(s.get("tags"))
            if td:
                candidates.append(td)
    return candidates[0] if candidates else None


def can_ffmpeg_decode_stream(ffmpeg: str, path: Path, kind: str = "audio") -> bool:
    """Return True if `ffmpeg` can demux AND software-decode at least one stream of `kind`."""
    probe = find_ffprobe(ffmpeg)
    if not probe:
        return False
    extra = ["-f", "bink"] if path.suffix.lower() in (".bk2", ".bik") else None
    info = _ffprobe_json(probe, path, extra_args=extra)
    if not info:
        return False
    decs = supported_decoders(ffmpeg)
    for s in info.get("streams") or []:
        if s.get("codec_type") != kind:
            continue
        if kind == "video" and s.get("disposition", {}).get("attached_pic"):
            continue
        cname = s.get("codec_name") or ""
        if cname and cname in decs:
            return True
    return False


def ext_from_probe(info: dict, has_video: bool) -> str:
    fmt_raw = str((info.get("format") or {}).get("format_name", "")).lower()
    fmt_names = [p.strip() for p in fmt_raw.split(",") if p.strip()]
    if has_video:
        if "webm" in fmt_names:
            return ".webm"
        if "matroska" in fmt_names:
            return ".mkv"
        for name in fmt_names:
            ext = FORMAT_NAME_TO_EXT.get(name)
            if ext and ext in VIDEO_EXT_SET:
                return ext
        return ".mp4"
    # Audio-only containers
    if "mov" in fmt_names or "mp4" in fmt_names or "m4a" in fmt_names:
        return ".m4a"
    if "asf" in fmt_names or "asf_o" in fmt_names:
        return ".wma"
    if "matroska" in fmt_names:
        return ".mka"
    if "webm" in fmt_names:
        return ".weba"
    if "rm" in fmt_names:
        return ".ra"
    for name in fmt_names:
        ext = FORMAT_NAME_TO_EXT.get(name)
        if ext and ext in AUDIO_EXT_SET:
            return ext
    return ".bin"


# ----------------------------------------- built-in pure-Python MIDI engine

def _read_vlq(data: bytes, pos: int) -> tuple[int, int]:
    val = 0
    for _ in range(4):
        if pos >= len(data):
            raise ValueError("Truncated MIDI variable-length quantity")
        b = data[pos]
        pos += 1
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            return val, pos
    return val, pos


def _unwrap_midi_bytes(raw: bytes) -> bytes | None:
    """Accept Standard MIDI (MThd) or RIFF-wrapped MIDI (RIFF....RMID)."""
    if raw[:4] == b"MThd":
        return raw
    if len(raw) >= 20 and raw[:4] == b"RIFF" and raw[8:12] == b"RMID":
        idx = raw.find(b"MThd", 12)
        if idx != -1:
            return raw[idx:]
    return None


def parse_midi(path: Path) -> dict | None:
    """Parse a .mid/.midi/.kar/.rmi file into timed notes, duration and metadata."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    data = _unwrap_midi_bytes(raw)
    if not data or len(data) < 14 or data[:4] != b"MThd":
        return None
    hdr_len, _fmt, ntracks, division = struct.unpack_from(">IHHH", data, 4)
    if hdr_len < 6 or ntracks == 0 or division == 0:
        return None
    pos = 8 + hdr_len

    # Raw events across all tracks: (tick, kind, payload)
    tempo_changes: list[tuple[int, int]] = [(0, 500_000)]  # default 120 BPM
    note_events: list[tuple[int, int, int, int, int]] = []  # (tick, on/off, ch, note, vel)
    titles: list[str] = []

    for _ in range(ntracks):
        if pos + 8 > len(data):
            break
        chunk_id = data[pos:pos + 4]
        chunk_len = struct.unpack_from(">I", data, pos + 4)[0]
        pos += 8
        end = min(len(data), pos + chunk_len)
        if chunk_id != b"MTrk":
            pos = end
            continue
        tick = 0
        running = 0
        cur = pos
        while cur < end:
            try:
                delta, cur = _read_vlq(data, cur)
            except ValueError:
                break
            tick += delta
            if cur >= end:
                break
            status = data[cur]
            if status & 0x80:
                cur += 1
                if status < 0xF0:
                    running = status
            else:
                if not running:
                    break
                status = running

            if status == 0xFF:
                if cur >= end:
                    break
                meta_type = data[cur]
                cur += 1
                try:
                    mlen, cur = _read_vlq(data, cur)
                except ValueError:
                    break
                payload = data[cur:min(end, cur + mlen)]
                cur = min(end, cur + mlen)
                if meta_type == 0x51 and len(payload) == 3:
                    tempo = (payload[0] << 16) | (payload[1] << 8) | payload[2]
                    if tempo > 0:
                        tempo_changes.append((tick, tempo))
                elif meta_type == 0x03 and payload:
                    txt = payload.decode("utf-8", "replace").strip()
                    if txt and len(titles) < 4:
                        titles.append(txt)
                elif meta_type == 0x2F:
                    break
            elif status in (0xF0, 0xF7):
                try:
                    slen, cur = _read_vlq(data, cur)
                except ValueError:
                    break
                cur = min(end, cur + slen)
            else:
                msg = status & 0xF0
                ch = status & 0x0F
                if msg in (0xC0, 0xD0):
                    cur += 1
                else:
                    if cur + 2 > end:
                        break
                    d1, d2 = data[cur], data[cur + 1]
                    cur += 2
                    if msg == 0x90 and d2 > 0:
                        note_events.append((tick, 1, ch, d1, d2))
                    elif msg == 0x80 or (msg == 0x90 and d2 == 0):
                        note_events.append((tick, 0, ch, d1, 0))
        pos = end

    if not note_events:
        return None

    # Build tick -> seconds converter supporting both PPQN and SMPTE divisions.
    if division & 0x8000:
        fps_byte = -((division >> 8) - 256)
        fps = 29.97 if fps_byte == 29 else float(fps_byte)
        ticks_per_sec = max(1.0, fps * (division & 0xFF))
        def tick_to_sec(t: int) -> float:
            return t / ticks_per_sec
    else:
        ppqn = float(division)
        tempo_changes.sort(key=lambda x: x[0])
        segments: list[tuple[int, float, int]] = []  # (start_tick, start_sec, us_per_quarter)
        cur_tick, cur_sec, cur_tempo = 0, 0.0, 500_000
        for t, tempo in tempo_changes:
            if t > cur_tick:
                cur_sec += ((t - cur_tick) / ppqn) * (cur_tempo / 1_000_000.0)
                cur_tick = t
            cur_tempo = tempo
            if segments and segments[-1][0] == t:
                segments[-1] = (t, cur_sec, cur_tempo)
            else:
                segments.append((t, cur_sec, cur_tempo))
        if not segments:
            segments.append((0, 0.0, 500_000))
        seg_ticks = [s[0] for s in segments]

        def tick_to_sec(t: int) -> float:
            lo, hi = 0, len(seg_ticks) - 1
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if seg_ticks[mid] <= t:
                    lo = mid
                else:
                    hi = mid - 1
            st, ss, tempo = segments[lo]
            return ss + ((t - st) / ppqn) * (tempo / 1_000_000.0)

    # Pair note-on / note-off events into spans: (start_s, end_s, ch, pitch, vel)
    note_events.sort(key=lambda e: (e[0], e[1]))
    active: dict[tuple[int, int], list[tuple[float, int]]] = {}
    notes: list[tuple[float, float, int, int, int]] = []
    max_sec = 0.0
    for tick, is_on, ch, pitch, vel in note_events:
        sec = tick_to_sec(tick)
        if sec > max_sec:
            max_sec = sec
        key = (ch, pitch)
        if is_on:
            active.setdefault(key, []).append((sec, vel))
        else:
            stack = active.get(key)
            if stack:
                start_s, start_v = stack.pop(0)
                dur = max(0.03, min(sec - start_s, 8.0))
                notes.append((start_s, start_s + dur, ch, pitch, start_v))
    for (ch, pitch), stack in active.items():
        for start_s, start_v in stack:
            end_s = min(max_sec + 0.5, start_s + 1.5)
            notes.append((start_s, max(start_s + 0.05, end_s), ch, pitch, start_v))

    duration = max((n[1] for n in notes), default=max_sec) + 0.35
    if duration <= 0:
        return None
    title = titles[0] if titles else ""
    return {"duration": duration, "notes": notes, "title": title}


def synthesize_midi_to_wav(src: Path, dst: Path, *, sample_rate: int = 48000,
                           max_seconds: int = 1200) -> bool:
    """Render MIDI/KAR/RMI to 48 kHz 16-bit stereo WAV using FluidSynth/TiMidity or built-in synth."""
    # 1) Prefer FluidSynth with a system SoundFont if available.
    fs = shutil.which("fluidsynth")
    if fs:
        sf_candidates = [
            Path("/usr/share/soundfonts/FluidR3_GM.sf2"),
            Path("/usr/share/soundfonts/default.sf2"),
            Path("/usr/share/sounds/sf2/FluidR3_GM.sf2"),
            Path("/usr/share/sounds/sf2/TimGM6mb.sf2"),
            Path("/usr/share/sounds/sf2/default-GM.sf2"),
        ]
        sf = next((p for p in sf_candidates if p.is_file()), None)
        if sf is None:
            for root in (Path("/usr/share/soundfonts"), Path("/usr/share/sounds/sf2")):
                if root.is_dir():
                    sf = next((p for p in sorted(root.glob("*.sf[23]")) if p.is_file()), None)
                    if sf:
                        break
        if sf is not None:
            res = subprocess.run(
                [fs, "-ni", "-F", str(dst), "-r", str(sample_rate), str(sf), str(src)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            )
            if res.returncode == 0 and dst.is_file() and dst.stat().st_size > 44:
                return True

    # 2) Next try TiMidity++ or WildMIDI if installed.
    for cmd_builder in (
        lambda exe: [exe, str(src), "-Ow", "-s", str(sample_rate), "-o", str(dst)],
        lambda exe: [exe, "-o", str(dst), "-r", str(sample_rate), str(src)],
    ):
        tool = shutil.which("timidity" if "-Ow" in cmd_builder("x") else "wildmidi")
        if tool:
            res = subprocess.run(
                cmd_builder(tool),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            )
            if res.returncode == 0 and dst.is_file() and dst.stat().st_size > 44:
                return True

    # 3) Zero-dependency built-in polyphonic synthesizer (NumPy fast path + stdlib fallback).
    parsed = parse_midi(src)
    if not parsed:
        return False
    duration = min(float(max_seconds), parsed["duration"])
    total_samples = max(1, int(round(duration * sample_rate)))
    notes = parsed["notes"]

    try:
        import numpy as np
        left = np.zeros(total_samples, dtype=np.float32)
        right = np.zeros(total_samples, dtype=np.float32)
        two_pi = 2.0 * math.pi
        for start_s, end_s, ch, pitch, vel in notes:
            i0 = int(start_s * sample_rate)
            i1 = min(total_samples, int((end_s + 0.08) * sample_rate))
            if i0 >= total_samples or i1 <= i0:
                continue
            n = i1 - i0
            t = np.arange(n, dtype=np.float32) / float(sample_rate)
            amp = (vel / 127.0) * 0.14
            if ch == 9:
                # Percussion channel: short pitched thump + decaying burst.
                decay = np.exp(-t * 28.0)
                if pitch in (35, 36):
                    sig = np.sin(two_pi * (120.0 * np.exp(-t * 18.0) + 45.0) * t) * np.exp(-t * 16.0)
                else:
                    phase = (t * (180.0 + (pitch % 24) * 35.0))
                    sig = (np.sin(two_pi * phase) + 0.5 * np.sin(two_pi * phase * 2.73)) * decay
                sig = (sig * amp).astype(np.float32)
                left[i0:i1] += sig
                right[i0:i1] += sig
            else:
                freq = 440.0 * (2.0 ** ((pitch - 69) / 12.0))
                atk = max(1, min(n, int(0.008 * sample_rate)))
                rel = max(1, min(n, int(0.06 * sample_rate)))
                env = np.exp(-t * 1.4).astype(np.float32)
                env[:atk] *= np.linspace(0.0, 1.0, atk, dtype=np.float32)
                env[-rel:] *= np.linspace(1.0, 0.0, rel, dtype=np.float32)
                ph = two_pi * freq * t
                sig = (np.sin(ph) + 0.35 * np.sin(2.0 * ph) + 0.12 * np.sin(3.0 * ph)) * env * amp
                pan = ((ch % 7) - 3) * 0.12
                left[i0:i1] += sig * (0.5 - pan) * 1.4
                right[i0:i1] += sig * (0.5 + pan) * 1.4
        peak = max(float(np.abs(left).max()), float(np.abs(right).max()), 1e-6)
        gain = min(1.0, 0.92 / peak)
        interleaved = np.empty(total_samples * 2, dtype="<i2")
        interleaved[0::2] = np.clip(left * gain * 32767.0, -32768, 32767).astype("<i2")
        interleaved[1::2] = np.clip(right * gain * 32767.0, -32768, 32767).astype("<i2")
        pcm_bytes = interleaved.tobytes()
    except ImportError:
        # Pure Python standard-library fallback (no external packages required).
        buf = array.array("f", [0.0]) * total_samples
        two_pi = 2.0 * math.pi
        for start_s, end_s, ch, pitch, vel in notes:
            i0 = int(start_s * sample_rate)
            i1 = min(total_samples, int((end_s + 0.05) * sample_rate))
            if i0 >= total_samples or i1 <= i0:
                continue
            freq = 440.0 * (2.0 ** ((pitch - 69) / 12.0)) if ch != 9 else 110.0
            amp = (vel / 127.0) * 0.12
            step = two_pi * freq / sample_rate
            n = i1 - i0
            atk = max(1, min(n, int(0.008 * sample_rate)))
            rel = max(1, min(n, int(0.05 * sample_rate)))
            for k in range(n):
                env = 1.0
                if k < atk:
                    env = k / atk
                elif k > n - rel:
                    env = (n - k) / rel
                buf[i0 + k] += math.sin(step * k) * env * amp
        peak = max((abs(x) for x in buf), default=1e-6) or 1e-6
        gain = min(1.0, 0.92 / peak) * 32767.0
        pcm = array.array("h")
        for x in buf:
            v = max(-32768, min(32767, int(x * gain)))
            pcm.append(v)
            pcm.append(v)
        if sys.byteorder != "little":
            pcm.byteswap()
        pcm_bytes = pcm.tobytes()

    with wave.open(str(dst), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return dst.is_file() and dst.stat().st_size > 44


# -------------------------------------------- universal audio fallback chain

def _run_silent(cmd: list[str], *, timeout: int | None = None) -> bool:
    try:
        res = subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, timeout=timeout,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _is_valid_wav(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 44


def probe_fallback_audio(path: Path, ffmpeg: str | None = None) -> dict | None:
    """Probe non-FFmpeg-native audio formats (trackers, MIDI, system ffprobe)."""
    ext = path.suffix.lower()

    # 1) Bundled xmp-decode (60+ tracker/module formats)
    xmp = find_xmp_decode(ffmpeg)
    if xmp:
        res = subprocess.run(
            [xmp, "--probe", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        if res.returncode == 0 and res.stdout:
            try:
                info = json.loads(res.stdout.decode("utf-8", "replace"))
                dur = float(info.get("duration") or 0)
                if dur > 0:
                    return {
                        "duration": dur,
                        "tags": {"title": info.get("title", "")} if info.get("title") else {},
                        "format": info.get("format", "module"),
                        "backend": "xmp-decode",
                    }
            except (ValueError, TypeError):
                pass

    # 2) Built-in MIDI / KAR / RMI parser
    if ext in MIDI_EXT_SET or _unwrap_midi_bytes(path.read_bytes()[:32] if path.is_file() else b""):
        midi = parse_midi(path)
        if midi:
            return {
                "duration": midi["duration"],
                "tags": {"title": midi["title"]} if midi.get("title") else {},
                "format": "midi",
                "backend": "midi",
            }

    # 3) Alternative system ffprobe (e.g. distro FFmpeg with libopenmpt/libgme/etc.)
    sys_ff = find_system_ffmpeg(exclude=ffmpeg)
    sys_probe = find_ffprobe(sys_ff) if sys_ff else None
    if sys_probe:
        info = _ffprobe_json(sys_probe, path)
        if info and any(s.get("codec_type") == "audio" for s in info.get("streams") or []):
            dur = extract_duration_from_probe(info, "audio")
            tags = {
                k.lower(): v
                for section in [*(info.get("streams") or []), info.get("format") or {}]
                for k, v in (section.get("tags") or {}).items()
                if isinstance(v, str)
            }
            return {
                "duration": dur,
                "tags": tags,
                "format": str((info.get("format") or {}).get("format_name", "")),
                "backend": "system-ffmpeg",
            }

    return None


def transcode_fallback_audio(src: Path, dst_wav: Path, ffmpeg: str | None = None,
                             *, max_seconds: int = 1200) -> bool:
    """Decode an audio format that bundled FFmpeg cannot decode natively into 48kHz stereo WAV."""
    ext = src.suffix.lower()

    # 1) Bundled xmp-decode (60+ tracker/module formats — zero external deps)
    xmp = find_xmp_decode(ffmpeg)
    if xmp and _run_silent([xmp, str(src), str(dst_wav), str(max_seconds)]) and _is_valid_wav(dst_wav):
        return True
    dst_wav.unlink(missing_ok=True)

    # 2) MIDI / KAR / RMI (FluidSynth -> TiMidity -> WildMIDI -> built-in synth)
    try:
        head = src.read_bytes()[:32]
    except OSError:
        head = b""
    if ext in MIDI_EXT_SET or _unwrap_midi_bytes(head) is not None:
        if synthesize_midi_to_wav(src, dst_wav, max_seconds=max_seconds) and _is_valid_wav(dst_wav):
            return True
        dst_wav.unlink(missing_ok=True)

    # 3) Alternative system FFmpeg (may include libopenmpt, libgme, libmpeghdec, libfdk_aac, etc.)
    sys_ff = find_system_ffmpeg(exclude=ffmpeg)
    if sys_ff:
        if _run_silent([
            sys_ff, "-y", "-v", "error", "-protocol_whitelist", "file",
            "-i", str(src), "-t", str(max_seconds), "-vn",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(dst_wav),
        ]) and _is_valid_wav(dst_wav):
            return True
        dst_wav.unlink(missing_ok=True)

    # 4) Game audio: vgmstream-cli / vgmstream123 (1,000+ proprietary console/PC game formats)
    for exe_name in ("vgmstream-cli", "vgmstream123"):
        exe = shutil.which(exe_name)
        if exe:
            cmd = ([exe, "-o", str(dst_wav), str(src)] if exe_name == "vgmstream-cli"
                   else [exe, "-w", str(dst_wav), str(src)])
            if _run_silent(cmd) and _is_valid_wav(dst_wav):
                return True
            dst_wav.unlink(missing_ok=True)

    # 5) Tracker / chiptune / retro / scientific CLI decoders if installed on host
    cli_attempts: list[tuple[str, list[str]]] = [
        ("openmpt123", ["--force", "--samplerate", "48000", "--channels", "2", "--output", str(dst_wav), str(src)]),
        ("xmp", ["-f", "48000", "-o", str(dst_wav), str(src)]),
        ("sox", [str(src), "-r", "48000", "-c", "2", "-b", "16", str(dst_wav)]),
        ("sidplayfp", ["-w" + str(dst_wav), "-f48000", "-t" + str(min(max_seconds, 240)), str(src)]),
        ("adplay", ["-O", "disk", "-d", str(dst_wav), "-f", "48000", "-b", "16", str(src)]),
        ("ofr", ["--decode", str(src), "--output", str(dst_wav)]),
        ("ofs", ["--decode", str(src), "--output", str(dst_wav)]),
        ("la", ["-console", str(src), str(dst_wav)]),
        ("lpac", ["-x", str(src), str(dst_wav)]),
        ("mac", [str(src), str(dst_wav), "-d"]),
        ("wvunpack", ["-y", str(src), "-o", str(dst_wav)]),
        ("mpcdec", [str(src), str(dst_wav)]),
        ("tta", ["-d", str(src), "-o", str(dst_wav)]),
        ("shorten", ["-x", str(src), str(dst_wav)]),
        ("faad", ["-o", str(dst_wav), str(src)]),
        ("opusdec", ["--rate", "48000", str(src), str(dst_wav)]),
        ("oggdec", ["-o", str(dst_wav), str(src)]),
        ("speexdec", [str(src), str(dst_wav)]),
    ]
    for name, args in cli_attempts:
        exe = shutil.which(name)
        if not exe:
            continue
        if _run_silent([exe, *args]) and _is_valid_wav(dst_wav):
            return True
        dst_wav.unlink(missing_ok=True)

    # 6) Universal media frameworks (mpv, VLC, GStreamer, MPlayer — OS/DirectShow/QuickTime codecs)
    mpv = shutil.which("mpv")
    if mpv:
        if _run_silent([
            mpv, "--no-config", "--no-video", "--ao=pcm",
            f"--ao-pcm-file={dst_wav}", "--audio-samplerate=48000",
            "--audio-channels=stereo", str(src),
        ]) and _is_valid_wav(dst_wav):
            return True
        dst_wav.unlink(missing_ok=True)

    for vlc_name in ("cvlc", "vlc"):
        vlc = shutil.which(vlc_name)
        if vlc:
            sout = f"#transcode{{acodec=s16l,channels=2,samplerate=48000}}:std{{access=file,mux=wav,dst={dst_wav}}}"
            if _run_silent([vlc, "-I", "dummy", "--no-video", "--sout", sout, str(src), "vlc://quit"]) and _is_valid_wav(dst_wav):
                return True
            dst_wav.unlink(missing_ok=True)

    gst = shutil.which("gst-launch-1.0")
    if gst:
        if _run_silent([
            gst, "filesrc", f"location={src}", "!", "decodebin", "!",
            "audioconvert", "!", "audioresample", "!",
            "audio/x-raw,format=S16LE,channels=2,rate=48000", "!",
            "wavenc", "!", "filesink", f"location={dst_wav}",
        ]) and _is_valid_wav(dst_wav):
            return True
        dst_wav.unlink(missing_ok=True)

    mplayer = shutil.which("mplayer")
    if mplayer:
        if _run_silent([
            mplayer, "-vc", "null", "-vo", "null", "-ao", f"pcm:fast:waveheader:file={dst_wav}", str(src),
        ]) and _is_valid_wav(dst_wav):
            return True
        dst_wav.unlink(missing_ok=True)

    return False


@contextlib.contextmanager
def staged_audio(src: Path, ffmpeg: str, *, max_seconds: int = 1200):
    """Yield a path decodable by bundled `ffmpeg` (either `src` directly or a temp WAV)."""
    if can_ffmpeg_decode_stream(ffmpeg, src, "audio"):
        yield src
        return
    with tempfile.TemporaryDirectory(prefix="singpack-audio-") as tmp:
        wav = Path(tmp) / "decoded.wav"
        if transcode_fallback_audio(src, wav, ffmpeg, max_seconds=max_seconds):
            yield wav
            return
    # Let bundled FFmpeg attempt directly so callers get a clear FFmpeg error if truly unreadable.
    yield src


# -------------------------------------------- universal video fallback chain

def probe_fallback_video_duration(path: Path, ffmpeg: str | None = None) -> float | None:
    sys_ff = find_system_ffmpeg(exclude=ffmpeg)
    sys_probe = find_ffprobe(sys_ff) if sys_ff else None
    if not sys_probe:
        return None
    info = _ffprobe_json(sys_probe, path)
    return extract_duration_from_probe(info, "video")


def can_decode_video_any(path: Path, ffmpeg: str) -> bool:
    """Return True if bundled FFmpeg OR an available system fallback can decode video from `path`."""
    if can_ffmpeg_decode_stream(ffmpeg, path, "video"):
        return True
    sys_ff = find_system_ffmpeg(exclude=ffmpeg)
    if sys_ff and can_ffmpeg_decode_stream(sys_ff, path, "video"):
        return True
    return False


def transcode_fallback_video_to_y4m(src: Path, dst_y4m: Path, duration: float,
                                    width: int, height: int, fps: int,
                                    ffmpeg: str | None = None) -> bool:
    """Fallback video decoder for exotic/proprietary codecs unsupported by bundled FFmpeg.

    Produces a normalized YUV4MPEG2 (`.y4m`) or lossless intermediate decodable by Mobipeg.
    """
    scale = (
        f"bwdif=mode=send_frame:parity=auto:deint=interlaced,"
        f"fps={fps},scale=iw*sar:ih:flags=bicubic,"
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:out_range=full,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
    )
    frames = max(1, round(duration * fps))

    # 1) System FFmpeg (e.g. distro FFmpeg with libdavs2, libjxl, liblcevc_dec, libbluray, etc.)
    sys_ff = find_system_ffmpeg(exclude=ffmpeg)
    if sys_ff:
        if _run_silent([
            sys_ff, "-y", "-v", "error", "-protocol_whitelist", "file",
            "-i", str(src), "-map", "0:V:0", "-an",
            "-vf", scale, "-frames:v", str(frames),
            "-pix_fmt", "yuv420p", "-f", "yuv4mpegpipe", str(dst_y4m),
        ]) and dst_y4m.is_file() and dst_y4m.stat().st_size > 64:
            return True
        dst_y4m.unlink(missing_ok=True)

    # 2) mpv -> yuv4mpegpipe
    mpv = shutil.which("mpv")
    if mpv:
        if _run_silent([
            mpv, "--no-config", "--no-audio", f"--end={duration:.3f}",
            f"--vf=fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
            "--of=yuv4mpegpipe", f"--o={dst_y4m}", str(src),
        ]) and dst_y4m.is_file() and dst_y4m.stat().st_size > 64:
            return True
        dst_y4m.unlink(missing_ok=True)

    # 3) GStreamer -> y4menc (leverages OS DirectShow / MediaFoundation / GStreamer plugins)
    gst = shutil.which("gst-launch-1.0")
    if gst:
        if _run_silent([
            gst, "filesrc", f"location={src}", "!", "decodebin", "!",
            "videoconvert", "!", "videoscale", "!", "videorate", "!",
            f"video/x-raw,format=I420,width={width},height={height},framerate={fps}/1", "!",
            "y4menc", "!", "filesink", f"location={dst_y4m}",
        ]) and dst_y4m.is_file() and dst_y4m.stat().st_size > 64:
            return True
        dst_y4m.unlink(missing_ok=True)

    # 4) VLC -> lossless/mjpeg matroska intermediate (then Mobipeg decodes it)
    for vlc_name in ("cvlc", "vlc"):
        vlc = shutil.which(vlc_name)
        if vlc:
            mkv = dst_y4m.with_suffix(".mkv")
            sout = f"#transcode{{vcodec=MJPG,vb=20000,fps={fps},width={width},height={height},acodec=none}}:std{{access=file,mux=mkv,dst={mkv}}}"
            if _run_silent([vlc, "-I", "dummy", "--no-audio", f"--stop-time={duration:.3f}",
                            "--sout", sout, str(src), "vlc://quit"]) and mkv.is_file() and mkv.stat().st_size > 1024:
                mkv.replace(dst_y4m)
                return True
            mkv.unlink(missing_ok=True)

    # 5) MPlayer -> yuv4mpeg
    mplayer = shutil.which("mplayer")
    if mplayer:
        if _run_silent([
            mplayer, "-nosound", "-benchmark", "-endpos", f"{duration:.3f}",
            "-vo", f"yuv4mpeg:file={dst_y4m}", str(src),
        ]) and dst_y4m.is_file() and dst_y4m.stat().st_size > 64:
            return True
        dst_y4m.unlink(missing_ok=True)

    # 6) HandBrakeCLI -> mp4 intermediate
    hb = shutil.which("HandBrakeCLI")
    if hb:
        mp4 = dst_y4m.with_suffix(".mp4")
        if _run_silent([
            hb, "-i", str(src), "-o", str(mp4), "--stop-at", f"seconds:{duration:.3f}",
            "-a", "none", "-e", "x264", "-q", "18", "-r", str(fps), "--cfr",
            "-X", str(width), "-Y", str(height),
        ]) and mp4.is_file() and mp4.stat().st_size > 1024:
            mp4.replace(dst_y4m)
            return True
        mp4.unlink(missing_ok=True)

    return False


# -------------------------------------------- universal image fallback chain

def transcode_fallback_image(src: Path, dst_png: Path, ffmpeg: str | None = None) -> bool:
    """Decode exotic/proprietary cover images (e.g. JXL, SVG, XCF, camera RAW) to PNG."""
    sys_ff = find_system_ffmpeg(exclude=ffmpeg)
    if sys_ff:
        if _run_silent([
            sys_ff, "-y", "-v", "error", "-protocol_whitelist", "file",
            "-i", str(src), "-frames:v", "1", "-pix_fmt", "rgb24", str(dst_png),
        ]) and dst_png.is_file() and dst_png.stat().st_size > 64:
            return True
        dst_png.unlink(missing_ok=True)

    for tool_name in ("magick", "convert"):
        tool = shutil.which(tool_name)
        if tool:
            if _run_silent([tool, f"{src}[0]", "-strip", f"PNG24:{dst_png}"]) and dst_png.is_file() and dst_png.stat().st_size > 64:
                return True
            dst_png.unlink(missing_ok=True)
    return False

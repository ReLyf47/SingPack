# SingPack · Songmaker for Let’s Sing 2025

[![License MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Desktop Windows and Linux](https://img.shields.io/badge/desktop-Windows%20%7C%20Linux-8663cd)](docs/DESKTOP.md)
[![CLI Python 3.9+](https://img.shields.io/badge/CLI-Python%203.9%2B-3776ab)](docs/USAGE.md)

**SingPack** turns your own recordings and karaoke charts into a custom song pack
for **Let’s Sing 2025 on PS4**. Import an UltraStar chart or generate a draft
from audio, preview the lyrics and pitch bars, then build and validate a DLC package.

[Downloads](https://github.com/ReLyf47/SingPack/releases) · [Build the desktop app](docs/DESKTOP.md#building-the-applications) · [Use the CLI](docs/USAGE.md) · [Package and install](docs/PACKAGING.md)

> [!IMPORTANT]
> SingPack targets the PS4 release `CUSA46879` and the existing French DLC slot
> `LS2025FRADLC0000`. Each installation replaces that slot. A new pack name
> does **not** allocate another DLC number. Back up the original DLC first.
> Use only media you have permission to convert and [keep your packs private](LEGAL.md).

![SingPack’s native Auto chart screen with vocal separation, lyric lookup and draft controls](docs/desktop.png)

## What you can make

| Start with | What SingPack does |
| --- | --- |
| UltraStar `.txt` chart | Converts lyrics and notes, preserves duet parts and adjusts the singing range by whole octaves. |
| Any audio format | **Auto chart** decodes free, proprietary, open-source and abandoned audio (FLAC, MP3, WAV, Ogg, M4A, Opus, WMA, AIFF, APE, WV, TAK, TTA, MPC, SHN, DSD/DSF/DFF, AC-3, DTS, TrueHD, AMR, RealAudio, ATRAC, game audio, MIDI/KAR/RMI, 60+ tracker modules & more) and creates an editable UltraStar draft. |
| A title or artist | [**Download**](docs/DESKTOP.md#find-a-song) lets you copy a YouTube link, use a result with local audio, or download a CC0 or public-domain recording from Internet Archive. |
| A folder of songs | **Library** imports one song per subfolder and prefers a `[MULTI]` duet chart when present. |
| Any video format | Converts any local video (MP4, MKV, WebM, MOV, AVI, WMV, ASF, FLV, MPEG, TS/M2TS, VOB, MXF, RM/RMVB, ProRes, DNxHD, DV, Bink, Smacker, H.264/HEVC/AV1/VVC/VP8/VP9/Theora/MPEG-1/2/4/VC-1/AVS3/EVC, GIF/APNG & more) to Bink 2 at 720p and 25 fps. The selected audio supplies the soundtrack. |
| An extracted DLC pack | Adds songs alongside the existing catalog. Duplicate song IDs require a new ID before import. |

## Get started

This repository contains the source and build scripts. The [desktop guide](docs/DESKTOP.md)
covers the build dependencies, native [Blood](https://github.com/anomalyco/blood)
interface and native video encoder. The build scripts produce the following files
in `dist/` on an x86-64 Linux build host.

| Target | Local build output |
| --- | --- |
| Windows 10/11 x64 | `SingPack-Windows-x64.msi` or `SingPack-Windows-x64.exe` |
| Linux x86-64 | `SingPack-Linux-x64` |

The desktop builds include Python, [yt-dlp](https://github.com/yt-dlp/yt-dlp), the [Mobipeg](https://github.com/quatric/mobipeg)
fork of FFmpeg and FFprobe (built with all native demuxers, decoders, parsers and
bitstream filters plus `dav1d`, `bzip2`, `liblzma`, `liblc3`, `codec2`, `uavs3d`
and `xevd`), `xmp-decode` (libxmp) for tracker modules, a built-in MIDI/KAR/RMI
synthesizer, the chart models and LibOrbisPkg PkgTool.
On Linux run `chmod +x SingPack-Linux-x64` before first launch. Video works without Wine.

### Build your first pack

1. Choose **New pack** for an empty catalog, or **Open pack** to keep songs
   from an [extracted DLC](docs/PACKAGING.md). Keep source files outside the pack.
2. Open **Add song** — one compact screen with your audio, optional background
   video, cover image, metadata, lyricsless toggle, and collapsible song settings.
   Modes **Import .txt**, **Library** (parallel audio import), and **Find online**
   sit in the same tab strip.
3. Click **Generate lyrics & timing draft** to run parallel vocal separation,
   multi-cue vocal activity filtering, and forced online lookup across 17 free
   lyrics providers (word-synced TTML/Lrcmux/QRC/YRC/richSync, line-synced LRC,
   and plain fallback), or toggle **No on-screen lyrics** when your video already
   has burned-in lyrics.
4. Review or tweak the **Lyrics & timing draft**, then click **Add song to pack**.
   Video encodes in parallel across CPU cores alongside audio, cover, and chart
   generation with a live progress bar (percentage, FPS, and ETA) and refreshes
   `Project.gp4` automatically.
5. Click **Preview** to play the full song with its packaged video, highlighted
   syllables, duet parts and gold bonus notes. Open **Check & build** and click
   **Build PKG** to validate and package the DLC with live progress.

### Auto chart and lyrics

Choose one recording up to 20 minutes long. Keep vocal separation on for a
full mix, or turn it off for an isolated vocal. SingPack runs Spleeter in
parallel overlapping chunks while simultaneously searching 17 free zero-key
online lyrics providers (including BetterLyrics, lrc.red, Binimum, Lrcmux,
Unison, SimpMusic, LRCLIB, NetEase, KuGou, Megalobiz, PetitLyrics, Genius,
lyrics.ovh, ChartLyrics, and Lyrist). Synced lyrics gate out intros, solos, and
outros so non-vocal sections are never charted as lyrics. Turn on **No on-screen
lyrics** (or pass `--no-lyrics` on the CLI) for videos that already show lyrics.
**Romanize** writes a draft in Latin letters locally. See
[Lyrics and romanization](docs/DESKTOP.md#lyrics-and-romanization).

## Command line

The converter runs independently with Python 3.9+ and FFmpeg. Follow
[tool setup](docs/TOOLING.md) before trying this example with your own files.

```bash
python3 letssing.py init mypack
python3 letssing.py add "Artist - Song/song.txt" --pack mypack --no-video
python3 letssing.py gp4 mypack
python3 letssing.py check mypack
```

The CLI reports a missing `.bk2` for an audio-only song. That song plays over
black. Resolve any other missing files before packaging. Regenerate the GP4
manifest after every addition and before each build. See the [CLI guide](docs/USAGE.md)
for batch conversion, chart-only edits and video options.

## Releases and compatibility

Pushes to `main` run the [build and tests](.github/workflows/release.yml) and
save the downloads as a workflow artifact. Only a version tag such as `v1.2.0`
publishes a GitHub release with all three downloads and SHA-256 checksums.

The original converter was tested on PS4 with a 216-song pack, including
duets and Bink 2 video. This fork’s desktop workflow was tested on Linux and
the Windows executable was exercised under Wine. The preview helps check timing.
The new native encoder's output and final scoring still need a console test.

## Project and credits

This fork builds on **karaketacode’s Let’s Sing 2025 DLC boilerplate**.
Thanks to the UltraStar chart authors, the GBAtemp Let’s Sing community and
[maxton’s LibOrbisPkg](https://github.com/maxton/LibOrbisPkg). The desktop
app uses [Blood](https://github.com/anomalyco/blood), [FFmpeg](https://ffmpeg.org/)
and [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx).

[File formats](docs/FORMATS.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE) · [Media and software terms](LEGAL.md)

# SingPack · Songmaker for Let’s Sing 2025

[![License MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Desktop Windows and Linux](https://img.shields.io/badge/desktop-Windows%20%7C%20Linux-8663cd)](docs/DESKTOP.md)
[![CLI Python 3.9+](https://img.shields.io/badge/CLI-Python%203.9%2B-3776ab)](docs/USAGE.md)

**SingPack** turns your own recordings and karaoke charts into a custom song pack
for **Let’s Sing 2025 on PS4**. Import an UltraStar chart or generate a draft
from audio, preview the lyrics and pitch bars, then build and validate a DLC package.

[Build the desktop app](docs/DESKTOP.md#building-the-applications) · [Use the CLI](docs/USAGE.md) · [Package and install](docs/PACKAGING.md)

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
| FLAC, MP3, WAV, Ogg or M4A | **Auto chart** estimates a single vocal melody and creates an editable UltraStar draft. |
| A folder of songs | **Library** imports one song per subfolder and prefers a `[MULTI]` duet chart when present. |
| VP9 or H.264 video in MP4 | With the optional RAD encoder, converts the picture to Bink 2 at 720p and 25 fps. The selected audio supplies the soundtrack. |
| An extracted DLC pack | Adds songs alongside the existing catalog. Duplicate song IDs require a new ID before import. |

## Get started

This repository contains the source and build scripts. The [desktop guide](docs/DESKTOP.md)
covers the build dependencies, native [Blood](https://github.com/anomalyco/blood)
interface and optional video encoder. The build scripts produce the following files
in `dist/` on an x86-64 Linux build host.

| Target | Local build output |
| --- | --- |
| Windows 10/11 x64 | `SingPack-Windows-x64.msi` or `SingPack-Windows-x64.exe` |
| Linux x86-64 | `SingPack-Linux-x64` |

The desktop builds bundle Python, FFmpeg, FFprobe, the chart models and
LibOrbisPkg PkgTool. Keep builds that include the proprietary RAD encoder private.

### Build your first pack

1. Choose **New pack** for an empty catalog, or **Open pack** to keep songs
   from an [extracted DLC](docs/PACKAGING.md). Keep source files outside the pack.
2. Under **Add songs**, choose **Chart**, **Auto chart** or **Library**.
   For a generated draft, check the words, pitch and timing before selecting
   **Save chart & continue**.
3. In **Review song**, confirm the audio, cover, video and preview start.
   Leave video empty for a black background. Click **Add song**.
4. Click **Preview** on a song to hear up to 30 seconds of its packaged audio.
   Follow the highlighted syllables, duet parts and gold bonus notes.
   Keep the original video in place for the animated background.
5. Open **Check & build** and resolve any missing required files. **Build PKG**
   refreshes `Project.gp4`, creates a new output folder beside your pack and
   validates the package. Follow the [installation guide](docs/PACKAGING.md)
   for a compatible PS4 running GoldHEN.

### Auto chart and lyrics

Choose one recording up to 20 minutes long. Keep vocal separation on for a
full mix, or turn it off for an isolated vocal. Paste lyrics in singing order
to supply your own words. You can compare the draft’s pitch and timing with a
reference chart using [note F1](docs/DESKTOP.md#what-accuracy-means).

The recording stays on your computer. **Online fallback is on by default.**
If local transcription fails or produces no usable words, SingPack sends
the artist and title to [LRCLIB](https://lrclib.net/docs). It checks the
recording length locally and accepts matches within two seconds. A failed lookup
leaves the notes editable. Turn the switch off for offline generation, or
use **Find lyrics online** to request a match yourself.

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

## Testing and compatibility

Run the converter checks with Python 3.9+ and the desktop tests in the
[Python 3.12 environment](docs/DESKTOP.md#charting-from-source).

```bash
python3 test_letssing.py
python3 -m unittest -v test_autochart test_preview test_studio
```

The original converter was tested on PS4 with a 216-song pack, including
duets and Bink 2 video. This fork’s desktop workflow was tested on Linux and
the Windows executable was exercised under Wine. The preview helps check timing.
Scoring and final presentation still need a console test.

## Project and credits

This fork builds on **karaketacode’s Let’s Sing 2025 DLC boilerplate**.
Thanks to the UltraStar chart authors, the GBAtemp Let’s Sing community and
[maxton’s LibOrbisPkg](https://github.com/maxton/LibOrbisPkg). The desktop
app uses [Blood](https://github.com/anomalyco/blood), [FFmpeg](https://ffmpeg.org/)
and [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx).

[File formats](docs/FORMATS.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE) · [Media and software terms](LEGAL.md)

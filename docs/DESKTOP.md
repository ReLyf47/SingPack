# SingPack desktop builds

The Windows installer, portable Windows executable and Linux ELF open the
same [Blood](https://github.com/anomalyco/blood) window. It exchanges requests
with a local Python worker through a pipe and a private temporary folder.
Closing the window exits the app after any in-progress conversion finishes.
Use only trusted media and packs.

Windows targets x64 Windows 10/11 with Direct3D 12 and .NET Framework. Linux
targets x86-64 glibc with a Vulkan driver, Wayland or X11, OpenSSL 3 and
libstdc++. Linux preview audio uses `paplay`, `pw-play` or `aplay`. The Linux
PkgTool build includes .NET. Portable builds need an executable temporary
directory with space for the runtime, models and up to 125 MB of preview frames.

## Song previews and video

**Preview** plays the actual Ogg menu clip for up to 30 seconds. The moving
bars and highlighted syllables use the imported VXLA chart, including duet
parts and bonus notes. This is a timing aid. Scoring and the game’s final
presentation still require testing on the console.

The app displays a 384×216, 12.5 fps preview from the linked source video.
Keep that file in place. The game receives a separate Bink 2 file at 1280×720
and 25 fps. The optional video build accepts VP9 and H.264 in MP4 and uses
the selected audio track. Video conversion may need several GB of free space
for temporary PNG files and a working graphical session for RAD.

Recent packs, source video paths and custom preview offsets are stored in
`SingPack` under Windows Local AppData or the Linux XDG config directory.
They stay outside the pack. With a moved pack or missing settings, the
preview uses the converter’s default start and a black background. A custom
clip from another computer may need its original offset for accurate timing.

## Charting from source

Use Python 3.12 for the optional machine learning dependencies. The existing
CLI and UltraStar conversion still work without them. The first two commands
below create and activate an environment on Linux. On Windows use
`build\venv\Scripts\activate` for activation.

```bash
python3.12 -m venv build/venv
source build/venv/bin/activate
python -m pip install numpy==2.2.6 sherpa-onnx==2.0.4
python scripts/models.py
# Build the native UI as described below, then launch the worker.
python studio.py
```

The model setup script uses curl to fetch checksummed Spleeter two-stem
and multilingual Whisper Tiny archives from the sherpa-onnx releases.
It stages models and license notices in `build/tools/{linux,windows}/models`.
Run-time inference uses the CPU. The recording stays on the machine.
When automatic lookup is enabled and local transcription fails or produces
no usable words, SingPack searches [LRCLIB](https://lrclib.net/docs) with
the artist and title. The values come from the form, audio tags or an
`Artist - Title` filename. It checks both names and a two-second duration
tolerance locally. A failed lookup leaves an editable draft with placeholder
notes. Turn the switch off for local-only generation. For incorrect words,
choose **Edit inputs**, then **Find lyrics online** or paste your own text.
Only use lyrics you have permission to use.
FFmpeg and FFprobe are required for audio processing. Source mode uses
the staged tools if present and otherwise searches PATH.

## What accuracy means

* Spleeter can separate the lead vocal from accompaniment. This can drop or
  distort sounds. Skip it for isolated vocals and single-melody input.
  With separation enabled SingPack first checks the unprocessed track.
  When more than 80% of active frames have normalized autocorrelation
  peaks above 0.94, it keeps the original signal to avoid suppressing a
  clear melody. This heuristic can also select a dominant instrument.
* Pitch analysis uses normalized autocorrelation in overlapping 64 ms windows
  every 10 ms. A median filter reduces jitter. The detector retains stable
  monophonic notes of at least 60 ms. Vibrato, multiple singers, short
  syllables and background instruments can produce errors.
* Whisper estimates text and phrase timings. Words within a phrase are
  spaced approximately. Pasted lyrics use matching recognized words as
  anchors. Unmatched text is distributed over voiced time. A tilde marks
  a continuation. A music note is a placeholder when no text is available.
* The displayed tempo is an estimate with a 120 BPM fallback. The UltraStar
  file uses six times that tempo for finer timing. The normal converter
  still performs its octave correction at import.
* **Compare with a reference chart** uses the same recording's hand-checked
  UltraStar file. Both charts use their own BPM and GAP to convert notes to
  seconds. In time order, each non-freestyle player-one draft note consumes
  at most one unused reference note with identical pitch, onset within
  50 ms and end within 50 ms. This is measured before transposition.
  F1 is twice the number of matches divided by the sum of both note counts.
  Extra and missing notes both reduce the score. Lyrics are excluded.
  Report per-song scores on representative material to assess a target
  such as 98%. The four synthetic MP3 controls cover 198 isolated tones
  at sample rates from 16 to 48 kHz. They cannot establish accuracy for real voices, mixed
  music, separation or word recognition.

## Building the applications

Start in the repository root on x64 Linux. Use the Python environment above.
Install the .NET 10 SDK, curl, GNU coreutils, unzip, CMake, Ninja, make,
pkg-config, NASM, musl-gcc and the x86_64-w64-mingw32 toolchain. The Windows
build also needs Wine, ImageMagick, wixl, msiextract and pip. See the top of
`scripts/ffmpeg.sh` if your system stores runtime license files elsewhere.

Put the [Blood 0.0.26 Linux SDK](https://github.com/anomalyco/blood/releases/tag/v0.0.26)
on PATH. Install Clang 19 or newer, LLD and development files for Wayland,
xkbcommon, XCB, XCB RandR, FreeType, HarfBuzz and Fontconfig. The Linux UI
script stages wgpu-native. The Windows script cross-compiles the Win32 host.

The two optional `video.sh` steps fetch a pinned [RAD installer](https://www.radgametools.com/bnkdown.htm)
and require 7-Zip. The Linux step also stages the host’s 64-bit Wine runtime
using Arch Linux paths. Keep builds containing this proprietary encoder
private. Omit these steps in a clean staging tree to build without RAD.

```bash
python -m pip install pyinstaller==6.22.3
bash scripts/pkgtool.sh
bash scripts/ffmpeg.sh linux
bash scripts/ffmpeg.sh windows
bash scripts/ui.sh
bash scripts/ui-windows.sh
# Optional for private builds only
# bash scripts/video.sh linux
# bash scripts/video.sh windows
python -m PyInstaller --noconfirm scripts/linux.spec
python scripts/windows.py
```

The scripts produce `dist/SingPack-Linux-x64`, `dist/SingPack-Windows-x64.exe`
and `dist/SingPack-Windows-x64.msi`. For a Linux-only build, skip the Windows
FFmpeg, UI, video and packaging commands. The Windows script uses an isolated Wine
prefix and the Windows CPython distribution.

The FFmpeg builds decode local audio, images, VP9 and H.264. PkgTool runs
as a separate process. Windows uses the original LibOrbisPkg v0.2 CLI. Linux uses the same
release's C# source retargeted to .NET 10 for current OpenSSL and ICU
compatibility. Both include tool source archives, notices and build scripts.
The executable bundles contain no music, charts or game packages.

## Verification

```bash
python test_letssing.py
python -m unittest -v test_autochart test_preview test_studio
```

The MP3 control needs a host FFmpeg with libmp3lame to encode the test input.
The embedded builds decode MP3s and encode Vorbis. The integration test
builds a private silent test package in a temporary directory if PkgTool is
available. SingPack creates a missing param.sfo from param.sfx on build and
keeps an existing param.sfo. It checks for at least 24 successful validation
lines and rejects additional failures. Extra metadata can add checks.
Validation is a package integrity check. Game behavior requires a console test.

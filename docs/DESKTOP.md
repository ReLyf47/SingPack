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
directory with space for the runtime and models. On Wayland, SingPack supplies
minimize, maximize/restore and close buttons when the compositor leaves the
title bar to the application. Drag the heading to move the window.

## Managing songs

Choose **Edit** on a row in **Songs**. **Details** changes the title, artist,
year, genre, difficulty, vocal, theme, co-op and timeless settings. The ID
stays fixed so the charts and recording keep working. Co-op changes the
catalog flag only. A second vocal part requires a duet chart.

Under **Cover, video & preview**, leave fields blank to keep the current files.
Choose a cover image, use a frame from the video, or add, replace or remove a
background video. Enter a start time in seconds to remake the menu clip from
the packed recording. **Save changes** applies both tabs together. **Cancel**
discards the changes.

**Delete** asks for confirmation before removing the song and its packaged
files. Source files outside the pack stay intact. Both actions refresh
`Project.gp4`. Rebuild the package to include the changes on the console.

## Song previews and video

**Preview** plays the full packaged Ogg from the beginning. It reads the VXLA
chart and shows both singers, held syllables and bonus notes. **In-game preview
start** only controls the separate song menu clip of up to 30 seconds.
Use **Stop**, **Replay** or **Back to songs** to control playback. Scoring and
the game's final presentation still require testing on the console.

Select a VP9 or H.264 MP4 in **Review song**. SingPack encodes the picture
as Bink 2 at 1280×720 and 25 fps, using the selected audio separately.
The desktop preview decodes that packaged video at 384×216 and 12.5 fps,
keeping about two seconds of frames. You can move the pack or remove the
original source video after import. On Linux, audio streams to the system
player. On Windows, playback uses a temporary WAV for the whole song.

Choose **Unset** to clear a selection. At import, an explicit image or the chart's
`#COVER` takes priority. Without one, SingPack tries artwork embedded in the audio,
then a video frame, then a plain placeholder. A song without video plays over black.
Recent pack paths stay outside the pack in `SingPack` under Windows Local
AppData or the Linux XDG config directory.

## Charting from source

Use Python 3.12 for the optional machine learning dependencies. The existing
CLI and UltraStar conversion still work without them. The first two commands
below create and activate an environment on Linux. On Windows use
`build\venv\Scripts\activate` for activation.

```bash
python3.12 -m venv build/venv
source build/venv/bin/activate
python -m pip install numpy==2.2.6 sherpa-onnx==2.0.4 sen-romanizer==0.1.0 uroman==1.3.1.1 regex==2025.11.3
python scripts/models.py
# Build the native UI as described below, then launch the worker.
python studio.py
```

The model setup script uses curl to fetch checksummed Spleeter two-stem
and multilingual Whisper Tiny archives from the sherpa-onnx releases.
It stages models and license notices in `build/tools/{linux,windows}/models`.
Run-time inference uses the CPU. The recording stays on the machine.
FFmpeg and FFprobe are required for audio processing. Source mode uses
the staged tools if present and otherwise searches PATH.

## Lyrics and romanization

Auto chart uses pasted text first, then a matching UTF-8 file such as
`Track.lrc` beside `Track.flac`, then embedded lyrics. LRC timestamps anchor
lines or words to detected notes. With plain text, SingPack uses local speech
recognition to estimate word timing. Without lyrics it tries transcription.

Automatic online lookup is on by default when transcription fails or finds too
few words. Turn it off for local-only generation. **Find lyrics online** starts
an explicit search. Only use lyrics you have permission to use.

* [LRCLIB](https://lrclib.net/docs) receives artist and title from the form,
  audio tags or an `Artist - Title` filename. SingPack checks both names and
  a two-second duration tolerance, preferring timed results.
* **Include Unison and lyrics.ovh** is off by default. Without a timed match,
  [Unison](https://github.com/better-lyrics/unison#attribution) receives the
  artist, title and rounded duration. SingPack uses line times from TTML and
  LRC. The song and contributor credits open their pages in your browser.
* If neither has a match, [lyrics.ovh](https://github.com/NTag/lyrics.ovh#api)
  receives artist and title. Check the recording version for this source.
  Failed lookups preserve any locally recognized words.

Enable **Romanize lyrics locally in the draft** to write non-Latin words in
Latin letters. The input text stays intact, so **Edit inputs** lets you regenerate
the draft in its original script. Names, missing vowels and ambiguous characters
can lead to incorrect readings. Without Japanese kana, Han characters default
to Mandarin. Check the readings and timing before saving.

[sen-romanizer](https://pypi.org/project/sen-romanizer/) handles Korean, Japanese,
Mandarin, Cyrillic and Greek. Its bundled dictionary uses JMdict and CC-CEDICT
under CC BY-SA 4.0. See the package's NOTICE for attribution and changes.
Other scripts use [uroman](https://github.com/isi-nlp/uroman).
This project uses the universal romanizer software 'uroman' written by Ulf Hermjakob, USC Information Sciences Institute (2015-2020).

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
  anchors. Unmatched text is distributed over voiced time. A tilde in the
  UltraStar draft holds the preceding syllable across a pitch change. The
  exported lyric interval extends over those pitches. A music note marks
  missing text. Slow singing can trigger a sparse transcription warning.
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
  such as 98%. Isolated tones cannot establish accuracy for real voices,
  mixed music, separation or word recognition.

## Building the applications

Start in the repository root on x64 Linux. Use the Python environment above.
Install the .NET 10 SDK, curl, GNU coreutils, unzip, CMake, Ninja, make,
pkg-config, NASM, musl-gcc and the x86_64-w64-mingw32 toolchain. The Windows
build also needs Wine, ImageMagick, wixl, msiextract and pip. See the top of
`scripts/ffmpeg.sh` if your system stores runtime license files elsewhere.

Put the [Blood 0.0.26 Linux SDK](https://github.com/anomalyco/blood/releases/tag/v0.0.26)
on PATH. Install Clang 19 or newer, LLD, wayland-scanner, wayland-protocols
and development files for Wayland, xkbcommon, XCB, XCB RandR, FreeType,
HarfBuzz and Fontconfig. The Linux UI
script stages wgpu-native. The Windows script cross-compiles the Win32 host.

Both builds use a checksummed [Mobipeg](https://github.com/quatric/mobipeg)
source archive for native Bink 2 support. The Linux application and its build
require no Wine installation, prefix or RAD tools.

```bash
python -m pip install pyinstaller==6.22.3
bash scripts/pkgtool.sh
bash scripts/ffmpeg.sh linux
bash scripts/ffmpeg.sh windows
bash scripts/ui.sh
bash scripts/ui-windows.sh
python -m PyInstaller --noconfirm scripts/linux.spec
python scripts/windows.py
```

The scripts produce `dist/SingPack-Linux-x64`, `dist/SingPack-Windows-x64.exe`
and `dist/SingPack-Windows-x64.msi`. For a Linux-only build, skip the Windows
FFmpeg, UI and packaging commands. The Windows script uses an isolated Wine
prefix and the Windows CPython distribution.

The FFmpeg builds decode local audio, images, VP9 and H.264. PkgTool runs
as a separate process. Windows uses the original LibOrbisPkg v0.2 CLI. Linux uses the same
release's C# source retargeted to .NET 10 for current OpenSSL and ICU
compatibility. Both include tool source archives, notices and build scripts.
The executable bundles contain no music, charts or game packages.

## Releases

Pushes to `main` and version tags like `v1.2.0` start the
[workflow](../.github/workflows/release.yml). The build checks lyric lookup,
romanization, Bink encoding and decoding, full-song preview, editing, deletion
and the pack manifest using synthetic inputs. The `SingPack` artifact contains
all three builds and their checksums. Only version tags override the default
Windows installer version and run the publish job. It verifies SHA-256 checksums
and attaches only the Linux
executable, Windows EXE and MSI, and `SHA256SUMS` to the GitHub release.

When building a song pack, SingPack creates a missing param.sfo from param.sfx,
preserves an existing param.sfo, and checks for at least 24 successful validation
lines with no failures. Game behavior requires a console test.

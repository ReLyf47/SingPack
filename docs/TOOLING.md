# Toolchain setup

Three tools are needed, plus one optional. **None of the required ones is
Windows-only**. The whole pipeline was developed and verified on macOS.

| Tool | Needed for | Platforms |
|---|---|---|
| Python 3.9+ | the converter | any |
| FFmpeg | audio, previews, covers | any |
| LibOrbisPkg `PkgTool` | extracting and building the PKG | Windows, macOS, Linux |
| Mobipeg build of FFmpeg | Bink 2 video, optional | bundled on Linux and Windows |

## Python 3.9+

<https://www.python.org/downloads/>  on Windows, tick **"Add python.exe to
PATH"** in the installer.

```bash
python3 --version
```

No packages to install: `letssing.py` uses the standard library only.

## FFmpeg

Used for audio, previews, covers and video staging.

```bash
brew install ffmpeg          # macOS
sudo apt install ffmpeg      # Debian/Ubuntu
```

On Windows, take a release build from <https://www.gyan.dev/ffmpeg/builds/>,
extract to `C:\ffmpeg`, and add `C:\ffmpeg\bin` to PATH.

```bash
ffmpeg -version
ffprobe -version
```

`ffprobe` is optional but makes song duration detection more reliable.

## LibOrbisPkg

Extracts and rebuilds the DLC package. <https://github.com/maxton/LibOrbisPkg>

There is exactly one release, **v0.2 (0.2.231), from May 2020**. The author calls
it beta-quality software. The repository is not archived but has not seen a commit
since October 2023, so this is as good as it gets.

From <https://github.com/maxton/LibOrbisPkg/releases/tag/v0.2>:

| Asset | Platform | Notes |
|---|---|---|
| `PkgTool.Core-osx-x64-0.2.231.zip` | macOS | runs on Apple Silicon under Rosetta |
| `PkgTool.Core-linux-x64-0.2.231.zip` | Linux | |
| `PkgTool-0.2.231.zip` | Windows | |
| `PkgEditor-0.2.231.zip` | Windows | GUI, not needed; the CLI builds too |

`PkgTool` does everything: `pkg_makegp4` extracts and writes the build project,
`pkg_build` rebuilds, `pkg_validate` checks hashes. The Windows-only GUI is
optional.

```bash
unzip PkgTool.Core-osx-x64-0.2.231.zip -d pkgtool
chmod +x pkgtool/PkgTool.Core
./pkgtool/PkgTool.Core          # prints the verb list
```

## Native Bink 2 video

The desktop builds use [Mobipeg](https://github.com/quatric/mobipeg), an FFmpeg
fork with a Bink 2 encoder and decoder. The encoder writes `KB2j`, the revision
used by retail videos. It encodes directly from the source, without temporary
PNG sequences. SingPack verifies the size, frame count, resolution and frame
rate before publishing the file. Native output still needs a console test.

For CLI use, follow the [build prerequisites](DESKTOP.md#building-the-applications)
and put the resulting tools on PATH. Standard FFmpeg builds generally lack
`bink2video`.

```bash
bash scripts/ffmpeg.sh linux
export PATH="$PWD/build/tools/linux:$PATH"
ffmpeg -hide_banner -encoders | grep bink2video
```

With a video in the chart or a `--video` override, `add` uses this encoder
automatically. For a solid background, pass `--bink-exe "$(command -v ffmpeg)"`
and a `--video-color` without a source video. Use `--no-video` to skip the
background. See [USAGE.md](USAGE.md#background-video).

## Legacy RAD Video Tools for the CLI

Existing CLI users can still supply a separately installed `radvideo64.exe`
with `--bink-exe`. The following notes apply only to that older route. It
requires Wine on Linux and macOS. RAD is excluded from desktop releases.

### Running it on macOS or Linux

```bash
WINEDEBUG=-all wine radvideo64.exe &
```

Verified working under Wine 9.0 on Apple Silicon. Pass a file with
`wine radvideo64.exe "$(winepath -w /path/to/video.avi)"`.

In the GUI: select the staged AVI, click **Bink it!**, choose **Bink 2** as the
output format, and save to `<pack>/Songs/videos/<id>.bk2`.

### There is a command-line compressor after all

`radvideo64.exe` is not only a GUI. It dispatches on its first argument:

```
RADVideo64.exe Bink2c    - run Bink 2 compressor
RADVideo64.exe RADBatch  - run RAD batch editor
```

and `Bink2c` carries a full switch list, `/O` to overwrite, `/(#` and `/)#` to
scale, `/U#` to cap CPU count, `/@filename` for per-frame hint files:

```bash
wine radvideo64.exe Bink2c "$(winepath -w in.avi)" "$(winepath -w out.bk2)" /O
```

**Feed it images, not video.** Bink's own AVI and QuickTime readers go through
Wine's media backend and fail there:

```
GStreamer-Video-CRITICAL: gst_video_info_from_caps: assertion 'gst_caps_is_fixed (caps)' failed
```

Its help text also lists image sequences as valid input, and those bypass the
media backend entirely. `letssing.py` uses two shapes:

| Input | Syntax | Used for |
|---|---|---|
| numbered sequence | `f?????.png*1-5593` | a real source video |
| list file | `frames.lst`, one path per line | a still background |

The list file is what makes bulk work: the same PNG named on every line, so a
four-minute background costs one 4 KB image on disk instead of six thousand
frames.

**Use PNG.** JPEG frames crash Wine outright with a page fault. PNG costs about
7.5 GB of transient disk for a full song, deleted after the encode, which rules
out running several in parallel.

`/D` caps the data rate in bytes per second and is honoured to the kilobyte:

| `--video-bitrate` | Result for a 220 s song |
|---|---|
| `300000` | 59 MB, matches retail, which runs at 298 KB/s |
| `100000` (default) | 22 MB, measured |
| `50000` | 11 MB |
| still background | ~0.7 MB |

`/V200+6144` asks for four slices rather than the default. On 250 identical
frames with the machine quiet:

| Slices | Time |
|---|---|
| default | 127 s |
| `+2048` | 51 s |
| `+6144` | **32 s** |
| `+8192` | 36 s |

Four beats eight: this encoder saturates around four cores, and asking for more
slices than it can feed costs time. Output size varies by under 500 bytes across
all four settings.

**Do not pass `/U`.** Capping the CPU count made the encoder exit in seconds
having written nothing.

Frame extraction is not where the time goes. ffmpeg wrote those 250 PNGs in 3.6
seconds against Bink's 32. What costs is pixels: the same 250 frames at 640x360
encode in roughly a fifth of the time, and stage 95 MB instead of 340 MB.

Timings here vary by a factor of two depending on what else the machine is doing.
Measure on your own hardware before planning around a number.

### It cannot run headless

Bink2c creates a window, so Wine needs a graphics driver. Disabling it fails in
seconds having written nothing:

```
err:winediag:nodrv_CreateWindow The graphics driver is missing. Check your build!
```

Wine's virtual desktop (`wine explorer /desktop=...`) was tried too and hung
without producing output. Neither route works, so encoding needs a session with a
display, which rules out driving this over plain SSH.

A window also means a dialog can appear and block forever. `/O` removes the one
that would otherwise fire on every overwrite, but `letssing.py` does not rely on
that alone: it watches the output file and gives the encoder three minutes of no
growth before killing it, then checks the result is a valid Bink file. A finished
process that will not quit and a hang both end the same way, and neither stalls a
batch overnight.

### The revision caveat

This encoder writes bitstream revision **`KB2n`**; the retail videos are
**`KB2j`**, and there is no switch to emit an older one: the binary knows `KB2f`
through `KB2n` but only writes the newest.

Bink decoders read older revisions, never newer, so this looked like it might be
fatal. **It is not: the game plays `KB2n` fine.** Confirmed on hardware with a
22 MB video at 98 KB/s.

If a future game build ever refuses one, the fallback is `--no-video`: a song
with no `.bk2` plays normally on a black background.

### Checking the result

```bash
xxd -l 32 song.bk2
```

The first four bytes must start `KB2`. Retail files say `KB2j` and this encoder
writes `KB2n`; the game reads both. Width and height follow at offsets 0x14
and 0x18: `0005` then `d002` little-endian, i.e. 1280×720. A file starting `BIKi`
is Bink 1 and the game will not take it.

## Connecting to the PS4

Enable the FTP server in the GoldHEN menu (*Server Settings → FTP Server*, port
2121), then use any FTP client or plain `curl`:

```bash
curl --list-only "ftp://<ps4-ip>:2121/user/app/"
```

FileZilla works; if it refuses to connect, set the username to anything and leave
the password blank. GoldHEN is not persistent, after a reboot you must re-run the
exploit before the FTP server is available again.

> Transfers can truncate and still report success. Always compare the byte count
> against what the console reports, and resume with `curl -C -`.

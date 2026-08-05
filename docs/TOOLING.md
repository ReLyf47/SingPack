# Toolchain setup

Three tools are needed, plus one optional. **None of the required ones is
Windows-only** — the whole pipeline was developed and verified on macOS.

| Tool | Needed for | Platforms |
|---|---|---|
| Python 3.9+ | the converter | any |
| FFmpeg | audio, previews, covers | any |
| LibOrbisPkg `PkgTool` | extracting and building the PKG | Windows, macOS, Linux |
| RAD Video Tools | background videos, optional | Windows binary, runs under Wine |

## Python 3.9+

<https://www.python.org/downloads/> — on Windows, tick **"Add python.exe to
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
| `PkgEditor-0.2.231.zip` | Windows | GUI, not needed — the CLI builds too |

`PkgTool` does everything: `pkg_makegp4` extracts and writes the build project,
`pkg_build` rebuilds, `pkg_validate` checks hashes. The Windows-only GUI is
optional.

```bash
unzip PkgTool.Core-osx-x64-0.2.231.zip -d pkgtool
chmod +x pkgtool/PkgTool.Core
./pkgtool/PkgTool.Core          # prints the verb list
```

## RAD Video Tools — optional, for background videos

Only needed if you want real video behind the lyrics. A song without one plays
normally on a black background — confirmed on hardware — and weighs roughly 5 MB
against 55 MB with video, so skipping it is the sensible default for a library.
See `--no-video` in [USAGE.md](USAGE.md#background-video).

RAD publishes players for every platform but **no encoder**. The encoder lives
inside the Windows RAD Video Tools GUI:

```bash
curl -O https://www.radgametools.com/down/Bink/RADTools.7z
7zz x -pRAD RADTools.7z          # password is RAD, published on their page
7zz x -oinstaller radtools.exe   # unpack the NSIS installer
```

The archive is AES-encrypted with the password `RAD`, printed on
<https://www.radgametools.com/bnkdown.htm>. It defeats antivirus scanners, not
users. Inside the installer you want `radvideo64.exe`.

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

and `Bink2c` carries a full switch list — `/O` to overwrite, `/(#` and `/)#` to
scale, `/U#` to cap CPU count, `/@filename` for per-frame hint files:

```bash
wine radvideo64.exe Bink2c "$(winepath -w in.avi)" "$(winepath -w out.bk2)" /O
```

So bulk encoding is not blocked by licensing, contrary to what the free-tools
download page suggests.

**It is blocked by Wine, for now.** Under Wine 9.0 on Apple Silicon the
compressor starts, fails to decode the AVI through Wine's GStreamer media
backend, and exits without writing a file:

```
GStreamer-Video-CRITICAL: gst_video_info_from_caps: assertion 'gst_caps_is_fixed (caps)' failed
```

Two avenues, neither tried yet. Bink's input is documented as an "Input Graphics
File" and it has historically accepted **numbered image sequences**, which would
bypass Windows video codecs entirely — `ffmpeg` can emit one. Failing that, the
same command should work unchanged on a real Windows machine.

Until one of those is confirmed, use `--no-video`: a song with no `.bk2` plays
normally on a black background.

### Checking the result

```bash
xxd -l 32 song.bk2
```

The first four bytes must be `KB2j`. Width and height follow at offsets 0x14 and
0x18 — `0005` then `d002` little-endian, i.e. 1280×720. A file starting `BIKi` is
Bink 1 and the game will not take it.

## Connecting to the PS4

Enable the FTP server in the GoldHEN menu (*Server Settings → FTP Server*, port
2121), then use any FTP client or plain `curl`:

```bash
curl --list-only "ftp://192.168.1.94:2121/user/app/"
```

FileZilla works; if it refuses to connect, set the username to anything and leave
the password blank. GoldHEN is not persistent — after a reboot you must re-run the
exploit before the FTP server is available again.

> Transfers can truncate and still report success. Always compare the byte count
> against what the console reports, and resume with `curl -C -`.

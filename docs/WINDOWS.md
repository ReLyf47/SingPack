# Windows toolchain setup

Three external tools. Only FFmpeg is needed to try the converter; the other two
are for the video and packaging steps.

## Python 3.9+

<https://www.python.org/downloads/windows/> — tick **"Add python.exe to PATH"** in
the installer.

```bat
python --version
```

No packages to install: `letssing.py` uses the standard library only.

## FFmpeg

Used for audio, previews, covers and video staging.

1. Download a release build from <https://www.gyan.dev/ffmpeg/builds/> (the
   "release essentials" archive is enough).
2. Extract to e.g. `C:\ffmpeg`.
3. Add `C:\ffmpeg\bin` to PATH: *Settings → System → About → Advanced system
   settings → Environment Variables → Path → New*.

```bat
ffmpeg -version
ffprobe -version
```

`ffprobe` is optional but makes song duration detection more reliable.

## RAD Video Tools (Bink 2)

Used for the final `.bk2` encode. <http://www.radgametools.com/bnkdown.htm>

The converter stages a Bink-ready `1280x720` 25 fps MJPEG AVI under
`<pack>\_stage\<id>.avi`. Two ways to finish the job:

**Automatic** — if the command-line encoder is on PATH, or you pass its path,
`letssing.py add` calls it and deletes the staged AVI:

```bat
python letssing.py add song.txt --pack mypack --bink-exe "C:\Program Files (x86)\RADVideo\binkc.exe"
```

**Manual** — run *RAD Video Tools*, select the staged AVI, click **Bink it!**,
choose **Bink 2** as the output format, and save to
`mypack\Songs\videos\<id>.bk2`.

> The exact command-line syntax of the RAD encoder varies between releases and has
> not been verified for this project. If the automatic path fails, use the GUI and
> report what worked.

Check the result with the header table in [FORMATS.md](FORMATS.md#videosidbk2):
it must say `KB2j`, 1280×720, 25 fps.

## LibOrbisPkg

Used to extract and rebuild the DLC package. <https://github.com/maxton/LibOrbisPkg>

There is exactly one release, **v0.2 (0.2.231), from May 2020**. The author calls
it beta-quality software. The repository is not archived but has not seen a commit
since October 2023, so this is as good as it gets.

Download both from
<https://github.com/maxton/LibOrbisPkg/releases/tag/v0.2>:

| Asset | What it is |
|---|---|
| `PkgEditor-0.2.231.zip` | Windows GUI — building the package |
| `PkgTool-0.2.231.zip` | Windows CLI — extracting the package |

`PkgEditor` needs the .NET Framework, which is already on any current Windows.
Extract both somewhere stable such as `C:\LibOrbisPkg\`.

There are also `*.Core-*` assets built on .NET Core, including
`PkgTool.Core-osx-x64-0.2.231.zip` and a Linux build. Only `PkgTool` is available
that way — the GUI is Windows-only — but the CLI is enough to *extract* a package
on macOS or Linux if you want to inspect one without booting Windows.

See [PACKAGING.md](PACKAGING.md).

## Connecting to the PS4

Enable the FTP server in the GoldHEN menu (*Server Settings → FTP Server*, port
2121), then use any FTP client:

```bat
ftp://192.168.1.94:2121
```

FileZilla works; if it refuses to connect, set the username to anything and leave
the password blank. GoldHEN is not persistent — after a reboot you must re-run the
exploit before the FTP server is available again.

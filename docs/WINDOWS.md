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

Used to extract and rebuild the DLC package.
<https://github.com/maxton/LibOrbisPkg> — grab a release, or build it with the
.NET SDK. It ships `PkgEditor` (GUI) and `PkgTool` (CLI).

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

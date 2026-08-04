# Building and installing `ac.pkg`

Verified end to end on macOS against a retail Let's Sing 2025 French song pack:
extracted, a song added, rebuilt, re-extracted, contents compared byte for byte.
Only step 6 — installing on the console — has not been run.

**This does not need Windows.** LibOrbisPkg ships `PkgTool.Core` for macOS and
Linux, and it both extracts and builds. Windows is only needed for Bink video
encoding.

## Why rebuild the French pack instead of making a new one

The game mounts DLC by entitlement label. Whether it enumerates every installed
add-on or matches a fixed list of labels is unknown (see
[FORMATS.md](FORMATS.md#open-question)). Reusing the label the game already
mounts — `LS2025FRADLC0000` — makes the question irrelevant.

The cost is that your pack *replaces* the French songs unless you keep them. The
procedure below extracts the retail pack first, so you append to it.

## 1. Back up the retail pack

With the console on and GoldHEN's FTP server running:

```bash
curl -C - --retry 3 -o ac-original.pkg \
  "ftp://192.168.1.94:2121/user/addcont/CUSA46879/LS2025FRADLC0000/ac.pkg"
```

> **Check the size.** A dropped FTP connection makes `curl` exit 0 on a truncated
> file — this happened during development, stopping at 654 MB of 1318 MB while
> reporting success. Compare against the size the console reports, and re-run the
> command above to resume if it is short. `-C -` continues rather than restarting.

Keep this file. Reinstalling it is how you undo everything.

## 2. Extract it

`pkg_makegp4` unpacks the contents **and** writes the `Project.gp4` needed to
build it again:

```bash
./PkgTool.Core pkg_makegp4 --passcode 00000000000000000000000000000000 \
  ac-original.pkg extracted
```

The passcode is 32 zero characters. You can confirm it afterwards: the generated
`Project.gp4` records the one it used.

You get `name.txt`, `songs_fr.json`, `param.sfx`, `sce_sys/`, `Songs/` with its
seven subfolders, and `Project.gp4`.

Sanity-check the package first if you like — `pkg_validate ac-original.pkg`
prints one `[OK]` per hash and signature.

## 3. Add your songs

Point the converter at the extracted folder so new songs land beside the retail
ones and get appended to the existing catalog:

```bash
python letssing.py add "Queen - Bohemian Rhapsody/song.txt" --pack extracted \
    --gender Men --genre Rock --difficulty Hard
python letssing.py check extracted
```

`check` must report zero problems. It fails on a missing `.bk2`, so finish the
Bink encoding ([WINDOWS.md](WINDOWS.md#rad-video-tools-bink-2)) and delete
`extracted/_stage/` before continuing.

## 4. Refresh the project file

`pkg_build` packages **exactly** the files `Project.gp4` lists. A song added in
step 3 is silently left out of the PKG unless the list is rewritten:

```bash
python letssing.py gp4 extracted
```

This preserves the existing `content_id`, passcode and timestamps, and skips
`_stage/` and the project file itself. It prints the file count — check it grew
by seven per song you added.

## 5. Rebuild

```bash
./PkgTool.Core pkg_build extracted/Project.gp4 rebuilt
./PkgTool.Core pkg_validate rebuilt/*.pkg
```

Output is `rebuilt/EP3617-CUSA46879_00-LS2025FRADLC0000.pkg`. Validation should
print 25 `[OK]` lines and nothing else.

The rebuilt file will not be the same size as the original even with no changes —
PFS block layout differs. That is expected.

To convince yourself the songs really made it in, extract the result and look:

```bash
./PkgTool.Core pkg_extract --passcode 00000000000000000000000000000000 \
  rebuilt/*.pkg verify
ls verify/uroot/Songs/vxla/
```

Note the `uroot/` prefix — `pkg_extract` unpacks the outer filesystem, so the
song folders sit one level below where you might expect.

## 6. Install — not yet verified

Copy the new PKG to a USB drive or to `/user/data/pkg/` over FTP, then use the
GoldHEN package installer from the home screen.

If the console refuses to install over the existing add-on, delete the DLC first
from *Settings → Storage → Applications → Let's Sing 2025 → Add-ons*.

## 7. Verify in game

Launch the game and open song select. Your songs should appear alongside the
retail French ones. Check in this order, since each failure points somewhere
different:

| Symptom | Look at |
|---|---|
| Song missing from the list | catalog entry, or the pack was not mounted |
| Song listed but will not start | a missing file — run `letssing.py check` |
| Lyrics drift from the music | `#GAP` in the UltraStar file |
| Lyrics in time but pitch bar wrong | pitch mapping, see [FORMATS.md](FORMATS.md) |
| Words run together | syllable spacing, see [FORMATS.md](FORMATS.md#syllable-spacing) |
| Black background | `.bk2` missing or not Bink 2 |

To inspect what the game actually mounted, leave it on the song select screen and
browse
`/mnt/sandbox/pfsmnt/EP3617-CUSA46879_00-LS2025FRADLC0000-ac/` over FTP.

## Rolling back

Delete the add-on from the console's storage settings and reinstall the `ac.pkg`
you kept in step 1. The base game is never touched by any of this.

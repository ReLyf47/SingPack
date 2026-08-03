# Building and installing `ac.pkg`

> **Unverified.** This procedure follows from what the console layout and the PKG
> format imply, but it has not yet been round-tripped on hardware. Keep a copy of
> the original `ac.pkg` before you start, and expect to adjust step 4.

## Why rebuild the French pack instead of making a new one

The game mounts DLC by entitlement label. Whether it enumerates every installed
add-on or matches a fixed list of labels is unknown (see
[FORMATS.md](FORMATS.md#open-question)). Reusing the label the game already
mounts — `LS2025FRADLC0000` — makes the question irrelevant.

The cost is that your pack *replaces* the French songs unless you keep them: the
procedure below extracts the retail pack first, so you can append to it rather
than start empty.

## 1. Back up the retail pack

With the console on and GoldHEN's FTP server running, `curl` (built into Windows
10 and 11) pulls it straight down — replace the address with your console's:

```bat
curl -o ac-original.pkg "ftp://192.168.1.94:2121/user/addcont/CUSA46879/LS2025FRADLC0000/ac.pkg"
```

About 1.3 GB, so give it a few minutes. **Keep this file** — reinstalling it is how
you undo everything.

## 2. Extract it

With LibOrbisPkg's `PkgTool`:

```bat
PkgTool.exe extractpkg ac.pkg extracted\
```

Fake packages use a passcode of 32 zero characters; `PkgEditor` will ask for it if
the CLI does not pick it up:

```
00000000000000000000000000000000
```

You should end up with `name.txt`, `songs_fr.json`, `param.sfx`, `sce_sys\` and
`Songs\` with its seven subfolders.

## 3. Add your songs

Point the converter at the extracted folder so new songs land beside the retail
ones and get appended to the existing catalog:

```bat
python letssing.py add "Queen - Bohemian Rhapsody\song.txt" --pack extracted ^
    --gender Men --genre Rock --difficulty Hard
python letssing.py check extracted
```

`check` must report zero problems before you package anything.

## 4. Rebuild the package

Open `PkgEditor`, create a GP4 project of type **ac** (additional content) and:

- set `CONTENT_ID` to `EP3617-CUSA46879_00-LS2025FRADLC0000` — it must match
  `param.sfx` and the folder you are replacing;
- set the passcode to the 32 zeros above;
- add the whole `extracted\` tree as the package contents;
- build.

The result is a fake-signed `ac.pkg` that GoldHEN will install.

## 5. Install

Copy the new PKG to a USB drive or to `/user/data/pkg/` over FTP, then use the
GoldHEN package installer from the home screen. Install order matters in general
(base game → update → DLC) but here only the DLC changes.

If the console refuses to install over the existing add-on, delete the DLC first
from *Settings → Storage → Applications → Let's Sing 2025 → Add-ons*.

## 6. Verify

Launch the game and open song select. Your songs should appear alongside the
retail French ones. Check in this order, since each failure points somewhere
different:

| Symptom | Look at |
|---|---|
| Song missing from the list | catalog entry, or the pack was not mounted |
| Song listed but will not start | a missing file — run `letssing.py check` |
| Lyrics drift from the music | `#GAP` in the UltraStar file |
| Lyrics in time but pitch bar wrong | pitch mapping, see [FORMATS.md](FORMATS.md) |
| Black background | `.bk2` missing or not Bink 2 |

To inspect what the game actually mounted, leave it on the song select screen and
browse
`/mnt/sandbox/pfsmnt/EP3617-CUSA46879_00-LS2025FRADLC0000-ac/` over FTP.

## Rolling back

Delete the add-on from the console's storage settings and reinstall the `ac.pkg`
you kept in step 1. The base game is never touched by any of this.

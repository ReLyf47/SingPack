# Let's Sing 2025 — custom DLC song pack boilerplate

![A karaoke setup: a TV showing scrolling lyrics with a score and a pitch bar, a
PS4 and controller on the table, a microphone beside them, neon music notes and
audio bars in the background.](docs/banner.jpg)

Research project. Turns karaoke charts written in the open **UltraStar** text
format into the private format used by **Let's Sing 2025**, so a song pack can be
rebuilt with different songs in it.

The game ships its songs as ordinary DLC. Rebuilding that DLC keeps the game's
microphone handling, scoring, duet modes and UI untouched — only the song library
changes. Nothing patches or modifies the game itself.

Formats were determined by reading the package filesystem the console mounts in
the clear while the game runs. `.vxla` note charts are plain XML and the song
catalog is plain JSON — see [docs/FORMATS.md](docs/FORMATS.md).

**Read [LEGAL.md](LEGAL.md) before using this.** It sets out what the project
contains, what it expects you to own, and why redistributing what you build is
not on.

```
UltraStar .txt + your audio  ──letssing.py──▶  pack folder  ──PkgTool──▶  ac.pkg  ──▶  PS4
```

## Requirements

| | |
|---|---|
| Target | Let's Sing 2025, title `CUSA46879` |
| Console | PS4 with GoldHEN, FTP server enabled (port 2121) |
| Build host | macOS, Linux or Windows — see [docs/TOOLING.md](docs/TOOLING.md) |
| Runtime | Python 3.9+, no third-party packages |
| Required | FFmpeg, LibOrbisPkg `PkgTool` |
| Optional | RAD Video Tools, for background videos — Windows binary, runs under Wine |

Developed and verified on macOS. Windows is not needed for any required step.

## Start here

1. Install Python, FFmpeg and `PkgTool` — [docs/TOOLING.md](docs/TOOLING.md).
2. `python3 test_letssing.py`. Eighteen checks must pass; if they do, the
   converter works and anything still broken is a tooling problem.
3. Clone <https://github.com/UltraStar-Deluxe/songs> for Creative Commons test
   songs with audio included — about 580 MB, nothing you cannot lawfully hold.
4. Convert one and confirm the seven files appear (Quickstart below).
5. Back up the retail DLC, add your songs, rebuild —
   [docs/PACKAGING.md](docs/PACKAGING.md).
6. Install on the console and check it in game.

## Quickstart

```bash
# 1. create an empty pack that reuses the French DLC's content id
python3 letssing.py init mypack

# 2. add songs, one UltraStar .txt at a time
python3 letssing.py add "songs/Queen - Bohemian Rhapsody/song.txt" --pack mypack \
    --gender Men --genre Rock --difficulty Hard

# 3. verify every song has all its files and a catalog entry
python3 letssing.py check mypack

# 4. refresh the packaging manifest so the new songs are actually included
python3 letssing.py gp4 mypack
```

For a whole folder of songs, `./build.sh <songs-dir> <pack-dir>` loops step 2 over
every subdirectory. On Windows you can drag a single `.txt` onto `build.bat`.

Then package `mypack` into an installable `ac.pkg`:
see [docs/PACKAGING.md](docs/PACKAGING.md).

## What a song is made of

`letssing.py add` writes up to seven files per song, named after an id derived
from the title (`Dernière Danse` → `DerniereDanse`):

| Path | Format | From |
|---|---|---|
| `Songs/audio/<id>.ogg` | Vorbis, 48 kHz stereo | `#MP3` |
| `Songs/audio_preview/<id>_preview.ogg` | 30 s excerpt | `#MP3` |
| `Songs/beats/<id>.json` | beat grid + spectrum config | `#BPM` |
| `Songs/covers/<id>.png` | 512×512 RGB | `#COVER` |
| `Songs/videos/<id>.bk2` | Bink 2, 1280×720, 25 fps | `#VIDEO`, or skipped |
| `Songs/vxla/<id>.vxla` | solo note chart, XML | note lines |
| `Songs/vxla_feat/<id>_feat.vxla` | duet-capable chart, XML | note lines |

plus one entry appended to the catalog (`songs_fr.json` by default).

The two `.vxla` files are different documents, not copies: `vxla/` is the solo
chart, `vxla_feat/` drops its `practice` layer and adds `pages2` / `lyrics2` /
`notes2_full` for a second singer.

**Duets** are handled: a chart split with `P1` / `P2` markers puts the first voice
in the usual layers and the second in the `*2` layers of the `_feat` file. Pass
`--coop` so the catalog advertises it. Bracketed markers in the title are dropped,
so `Eté 90 [DUET]` is listed as `Eté 90`.

**Songs with no second voice get empty `*2` layers**, which is what the retail
packs do — the first voice is never duplicated into them.

**Colliding ids are refused.** Two different recordings of the same title derive
the same id; `add` stops rather than overwrite the audio, chart and cover already
in the pack. Pass `--replace` to mean it, or `--id` to file the song elsewhere.

### Background video, and the case for skipping it

The Bink video is roughly 50 MB of a song's 55 MB. Everything else is about 5 MB.

RAD ships no command-line encoder in its free tools — only a Windows GUI, which
does run under Wine. That makes bulk encoding impractical: 200 songs is 200 trips
through a dialog box. `--no-video` ships no background at all and keeps 200 songs
near 1 GB instead of 11 GB.

Whether the game tolerates a missing `.bk2` is **not yet known**. If it does not,
`--video-color` renders a solid background instead, which still needs one Bink
pass per song.

## Metadata

The catalog fields are closed enumerations. `letssing.py add` validates them:

| Field | Values |
|---|---|
| `gender` | `Women` `Men` `Both` |
| `difficulty` | `VeryEasy` `Easy` `Medium` `Hard` `VeryHard` |
| `genre` | `Pop` `Rock` `Ballad` |
| `theme` | `Love` `Deep` `Party` |
| `timeless` | `--timeless` sets it |
| `coopfriendly` | `--coop` sets it |

`year` and `language` come from `#YEAR` and `#LANGUAGE` when present.

## Where charts come from

For testing, <https://github.com/UltraStar-Deluxe/songs> — 39 songs under Creative
Commons licences, audio and cover art included, so you can build a working pack
from material that is unambiguously yours to use.

For a real library, <https://usdb.animux.de> (account required) or
<https://ultrastar-es.org>. **These distribute note charts only** — timings,
pitches and lyrics, never recordings. You supply the audio, from music you own.
See [LEGAL.md](LEGAL.md).

Bonus notes come from the chart, so how many a song has depends on whoever wrote
it. Creative Commons charts are sparse — 5% of notes in the demo song — while
retail Let's Sing charts run 37–60%. A converted song feeling stingy with bonus
points is the source chart's doing, not a conversion fault.

## Layout

```
letssing.py           the converter and pack manager
test_letssing.py      self-check, run it after touching the converter
build.sh              batch-convert a folder of songs
build.bat             Windows drag-and-drop wrapper, one song
docs/FORMATS.md       the reverse-engineered file formats
docs/banner.jpg       README illustration
docs/TOOLING.md       toolchain setup, including Bink under Wine
docs/PACKAGING.md     extracting, rebuilding and installing ac.pkg
LEGAL.md              scope, licensing, what you need to own
```

## Status

| | |
|---|---|
| Converter and formats | verified, 18 self-checks |
| Bulk conversion | 191 charts converted in one run, 0 failures |
| PKG extract → edit → rebuild → re-extract | verified on macOS, contents byte-identical |
| Bink video encoding | GUI runs under Wine; **encoding itself untested** |
| Installing and playing on a console | **untested** |

The round trip was verified by extracting a retail pack, adding songs, rebuilding,
extracting the result and comparing: catalog and file counts agreed, `.vxla` and
`.ogg` identical byte for byte, `pkg_validate` clean. The largest pack built this
way held 216 songs at 2.4 GB.

Two failure modes found the hard way and now guarded against: `ffmpeg` consuming
the caller's stdin, which silently dropped every other song in a batch; and
title-derived id collisions silently overwriting songs already in the pack.
